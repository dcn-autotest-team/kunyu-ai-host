"""KunTai 150 ASR client: local energy VAD + HTTP /asr (sensevoice-int8).

The 150 service is batch (POST /asr with a WAV file), so this client segments
the 16 kHz PCM stream on silence and sends one utterance per request. The
public interface matches host.sensetime_asr.RealtimeASR so HostRunner can
switch backends with HOST_ASR_BACKEND.
"""
import io
import os
import queue
import threading
import time
import wave

import numpy as np
import requests

from utils.logger import logger

ASR_URL = os.getenv("HOST_ASR_URL", "http://127.0.0.1:18800").rstrip("/")
SAMPLE_RATE = 16000
FRAME_BYTES = SAMPLE_RATE * 2 // 10  # 100 ms, 3200 bytes
VAD_RMS = float(os.getenv("HOST_ASR_VAD_RMS", "0.008"))
PRE_ROLL_FRAMES = 3
SILENCE_FRAMES = 6          # 600 ms
MIN_SPEECH_FRAMES = 3       # 300 ms
MAX_SPEECH_FRAMES = 180     # 18 s

# Optional Smart Turn v3.2 integration (default OFF). When HOST_SMART_TURN=1,
# a pause only ends the utterance if the model says the turn is complete.
# Short utterances (<2 s, e.g. “下一项/散会”) never call the detector.
SMART_TURN_MIN_SPEECH_FRAMES = 20   # >2 s
SMART_TURN_EXTRA_SILENCE_FRAMES = 12  # wait at most 1.2 s more


def _smart_turn_enabled() -> bool:
    return os.getenv("HOST_SMART_TURN", "").strip().lower() in ("1", "true", "yes", "on")


# SenseVoice frequently writes the host name as a kun-yu homophone. Keep the
# transcript readable and make the brain's wake-word match deterministic.
_NAME_FIXES = ("昆宇", "坤宇", "鲲宇", "昆语", "会雨", "慧语", "汇语", "惠宇", "慧宇")


def _fix_name(text: str) -> str:
    for wrong in _NAME_FIXES:
        text = text.replace(wrong, "鲲语")
    return text


def _wav_bytes(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def _rms(frame: bytes) -> float:
    samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples * samples)))


class KuntaiASR:
    """Runs segmentation and HTTP ASR in dedicated threads; callbacks fire there."""

    def __init__(self, on_final, on_delta=None, on_error=None):
        self.name = "ASR-150"
        self.on_final = on_final
        self.on_delta = on_delta
        self.on_error = on_error
        self.connected = False
        self.error = None
        self.sent = 0
        self.dropped = 0
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._queue = queue.Queue()
        self._worker = None
        self._pre = []
        self._frames = []
        self._speech = False
        self._silence_frames = 0
        self._speech_frames = 0
        self._smart_turn = None
        self._smart_turn_waiting = False
        if _smart_turn_enabled():
            # Lazy inside TurnDetector: no ONNX/model load until first pause.
            from host.turn_detector import TurnDetector

            self._smart_turn = TurnDetector()

    def start(self):
        try:
            resp = requests.get(f"{ASR_URL}/healthz", timeout=5)
            data = resp.json()
            ok = resp.status_code == 200 and bool(data.get("ok"))
        except Exception as e:
            self.error = f"150 ASR unreachable: {e}"
            ok = False
            logger.warning(self.error)
        if not ok:
            if not self.error:
                self.error = "150 ASR health check failed"
            self.connected = False
            self._ready.set()
            return
        self.connected = True
        self.error = None
        self._worker = threading.Thread(target=self._run, name="kuntai-asr", daemon=True)
        self._worker.start()
        self._ready.set()
        logger.info("KunTai 150 ASR connected: %s", ASR_URL)

    def send_pcm(self, pcm: bytes):
        if not self.connected or self._stop.is_set():
            self.dropped += 1
            return
        with self._lock:
            for off in range(0, len(pcm), FRAME_BYTES):
                frame = pcm[off:off + FRAME_BYTES]
                if len(frame) < FRAME_BYTES:
                    frame = frame.ljust(FRAME_BYTES, b"\x00")
                self._pre.append(frame)
                if len(self._pre) > PRE_ROLL_FRAMES:
                    self._pre.pop(0)
                rms = _rms(frame)
                if rms >= VAD_RMS:
                    if not self._speech:
                        self._speech = True
                        self._frames = list(self._pre)
                        self._speech_frames = 1
                        self._silence_frames = 0
                        self._smart_turn_waiting = False
                    else:
                        self._frames.append(frame)
                        self._speech_frames += 1
                        self._silence_frames = 0
                        # Speech resumed while waiting for Smart Turn: keep going.
                        self._smart_turn_waiting = False
                    if self._speech_frames >= MAX_SPEECH_FRAMES:
                        self._flush_locked()
                elif self._speech:
                    self._frames.append(frame)
                    self._silence_frames += 1
                    if self._smart_turn_waiting:
                        if self._silence_frames >= SILENCE_FRAMES + SMART_TURN_EXTRA_SILENCE_FRAMES:
                            self._flush_locked()
                    elif self._silence_frames >= SILENCE_FRAMES:
                        if (self._smart_turn is not None
                                and self._speech_frames >= SMART_TURN_MIN_SPEECH_FRAMES):
                            self._smart_turn_waiting = self._turn_incomplete()
                        if not self._smart_turn_waiting:
                            self._flush_locked()

    def _turn_incomplete(self) -> bool:
        """Ask Smart Turn whether the utterance continues; called under _lock."""
        pcm = b"".join(self._frames)
        complete = self._smart_turn.is_complete(pcm, SAMPLE_RATE)
        prob = self._smart_turn.last_probability
        prob_text = f"{prob:.3f}" if prob is not None else "n/a"
        ms = self._smart_turn.last_inference_ms
        ms_text = f"{ms:.1f}ms" if ms is not None else "n/a"
        logger.info(
            "[%s] smart turn prob=%s (%s) -> %s; silence=%d/%d",
            self.name, prob_text, ms_text,
            "complete" if complete else "incomplete",
            self._silence_frames, SILENCE_FRAMES + SMART_TURN_EXTRA_SILENCE_FRAMES,
        )
        return not complete

    def _flush_locked(self):
        self._smart_turn_waiting = False
        if not self._speech:
            return
        frames = self._frames
        speech_frames = self._speech_frames
        self._frames = []
        self._pre = []
        self._speech = False
        self._silence_frames = 0
        self._speech_frames = 0
        if speech_frames < MIN_SPEECH_FRAMES:
            logger.info("[%s] discard short noise %.2fs", self.name, speech_frames / 10.0)
            return
        pcm = b"".join(frames)
        wav = _wav_bytes(pcm)
        self.sent += 1
        self._queue.put((wav, len(pcm) / 2 / SAMPLE_RATE))
        logger.info(
            "[%s] utterance queued: speech=%.1fs audio=%.1fs",
            self.name, speech_frames / 10.0, len(pcm) / 2 / SAMPLE_RATE,
        )

    def _transcribe(self, wav: bytes) -> str:
        resp = requests.post(
            f"{ASR_URL}/asr",
            files={"file": ("utterance.wav", wav, "audio/wav")},
            timeout=(2, 10),
        )
        data = resp.json()
        return _fix_name((data.get("text") or "").strip())

    def _run(self):
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                wav, audio_sec = item
                t0 = time.perf_counter()
                text = self._transcribe(wav)
                if text:
                    logger.info(
                        "[%s] %.3fs audio=%.1fs text=%s",
                        self.name, time.perf_counter() - t0, audio_sec, text,
                    )
                    if self.on_final:
                        try:
                            self.on_final(text)
                        except Exception:
                            logger.exception("[%s] on_final failed:", self.name)
                else:
                    logger.info("[%s] empty transcript audio=%.1fs", self.name, audio_sec)
            except Exception as e:
                self.error = str(e)
                logger.warning("[%s] request failed: %s", self.name, e)
                if self.on_error:
                    try:
                        self.on_error(self.error)
                    except Exception:
                        pass
            finally:
                self._queue.task_done()

    def finish(self):
        with self._lock:
            if self._speech:
                self._flush_locked()
        deadline = time.time() + 10
        while self._queue.unfinished_tasks and time.time() < deadline:
            time.sleep(0.1)

    def close(self):
        self._stop.set()
        with self._lock:
            if self._speech:
                self._flush_locked()
        self._queue.put(None)
        if self._worker:
            self._worker.join(timeout=5)
        self.connected = False
