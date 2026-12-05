"""Meeting audio sources: Windows WASAPI loopback and WAV file feeder."""
import os
import threading
import time

import numpy as np
try:
    import soundcard as sc
except Exception:  # 150 等无音频设备的机器没有 soundcard/无 PulseAudio
    sc = None
import soundfile as sf

try:
    import resampy
except Exception:
    resampy = None

from utils.logger import logger

SAMPLE_RATE = 16000
FRAME_MS = 100
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 1600

# 设备在 start() 里同步解析：打不开收音设备就当成启动失败，
# 不能让主持人开场后才发现自己在对着空气开会。
MIC_MISSING_HINT = "本机没有可用的麦克风，请在「输入源」里改选「电脑声音」"
SPEAKER_MISSING_HINT = "没有找到可用的扬声器，采集不到电脑声音，请检查声音输出设备"


def _resolve_error(hint, exc):
    detail = str(exc).strip()
    return RuntimeError(hint + ("（%s）" % detail if detail else ""))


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
    if sc is None:
        return out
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
        self._mic = None
        self.error = None
        self.frames = 0
        self.last_rms = 0.0

    def start(self):
        if sc is None:
            raise RuntimeError("服务端没有音频设备（soundcard 不可用），请改用浏览器收音")
        self._mic = self._resolve_mic()
        self._thread = threading.Thread(target=self._run, name="loopback-capture", daemon=True)
        self._thread.start()

    def _resolve_mic(self):
        try:
            if self.device:
                mic = sc.get_microphone(id=self.device, include_loopback=True)
            else:
                spk = sc.default_speaker()
                mic = sc.get_microphone(id=str(spk.name), include_loopback=True) if spk else None
        except Exception as e:
            if self.device:
                raise RuntimeError("所选电脑声音设备不可用，请点「刷新设备」后重选（%s）" % e) from e
            raise _resolve_error(SPEAKER_MISSING_HINT, e) from e
        if mic is None:
            raise RuntimeError(SPEAKER_MISSING_HINT)
        return mic

    def _run(self):
        try:
            mic = self._mic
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
        self._mic = None
        self.error = None
        self.frames = 0
        self.last_rms = 0.0

    def start(self):
        if sc is None:
            raise RuntimeError("服务端没有音频设备（soundcard 不可用），请改用浏览器收音")
        self._mic = self._resolve_mic()
        self._thread = threading.Thread(target=self._run, name="mic-capture", daemon=True)
        self._thread.start()

    def _resolve_mic(self):
        try:
            if self.device:
                mic = sc.get_microphone(id=self.device, include_loopback=False)
            else:
                mic = sc.default_microphone()
        except Exception as e:
            if self.device:
                raise RuntimeError("所选麦克风不可用，请点「刷新设备」后重选（%s）" % e) from e
            raise _resolve_error(MIC_MISSING_HINT, e) from e
        if mic is None:
            raise RuntimeError(MIC_MISSING_HINT)
        return mic

    def _run(self):
        try:
            mic = self._mic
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


class ClientAudioSource:
    """浏览器采集：页面经 WebSocket 推 16k PCM16，服务端按 100ms 重切帧。

    150 上没有声卡/PulseAudio，soundcard 不可用，会议声音改由本机浏览器
    （getDisplayMedia 系统音频或虚拟回环设备）采集后送到服务端。
    """

    requires_connection = True

    def __init__(self, on_frame):
        self.on_frame = on_frame
        self.connected = False
        self.error = None
        self.frames = 0
        self.last_rms = 0.0
        self.started_at = None
        self.completed = False
        self._stop = threading.Event()
        self._buf = np.zeros(0, dtype=np.float32)
        self._agc = _AGC()

    def start(self):
        self.started_at = time.time()

    def stop(self):
        self._stop.set()
        self.disconnect()

    def disconnect(self):
        self.connected = False
        self.last_rms = 0.0
        self._buf = np.zeros(0, dtype=np.float32)

    def feed_pcm(self, pcm: bytes):
        if self._stop.is_set():
            return
        self.connected = True
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        if samples.size == 0:
            return
        if self._buf.size:
            samples = np.concatenate([self._buf, samples])
        while samples.size >= FRAME_SAMPLES:
            frame = samples[:FRAME_SAMPLES]
            samples = samples[FRAME_SAMPLES:]
            frame = self._agc.apply(frame)
            self.last_rms = float(np.sqrt(np.mean(frame ** 2)))
            self.on_frame(pcm16(frame))
            self.frames += 1
        self._buf = samples


class SilentSource:
    """仅播放：没有音频输入也允许开会，主持人照常播报，但不听会。

    150 无声卡时，页面可能拿不到浏览器音频（未共享系统音频/没有麦克风）。
    这类场景不能把整场会议卡在“设备未就绪”上，用一个空输入源占位即可。
    """

    requires_connection = False

    def __init__(self, on_frame=None):
        self.on_frame = on_frame
        self.connected = True
        self.error = None
        self.frames = 0
        self.last_rms = 0.0
        self.started_at = time.time()
        self.completed = False

    def start(self):
        self.started_at = time.time()
        self.connected = True

    def stop(self):
        self.connected = False


class WavFeeder:
    def __init__(self, path, on_frame, realtime=True, speed=1.0):
        self.path = path
        self.on_frame = on_frame
        self.realtime = realtime
        self.speed = max(0.1, float(speed or 1.0))
        self._stop = threading.Event()
        self._thread = None
        self.started_at = None
        self.completed = False
        self.error = None
        self.frames = 0

    def start(self):
        if not os.path.isfile(self.path):
            raise RuntimeError("录音文件不存在：%s" % self.path)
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
            self.started_at = time.time()
            start = time.monotonic()
            for i in range(0, len(data), FRAME_SAMPLES):
                if self._stop.is_set():
                    break
                frame = data[i:i + FRAME_SAMPLES]
                if len(frame) < FRAME_SAMPLES:
                    frame = np.pad(frame, (0, FRAME_SAMPLES - len(frame)))
                self.last_rms = float(np.sqrt(np.mean(frame ** 2)))
                self.on_frame(pcm16(frame))
                self.frames += 1
                if self.realtime:
                    deadline = start + self.frames * FRAME_MS / 1000.0 / self.speed
                    self._stop.wait(max(0, deadline - time.monotonic()))
            self.completed = True
            logger.info("WAV feeder completed: %s (%d frames)", self.path, self.frames)
        except Exception as e:
            self.error = str(e)
            logger.exception("WAV feeder failed:")

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
