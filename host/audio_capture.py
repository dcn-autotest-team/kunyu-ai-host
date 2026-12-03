"""Meeting audio sources: Windows WASAPI loopback and WAV file feeder."""
import threading
import time

import numpy as np
import soundcard as sc
import soundfile as sf

try:
    import resampy
except Exception:
    resampy = None

from utils.logger import logger

SAMPLE_RATE = 16000
FRAME_MS = 100
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 1600


def pcm16(frame: np.ndarray) -> bytes:
    return (np.clip(frame, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()


class _AGC:
    """Lift quiet WASAPI audio; loopback can be 40+ dB down."""

    def __init__(self, target=0.6, max_gain=200.0):
        self.peak = 1e-4
        self.target = target
        self.max_gain = max_gain

    def apply(self, frame: np.ndarray) -> np.ndarray:
        peak = float(np.max(np.abs(frame))) if frame.size else 0.0
        self.peak = max(peak, self.peak * 0.995, 1e-4)
        gain = min(self.max_gain, max(1.0, self.target / self.peak))
        return np.clip(frame * gain, -1.0, 1.0)


def list_input_devices():
    """Return real microphones and loopback devices with a kind label."""
    out = []
    try:
        for m in sc.all_microphones(include_loopback=False):
            out.append({"name": m.name, "id": m.id, "isloopback": False, "kind": "mic"})
    except Exception as e:
        logger.warning("list microphones failed: %s", e)
    try:
        for m in sc.all_microphones(include_loopback=True):
            if getattr(m, "isloopback", False):
                out.append({"name": m.name, "id": m.id, "isloopback": True, "kind": "loopback"})
    except Exception as e:
        logger.warning("list loopback devices failed: %s", e)
    return out


def list_loopback_devices():
    return [x for x in list_input_devices() if x["isloopback"]]


class LoopbackCapture:
    def __init__(self, on_frame, device=None):
        self.on_frame = on_frame
        self.device = device
        self._stop = threading.Event()
        self._thread = None
        self.error = None
        self.frames = 0
        self.last_rms = 0.0

    def start(self):
        self._thread = threading.Thread(target=self._run, name="loopback-capture", daemon=True)
        self._thread.start()

    def _resolve_mic(self):
        if self.device:
            try:
                return sc.get_microphone(id=self.device, include_loopback=True)
            except Exception:
                pass
        spk = sc.default_speaker()
        return sc.get_microphone(id=str(spk.name), include_loopback=True)

    def _run(self):
        try:
            mic = self._resolve_mic()
            agc = _AGC()
            logger.info("Loopback capture: %s", mic.name)
            with mic.recorder(samplerate=SAMPLE_RATE, channels=1, blocksize=FRAME_SAMPLES) as rec:
                while not self._stop.is_set():
                    data = rec.record(numframes=FRAME_SAMPLES)
                    if data.ndim > 1:
                        data = data[:, 0]
                    frame = agc.apply(data.astype(np.float32))
                    self.last_rms = float(np.sqrt(np.mean(frame ** 2)))
                    self.on_frame(pcm16(frame))
                    self.frames += 1
        except Exception as e:
            self.error = str(e)
            logger.exception("Loopback capture failed:")

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)


class MicrophoneCapture:
    def __init__(self, on_frame, device=None):
        self.on_frame = on_frame
        self.device = device
        self._stop = threading.Event()
        self._thread = None
        self.error = None
        self.frames = 0
        self.last_rms = 0.0

    def start(self):
        self._thread = threading.Thread(target=self._run, name="mic-capture", daemon=True)
        self._thread.start()

    def _resolve_mic(self):
        if self.device:
            try:
                return sc.get_microphone(id=self.device, include_loopback=False)
            except Exception:
                pass
        return sc.default_microphone()

    def _run(self):
        try:
            mic = self._resolve_mic()
            if mic is None:
                raise RuntimeError("no microphone available")
            agc = _AGC(target=0.4, max_gain=8.0)
            logger.info("Microphone capture: %s", mic.name)
            with mic.recorder(samplerate=SAMPLE_RATE, channels=1, blocksize=FRAME_SAMPLES) as rec:
                while not self._stop.is_set():
                    data = rec.record(numframes=FRAME_SAMPLES)
                    if data.ndim > 1:
                        data = data[:, 0]
                    frame = agc.apply(data.astype(np.float32))
                    self.last_rms = float(np.sqrt(np.mean(frame ** 2)))
                    self.on_frame(pcm16(frame))
                    self.frames += 1
        except Exception as e:
            self.error = str(e)
            logger.exception("Microphone capture failed:")

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)


class WavFeeder:
    def __init__(self, path, on_frame, realtime=True, speed=1.0):
        self.path = path
        self.on_frame = on_frame
        self.realtime = realtime
        self.speed = max(0.1, float(speed or 1.0))
        self._stop = threading.Event()
        self._thread = None
        self.completed = False
        self.error = None
        self.frames = 0

    def start(self):
        self._thread = threading.Thread(target=self._run, name="wav-feeder", daemon=True)
        self._thread.start()

    def _run(self):
        try:
            data, sr = sf.read(self.path)
            if data.ndim > 1:
                data = data[:, 0]
            data = data.astype(np.float32)
            if sr != SAMPLE_RATE:
                if resampy is None:
                    raise RuntimeError("resampy unavailable for resampling")
                data = resampy.resample(data, sr_orig=sr, sr_new=SAMPLE_RATE)
            peak = float(np.max(np.abs(data))) or 1.0
            data = data * (0.8 / peak)
            for i in range(0, len(data), FRAME_SAMPLES):
                if self._stop.is_set():
                    break
                frame = data[i:i + FRAME_SAMPLES]
                if len(frame) < FRAME_SAMPLES:
                    frame = np.pad(frame, (0, FRAME_SAMPLES - len(frame)))
                self.on_frame(pcm16(frame))
                self.frames += 1
                if self.realtime:
                    time.sleep(FRAME_MS / 1000.0 / self.speed)
            self.completed = True
            logger.info("WAV feeder completed: %s (%d frames)", self.path, self.frames)
        except Exception as e:
            self.error = str(e)
            logger.exception("WAV feeder failed:")

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
