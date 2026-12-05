"""Smart Turn v3.2 end-of-turn detector for the 鲲语 host ASR pipeline.

The model (``smart-turn-v3.2-cpu.onnx``, 8.3 MB) is Pipecat's bundled
smart-turn-v3.2 ONNX export. It takes the last 8 s of 16 kHz mono audio as
Whisper log-mel features and returns a probability that the speaker has
finished their turn. Weights are NOT part of this repository; see README /
deployment notes for the license question.

Design rules:
- ONNX Runtime and the model are lazy-loaded, so importing this module and
  constructing a detector has no cost when the feature is disabled.
- Any missing model, missing onnxruntime or inference error returns ``True``
  (treat the turn as complete) so a broken detector can never block the
  existing ASR segmentation path.
- The default threshold is 0.85. On the 1228 meeting fixtures, completed
  sentences score ~0.97-0.99 and clearly unfinished clauses ~0.006-0.27.
"""

import os
import threading
import time
from pathlib import Path

import numpy as np

from host.smart_turn_features import compute_whisper_log_mel_features
from utils.logger import logger

MODEL_SAMPLE_RATE = 16000
MODEL_WINDOW_SAMPLES = MODEL_SAMPLE_RATE * 8  # 128000 samples = 8 s
DEFAULT_THRESHOLD = 0.85
DEFAULT_MODEL_PATH = "models/smart-turn-v3.2-cpu.onnx"

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _resolve_model_path(path: str) -> Path:
    """Resolve a relative model path against cwd first, then the project root."""
    candidate = Path(path)
    if candidate.is_absolute():
        return candidate
    from_cwd = Path.cwd() / candidate
    if from_cwd.is_file():
        return from_cwd
    return _PROJECT_ROOT / candidate


def _pcm_to_audio(pcm: bytes) -> np.ndarray:
    """Convert little-endian int16 mono PCM bytes to float32 in [-1, 1]."""
    raw = np.frombuffer(pcm, dtype=np.int16)
    if raw.size == 0:
        return np.zeros(0, dtype=np.float32)
    return raw.astype(np.float32) / 32768.0


def _linear_resample(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Cheap linear resampler; the live path is already 16 kHz."""
    if src_rate == dst_rate or audio.size == 0:
        return audio
    n_out = int(round(audio.size * dst_rate / src_rate))
    if n_out <= 0:
        return np.zeros(0, dtype=np.float32)
    x_old = np.linspace(0.0, 1.0, audio.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
    return np.interp(x_new, x_old, audio).astype(np.float32)


def _last_eight_seconds(audio: np.ndarray) -> np.ndarray:
    """Keep the last 8 s; left-pad with zeros when shorter (Pipecat behaviour)."""
    if audio.size > MODEL_WINDOW_SAMPLES:
        return audio[-MODEL_WINDOW_SAMPLES:]
    if audio.size < MODEL_WINDOW_SAMPLES:
        pad = MODEL_WINDOW_SAMPLES - audio.size
        return np.pad(audio, (pad, 0), mode="constant")
    return audio


class TurnDetector:
    """Lazy ONNX wrapper around smart-turn-v3.2.

    Args:
        model_path: ONNX file path. Defaults to ``HOST_SMART_TURN_MODEL`` or
            ``models/smart-turn-v3.2-cpu.onnx``.
        threshold: Probability above which a turn is considered complete.
            Defaults to ``HOST_SMART_TURN_THRESHOLD`` or 0.85.
    """

    def __init__(self, model_path=None, threshold=None):
        raw_path = model_path or os.getenv("HOST_SMART_TURN_MODEL") or DEFAULT_MODEL_PATH
        self.model_path = _resolve_model_path(raw_path)
        if threshold is None:
            threshold = os.getenv("HOST_SMART_TURN_THRESHOLD", DEFAULT_THRESHOLD)
        try:
            self.threshold = float(threshold)
        except (TypeError, ValueError):
            self.threshold = DEFAULT_THRESHOLD
        self.last_probability = None
        self.last_inference_ms = None
        self.last_error = None
        self._session = None
        self._load_failed = False
        self._load_lock = threading.Lock()

    def _load(self):
        """Return an InferenceSession or None; never raises."""
        if self._session is not None:
            return self._session
        if self._load_failed:
            return None
        with self._load_lock:
            if self._session is not None:
                return self._session
            if self._load_failed:
                return None
            if not self.model_path.is_file():
                self.last_error = f"model not found: {self.model_path}"
                self._load_failed = True
                logger.warning("Smart Turn unavailable: %s", self.last_error)
                return None
            try:
                import onnxruntime as ort
            except Exception as e:
                self.last_error = f"onnxruntime unavailable: {e}"
                self._load_failed = True
                logger.warning("Smart Turn unavailable: %s", self.last_error)
                return None
            try:
                so = ort.SessionOptions()
                so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
                so.inter_op_num_threads = 1
                # 0 lets ORT use all physical cores. Forcing 1 thread measured
                # ~40 ms on this host vs ~10-16 ms with the default pool.
                so.intra_op_num_threads = 0
                so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                self._session = ort.InferenceSession(
                    str(self.model_path),
                    sess_options=so,
                    providers=["CPUExecutionProvider"],
                )
            except Exception as e:
                self.last_error = f"model load failed: {e}"
                self._load_failed = True
                logger.warning("Smart Turn unavailable: %s", self.last_error)
                return None
        logger.info("Smart Turn loaded: %s (threshold=%.2f)", self.model_path, self.threshold)
        return self._session

    def available(self) -> bool:
        """True when onnxruntime and the model are usable. Never raises."""
        return self._load() is not None

    def is_complete(self, pcm_bytes: bytes, sample_rate: int = 16000) -> bool:
        """Return True when the speaker's turn sounds complete.

        ``pcm_bytes`` is mono little-endian int16 PCM. The last 8 s are used
        (zero-padded at the front when shorter). On any failure this returns
        True so callers keep their original segmentation behaviour.
        """
        self.last_probability = None
        self.last_inference_ms = None
        try:
            session = self._load()
            if session is None:
                return True
            audio = _pcm_to_audio(pcm_bytes or b"")
            if audio.size == 0:
                return True
            if sample_rate != MODEL_SAMPLE_RATE:
                audio = _linear_resample(audio, int(sample_rate), MODEL_SAMPLE_RATE)
            audio = _last_eight_seconds(audio)
            features = compute_whisper_log_mel_features(audio, do_normalize=True)
            input_features = np.expand_dims(features, axis=0)
            started = time.perf_counter()
            outputs = session.run(None, {"input_features": input_features})
            self.last_inference_ms = (time.perf_counter() - started) * 1000.0
            probability = float(np.asarray(outputs[0]).reshape(-1)[0])
            self.last_probability = probability
            return probability > self.threshold
        except Exception as e:
            self.last_error = str(e)
            logger.warning("Smart Turn inference failed, treating turn complete: %s", e)
            return True
