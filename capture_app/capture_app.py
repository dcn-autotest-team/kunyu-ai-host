#!/usr/bin/env python3
"""Kunyu external audio capture app (Windows mic + WASAPI loopback).

The web page (``host.html?capture=app``) only renders the avatar picture and
the meeting controls.  This small program captures the local microphone and
the playback of the meeting software (WASAPI loopback), runs acoustic echo
cancellation (AEC) and a voice-activity detector locally, and streams 16 kHz
mono PCM16 frames to the existing ``/api/host/audio`` WebSocket.

Design constraints:

* Windows: ``soundcard`` provides both a normal microphone and the loopback
  of the default speaker.  No virtual driver is installed.
* Development on Linux/macOS: ``sounddevice`` (or ``soundcard``) captures the
  ordinary microphone only.  WASAPI loopback does not exist there, so the app
  falls back to mic-only and AEC is disabled with a clear note.
* The package is self-contained: copy the whole ``capture_app`` folder to the
  Windows demo machine, run ``start.cmd``, no imports from ``web/``/``host/``.
* Audio is always 16 kHz, mono, 100 ms frames (1600 samples), matching the
  existing ``ClientAudioSource`` on the server.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import queue
import random
import ssl
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Iterable, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import numpy as np

# Running as ``python capture_app/capture_app.py`` puts that folder on
# sys.path, while tests import the package.  Support both.
try:  # pragma: no cover - import style depends on how it is launched
    from capture_app.aec import (DelayAligner, DelayEstimator, EchoCanceller,
                                 EnergyZcrVad, rms)
except ImportError:  # pragma: no cover
    from aec import (DelayAligner, DelayEstimator, EchoCanceller,
                     EnergyZcrVad, rms)

SAMPLE_RATE = 16000
FRAME_MS = 100
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 1600
DEFAULT_SERVER = "https://127.0.0.1:8010"
DEFAULT_WS_PATH = "/api/host/audio"
APP_SOURCE = "app"

_ENV = {
    "server": "KUNYU_CAPTURE_SERVER",
    "mic": "KUNYU_CAPTURE_MIC",
    "loopback": "KUNYU_CAPTURE_LOOPBACK",
    "capture_rate": "KUNYU_CAPTURE_RATE",
    "aec": "KUNYU_CAPTURE_AEC",
    "vad_threshold_db": "KUNYU_CAPTURE_VAD_DB",
    "vad_zcr_max": "KUNYU_CAPTURE_ZCR_MAX",
    "vad_gate": "KUNYU_CAPTURE_VAD_GATE",
    "insecure": "KUNYU_CAPTURE_INSECURE",
    "no_mic": "KUNYU_CAPTURE_NO_MIC",
    "ca_file": "KUNYU_CAPTURE_CA_FILE",
    "block_ms": "KUNYU_CAPTURE_BLOCK_MS",
}


def _env(name: str, default=None):
    return os.getenv(_ENV[name], default)


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


def pcm16(frame: np.ndarray) -> bytes:
    data = np.asarray(frame, dtype=np.float32).reshape(-1)
    return (np.clip(data, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()


# ──────────────────────────────────────────────────────────────────────────
# Resampling / framing
# ──────────────────────────────────────────────────────────────────────────
class StreamResampler:
    """Streaming windowed-sinc resampler (anti-aliased, numpy only).

    WASAPI is opened at a native-ish rate (48 kHz by default) and the result
    is converted to 16 kHz here.  A 32-tap Hann-windowed sinc is enough for
    speech and cheap enough to run three times per second on one core.
    """

    def __init__(self, in_rate: int, out_rate: int = SAMPLE_RATE, taps: int = 32):
        self.in_rate = int(in_rate)
        self.out_rate = int(out_rate)
        self.taps = max(8, int(taps))
        if self.taps % 2:
            self.taps += 1
        self._half = self.taps // 2
        self._ratio = float(self.in_rate) / float(self.out_rate)
        self._cutoff = min(1.0, 1.0 / max(self._ratio, 1.0)) * 0.94
        self._window = np.hanning(self.taps + 1)[:self.taps].astype(np.float64)
        self._buf = np.zeros(self.taps, dtype=np.float64)
        self._phase = float(self.taps)  # next output position in _buf

    def reset(self):
        self._buf = np.zeros(self.taps, dtype=np.float64)
        self._phase = float(self.taps)

    def process(self, block: np.ndarray) -> np.ndarray:
        data = np.asarray(block, dtype=np.float32).reshape(-1)
        if data.size == 0:
            return np.zeros(0, dtype=np.float32)
        if self.in_rate == self.out_rate:
            return data.copy()
        self._buf = np.concatenate([self._buf, data.astype(np.float64)])
        out = []
        while self._phase + self._half < self._buf.size:
            index = int(math.floor(self._phase))
            frac = self._phase - index
            lo = index - self._half
            hi = index + self._half
            if lo < 0 or hi > self._buf.size:
                break
            segment = self._buf[lo:hi]
            offsets = np.arange(-self._half, self._half, dtype=np.float64) - frac
            kernel = np.sinc(offsets * self._cutoff) * self._window
            kernel /= float(np.sum(kernel) + 1e-12)
            out.append(float(np.dot(segment, kernel)))
            self._phase += self._ratio
        consumed = int(math.floor(self._phase)) - self._half
        if consumed > 0:
            self._buf = self._buf[consumed:]
            self._phase -= consumed
        if not out:
            return np.zeros(0, dtype=np.float32)
        return np.asarray(out, dtype=np.float32)


@dataclass
class PipelineStatus:
    frames: int = 0
    sent_frames: int = 0
    input_rms: float = 0.0
    output_rms: float = 0.0
    vad_speech: bool = False
    vad_db: float = -120.0
    zcr: float = 0.0
    erle_db: float = 0.0
    delay_ms: float = 0.0
    double_talk: bool = False
    aec_enabled: bool = False
    vad_gate: bool = False
    double_talk_frames: int = 0


class CapturePipeline:
    """Mic + reference blocks -> AEC -> VAD -> 100 ms PCM frames."""

    def __init__(self, input_rate: int, frame_ms: int = FRAME_MS,
                 aec_enabled: bool = True, vad_threshold_db: float = -35.0,
                 vad_zcr_max: float = 0.45, vad_gate: bool = False,
                 filter_ms: float = 64.0, mu: float = 0.5,
                 max_delay_ms: float = 300.0):
        self.input_rate = int(input_rate)
        self.frame_samples = SAMPLE_RATE * int(frame_ms) // 1000
        self.mic_resampler = StreamResampler(self.input_rate)
        self.ref_resampler = StreamResampler(self.input_rate)
        self.aec_enabled = bool(aec_enabled)
        self.aec = EchoCanceller(SAMPLE_RATE, filter_ms=filter_ms, mu=mu) \
            if self.aec_enabled else None
        self.vad = EnergyZcrVad(threshold_db=vad_threshold_db, zcr_max=vad_zcr_max)
        self.vad_gate = bool(vad_gate)
        self._vad_hangover = 0
        self.vad_hangover_frames = 3  # 300 ms
        self.delay = DelayEstimator(SAMPLE_RATE, max_delay_ms=max_delay_ms)
        self.aligner = DelayAligner(self.delay.max_delay, self.frame_samples)
        self._mic_pending = np.zeros(0, dtype=np.float32)
        self._ref_pending = np.zeros(0, dtype=np.float32)
        self._mic_hist = np.zeros(0, dtype=np.float32)
        self._ref_hist = np.zeros(0, dtype=np.float32)
        self._history = SAMPLE_RATE * 2
        self.status = PipelineStatus(aec_enabled=self.aec_enabled,
                                     vad_gate=self.vad_gate)

    def _append(self, name: str, data: np.ndarray, limit: int):
        buf = getattr(self, name)
        buf = np.concatenate([buf, data])
        if buf.size > limit:
            buf = buf[-limit:]
        setattr(self, name, buf)

    def feed(self, mic_block: np.ndarray,
             ref_block: Optional[np.ndarray] = None) -> list[bytes]:
        """Consume one native-rate block, return 0..n 1600-sample PCM16 frames."""
        mic16 = self.mic_resampler.process(mic_block)
        if ref_block is None:
            ref16 = np.zeros_like(mic16)
        else:
            ref16 = self.ref_resampler.process(ref_block)
        # Both resamplers can be one sample apart at a block boundary; keep
        # the streams time-aligned by truncating to the common length.
        n = min(mic16.size, ref16.size)
        if n == 0:
            return []
        mic16 = mic16[:n]
        ref16 = ref16[:n]
        self._append("_mic_pending", mic16, self.frame_samples * 4)
        self._append("_ref_pending", ref16, self.frame_samples * 4)
        frames = []
        while (self._mic_pending.size >= self.frame_samples
               and self._ref_pending.size >= self.frame_samples):
            mic_frame = self._mic_pending[:self.frame_samples]
            ref_frame = self._ref_pending[:self.frame_samples]
            self._mic_pending = self._mic_pending[self.frame_samples:]
            self._ref_pending = self._ref_pending[self.frame_samples:]
            frames.append(self._process_frame(mic_frame, ref_frame))
        return frames

    def _process_frame(self, mic_frame: np.ndarray,
                       ref_frame: np.ndarray) -> bytes:
        mic_frame = np.asarray(mic_frame, dtype=np.float32)
        ref_frame = np.asarray(ref_frame, dtype=np.float32)
        self._append("_mic_hist", mic_frame, self._history)
        self._append("_ref_hist", ref_frame, self._history)
        lag = self.delay.update(mic_frame, ref_frame) if self.aec_enabled else 0
        self.aligner.push(ref_frame)
        aec_info = {}
        if self.aec_enabled and self.aec is not None:
            aligned = self.aligner.take(self.frame_samples, lag)
            output, aec_info = self.aec.process(mic_frame, aligned)
        else:
            output = mic_frame
        vad = self.vad.analyze(output)
        if vad.is_speech:
            self._vad_hangover = self.vad_hangover_frames
        elif self._vad_hangover > 0:
            self._vad_hangover -= 1
        if self.vad_gate and not vad.is_speech and self._vad_hangover == 0:
            output = np.zeros_like(output)
        status = self.status
        status.frames += 1
        status.input_rms = float(rms(mic_frame))
        status.output_rms = float(rms(output))
        status.vad_speech = bool(vad.is_speech)
        status.vad_db = float(vad.rms_dbfs)
        status.zcr = float(vad.zcr)
        status.erle_db = float(aec_info.get("erle_db", 0.0))
        status.double_talk = bool(aec_info.get("double_talk", False))
        status.double_talk_frames = int(aec_info.get("double_talk_frames", 0))
        status.delay_ms = float(lag) / SAMPLE_RATE * 1000.0
        return pcm16(output)


# ──────────────────────────────────────────────────────────────────────────
# WebSocket client
# ──────────────────────────────────────────────────────────────────────────
def build_ws_url(server: str, source: str = APP_SOURCE) -> str:
    """Turn ``https://host:8010`` into ``wss://host:8010/api/host/audio?source=app``."""
    raw = (server or "").strip()
    if not raw:
        raw = DEFAULT_SERVER
    if "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    scheme = {"http": "ws", "https": "wss", "ws": "ws", "wss": "wss"}.get(
        parts.scheme.lower(), "wss")
    path = parts.path or DEFAULT_WS_PATH
    if path in ("", "/"):
        path = DEFAULT_WS_PATH
    elif not path.endswith(DEFAULT_WS_PATH):
        path = path.rstrip("/") + DEFAULT_WS_PATH
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k != "source"]
    query.append(("source", source))
    return urlunsplit((scheme, parts.netloc, path, urlencode(query), ""))


def _ssl_context(insecure: bool, ca_file: Optional[str]) -> Optional[ssl.SSLContext]:
    if ca_file:
        ctx = ssl.create_default_context(cafile=ca_file)
    else:
        ctx = ssl.create_default_context()
    if insecure:
        # Demo machines often use a self-signed certificate on the meeting
        # host.  This is an explicit opt-in switch, never the default.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


class ReconnectingPcmSocket:
    """PCM sender with exponential-backoff reconnect (sync websockets client).

    ``send`` never blocks the capture thread: a bounded queue keeps the most
    recent frames and drops the oldest when the uplink stalls.  The sender
    thread reconnects forever until ``stop`` is called, so a Wi-Fi blip or a
    server restart does not kill the capture app.
    """

    def __init__(self, url: str, insecure: bool = False,
                 ca_file: Optional[str] = None, backoff_base: float = 1.0,
                 backoff_max: float = 30.0, queue_max: int = 32,
                 on_event=None):
        self.url = build_ws_url(url)
        self.insecure = bool(insecure)
        self.ca_file = ca_file
        self.backoff_base = max(0.02, float(backoff_base))
        self.backoff_max = max(self.backoff_base, float(backoff_max))
        self._queue: queue.Queue = queue.Queue(maxsize=max(2, int(queue_max)))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._on_event = on_event
        self.connected = False
        self.sent_frames = 0
        self.reconnects = 0
        self.connections = 0
        self.last_error: Optional[str] = None
        self._lock = threading.Lock()

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="pcm-ws",
                                        daemon=True)
        self._thread.start()

    def send(self, pcm: bytes):
        if self._stop.is_set() or not pcm:
            return
        try:
            self._queue.put_nowait(pcm)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(pcm)
            except queue.Full:
                pass

    def stop(self):
        self._stop.set()
        try:
            self._queue.put_nowait(b"")
        except queue.Full:
            pass
        if self._thread:
            self._thread.join(timeout=5)
        self._thread = None
        self.connected = False

    def _notify(self, event: str, **fields):
        if self._on_event:
            try:
                self._on_event(event, fields)
            except Exception:
                pass

    def _connect(self):
        from websockets.sync.client import connect
        ssl_ctx = _ssl_context(self.insecure, self.ca_file) \
            if self.url.startswith("wss") else None
        return connect(self.url, ssl=ssl_ctx, max_size=None,
                       open_timeout=8, close_timeout=3)

    def _start_reader(self, ws) -> dict:
        """读取服务端文本消息；code!=0 视为拒绝，4001 视为被其它实例接管。"""
        from websockets.exceptions import ConnectionClosed

        fatal = {"message": None, "closed": threading.Event(), "stop": False}

        def reader():
            while not self._stop.is_set():
                try:
                    msg = ws.recv(timeout=1)
                except TimeoutError:
                    continue
                except ConnectionClosed as exc:
                    # 服务端在另一采集器接管时用 4001 关闭旧连接：
                    # 旧实例必须退出，不能把连接抢回来造成两个实例反复互踢。
                    if getattr(exc, "code", None) == 4001:
                        rcvd = getattr(exc, "rcvd", None)
                        reason = str(getattr(rcvd, "reason", "") or "").strip() \
                            if rcvd is not None else \
                            str(getattr(exc, "reason", "") or "").strip()
                        fatal["message"] = ("本实例已被另一个采集器接管"
                                            + (("：%s" % reason) if reason else ""))
                        fatal["stop"] = True
                    return
                except Exception:
                    return
                if not isinstance(msg, str):
                    continue
                try:
                    data = json.loads(msg)
                except Exception:
                    continue
                if isinstance(data, dict) and data.get("code") not in (None, 0):
                    fatal["message"] = (data.get("msg") or data.get("message")
                                        or "服务器拒绝采集连接")
                    try:
                        ws.close()
                    except Exception:
                        pass
                    return
            # 读取线程退出（对端关闭）时通知发送循环尽快结束当前连接
            fatal["closed"].set()

        def _wrap():
            try:
                reader()
            finally:
                fatal["closed"].set()
        threading.Thread(target=_wrap, name="pcm-ws-reader", daemon=True).start()
        return fatal

    def _run(self):
        from websockets.exceptions import ConnectionClosed
        backoff = self.backoff_base
        while not self._stop.is_set():
            err = None
            fatal_msg = None
            fatal = None
            try:
                with self._connect() as ws:
                    with self._lock:
                        self.connected = True
                        self.connections += 1
                        self.last_error = None
                    self._notify("connected", url=self.url)
                    backoff = self.backoff_base
                    fatal = self._start_reader(ws)
                    try:
                        while not self._stop.is_set() and not fatal["closed"].is_set():
                            try:
                                pcm = self._queue.get(timeout=0.5)
                            except queue.Empty:
                                continue
                            if not pcm:
                                continue
                            ws.send(pcm)
                            self.sent_frames += 1
                    finally:
                        # 发送循环可能先撞上服务端关闭（ConnectionClosed），而读取线程
                        # 还没读到关闭前排队的 {"code": -1, ...} 拒绝原因。这里等读取
                        # 线程收尾，避免把“会议未开始/采集模式不符”误判成可重连断线。
                        if fatal is not None:
                            fatal["closed"].wait(1.0)
                            fatal_msg = fatal.get("message")
            except (ConnectionClosed, OSError, TimeoutError, ssl.SSLError) as exc:
                err = str(exc) or exc.__class__.__name__
            except Exception as exc:  # ImportError/InvalidURI/other
                err = "%s: %s" % (exc.__class__.__name__, exc)
            if fatal_msg:
                err = fatal_msg
            elif err is None and fatal is not None and fatal.get("closed").is_set():
                err = "服务器关闭了采集连接"
            with self._lock:
                self.connected = False
                self.last_error = err
            if err is None:
                # stop() 在连接正常时触发：不是断线，直接退出，避免把
                # 停止误报成一次重连失败。
                break
            if fatal_msg:
                if fatal is not None and fatal.get("stop"):
                    self._notify("rejected", error=err, fatal=True,
                                 hint="本实例已被另一个采集器接管，已停止。")
                    break
                # 会议未开始/采集模式不符等：保持等待并自动重连。
                # 用户先开采集器还是先点「开始听会」都可以，会议一开始就能接上。
                hint = "请先在浏览器点「开始听会」；采集器会自动连接。"
                self._notify("rejected", error=err, hint=hint)
                if self._stop.is_set():
                    break
                with self._lock:
                    self.reconnects += 1
                self._stop.wait(2.0)
                backoff = self.backoff_base
                continue
            self._notify("disconnected", error=err)
            if self._stop.is_set():
                break
            with self._lock:
                self.reconnects += 1
            delay = min(self.backoff_max, backoff)
            delay *= 0.8 + random.random() * 0.4
            self._stop.wait(delay)
            backoff = min(self.backoff_max, backoff * 2.0)
        self.connected = False


# ──────────────────────────────────────────────────────────────────────────
# Device backend
# ──────────────────────────────────────────────────────────────────────────
@dataclass
class DeviceInfo:
    name: str
    id: str
    kind: str = "mic"          # "mic" or "loopback"


@dataclass
class DeviceInventory:
    mics: list[DeviceInfo] = field(default_factory=list)
    loopbacks: list[DeviceInfo] = field(default_factory=list)
    backend: Optional[str] = None
    loopback_supported: bool = False
    error: Optional[str] = None


def _soundcard_module():
    try:
        import soundcard as sc  # type: ignore
        return sc
    except Exception:
        return None


def _list_with_soundcard(sc, include_loopback: bool) -> list[DeviceInfo]:
    items = []
    try:
        for mic in sc.all_microphones(include_loopback=include_loopback):
            name = str(getattr(mic, "name", mic))
            try:
                mic_id = str(getattr(mic, "id", name))
            except Exception:
                mic_id = name
            is_loop = bool(getattr(mic, "isloopback", False))
            items.append(DeviceInfo(name=name, id=mic_id,
                                    kind="loopback" if is_loop else "mic"))
    except Exception:
        pass
    return items


def _list_with_sounddevice() -> list[DeviceInfo]:
    try:
        import sounddevice as sd  # type: ignore
    except Exception:
        return []
    items = []
    try:
        for idx, dev in enumerate(sd.query_devices()):
            if int(dev.get("max_input_channels") or 0) <= 0:
                continue
            name = str(dev.get("name") or ("输入设备 %d" % idx))
            items.append(DeviceInfo(name=name, id=str(idx), kind="mic"))
    except Exception:
        return []
    return items


def list_devices() -> DeviceInventory:
    """Enumerate microphones and WASAPI loopbacks for the UI/CLI."""
    inv = DeviceInventory()
    sc = _soundcard_module()
    if sc is not None:
        inv.backend = "soundcard"
        inv.mics = _list_with_soundcard(sc, include_loopback=False)
        inv.loopbacks = [d for d in _list_with_soundcard(sc, include_loopback=True)
                         if d.kind == "loopback"]
        inv.loopback_supported = bool(inv.loopbacks)
        if inv.mics or inv.loopbacks:
            return inv
    # Linux/macOS development fallback: ordinary input only.
    sd_items = _list_with_sounddevice()
    if sd_items:
        inv.backend = inv.backend or "sounddevice"
        inv.mics = inv.mics or sd_items
        inv.loopback_supported = False
        inv.error = ("当前平台没有 WASAPI loopback，只能采集麦克风；"
                     "回声消除已关闭。Windows 上请安装 soundcard：pip install soundcard")
        return inv
    if sc is not None:
        inv.error = "没有找到音频输入设备，请检查 Windows 声音设置中的麦克风。"
    else:
        inv.error = ("没有可用的音频后端。Windows 请执行 pip install soundcard；"
                     "开发机可安装 sounddevice：pip install sounddevice")
    return inv


def _find_device(devices, selector: Optional[str]) -> Optional[DeviceInfo]:
    if selector in (None, "", "default", "默认", "默认麦克风", "默认扬声器（loopback）"):
        return None
    devices = list(devices)
    selector = str(selector).strip()
    for dev in devices:
        if selector == dev.name or selector == dev.id:
            return dev
    for dev in devices:
        if selector.lower() in dev.name.lower():
            return dev
    return None


def _resolve_mic(sc, selector: Optional[str]):
    try:
        if selector in (None, "", "default", "默认", "默认麦克风"):
            mic = sc.default_microphone()
        else:
            found = _find_device(_list_with_soundcard(sc, include_loopback=False), selector)
            mic = sc.get_microphone(id=found.id if found else str(selector),
                                    include_loopback=False)
    except Exception as exc:
        raise RuntimeError(
            "所选麦克风不可用：%s。请确认 Windows 隐私设置允许应用访问麦克风，"
            "并在外挂程序里重新选择设备（%s）" % (selector or "默认麦克风", exc)
        ) from exc
    if mic is None:
        raise RuntimeError("本机没有可用的麦克风，请检查 Windows 声音输入设备")
    return mic


def _resolve_loopback(sc, selector: Optional[str]):
    if not sys.platform.startswith("win"):
        raise RuntimeError(
            "当前平台没有 WASAPI loopback（仅 Windows 支持系统回放采集）。"
            "开发自测请加 --no-aec 只采集麦克风；"
            "Windows 上请安装 soundcard：pip install soundcard"
        )
    try:
        if selector in (None, "", "default", "默认", "默认扬声器（loopback）"):
            speaker = sc.default_speaker()
            if speaker is None:
                raise RuntimeError("没有找到默认扬声器")
            mic = sc.get_microphone(id=str(speaker.name), include_loopback=True)
        else:
            found = _find_device(_list_with_soundcard(sc, include_loopback=True), selector)
            mic = sc.get_microphone(id=found.id if found else str(selector),
                                    include_loopback=True)
    except Exception as exc:
        raise RuntimeError(
            "采集不到系统回放（WASAPI loopback）：%s。请确认默认扬声器已启用、"
            "会议软件正在通过它播放声音；无需安装虚拟声卡驱动（%s）"
            % (selector or "默认扬声器", exc)
        ) from exc
    if mic is None:
        raise RuntimeError(
            "没有找到可用的扬声器 loopback。请确认 Windows 已启用默认播放设备；"
            "如只想采集麦克风，请勾选「关闭 AEC」或加 --no-aec"
        )
    return mic


@dataclass
class ResolvedDevices:
    backend: str
    mic: object
    mic_name: str
    loopback: object = None
    loopback_name: Optional[str] = None
    note: Optional[str] = None


def resolve_devices(config: "CaptureConfig") -> ResolvedDevices:
    """Resolve configured device selectors; raise actionable RuntimeErrors."""
    sc = _soundcard_module()
    if sys.platform.startswith("win"):
        if sc is None:
            raise RuntimeError(
                "未安装 soundcard，无法采集 Windows 系统回放（WASAPI loopback）。"
                "请先在虚拟环境执行：pip install soundcard，然后重新运行 start.cmd。"
                "本程序不会自动安装声卡驱动或修改系统设置。"
            )
        if config.no_mic:
            loop = _resolve_loopback(sc, config.loopback)
            loop_name = str(getattr(loop, "name", config.loopback or "默认扬声器"))
            return ResolvedDevices(
                "soundcard", None, "（无麦克风 · 仅系统回放）", loop, loop_name,
                "已启用“仅系统回放”：不采集麦克风，语音打断不可用。",
            )
        try:
            mic = _resolve_mic(sc, config.mic)
        except RuntimeError as mic_err:
            # 演示机没有麦克风时自动降级：保留系统回放采集（听会可用，打断不可用）
            try:
                loop = _resolve_loopback(sc, config.loopback)
            except Exception:
                raise mic_err
            loop_name = str(getattr(loop, "name", config.loopback or "默认扬声器"))
            return ResolvedDevices(
                "soundcard", None, "（无麦克风 · 仅系统回放）", loop, loop_name,
                "未检测到麦克风：自动切换为“仅系统回放”，语音打断不可用。",
            )
        name = str(getattr(mic, "name", config.mic or "默认麦克风"))
        loop = None
        loop_name = None
        if config.aec:
            loop = _resolve_loopback(sc, config.loopback)
            loop_name = str(getattr(loop, "name", config.loopback or "默认扬声器"))
        return ResolvedDevices("soundcard", mic, name, loop, loop_name)
    # Non-Windows dev fallback: sounddevice input, no loopback.
    if sc is not None:
        try:
            mic = _resolve_mic(sc, config.mic)
            return ResolvedDevices(
                "soundcard", mic, str(getattr(mic, "name", "麦克风")), None, None,
                "当前平台没有 WASAPI loopback：AEC 已关闭，仅用于开发自测。",
            )
        except Exception:
            pass
    try:
        import sounddevice as sd  # type: ignore
    except Exception as exc:
        raise RuntimeError(
            "开发机没有可用音频后端：请安装 sounddevice（pip install sounddevice），"
            "或把本目录拷到 Windows 演示机使用 soundcard。"
        ) from exc
    idx = None
    try:
        if config.mic not in (None, "", "default", "默认", "默认麦克风"):
            found = _find_device(
                [DeviceInfo(name=d["name"], id=str(i))
                 for i, d in enumerate(sd.query_devices())
                 if int(d.get("max_input_channels") or 0) > 0],
                config.mic)
            idx = int(found.id) if found else int(config.mic)
        dev = sd.query_devices(idx if idx is not None else sd.default.device[0])
    except Exception as exc:
        raise RuntimeError("开发机麦克风不可用：%s" % exc) from exc
    return ResolvedDevices(
        "sounddevice", idx, str(dev.get("name") or "麦克风"),
        None, None,
        "当前平台没有 WASAPI loopback：AEC 已关闭，仅用于开发自测。",
    )


class _SoundcardPair:
    """Context manager opening mic (and loopback) recorders at one rate."""

    def __init__(self, mic, loopback, rate: int, block: int):
        self._recorders = []
        self._stack = None
        self.rate = int(rate)
        self.mic = mic
        self.loopback = loopback
        self.block = int(block)

    def __enter__(self):
        from contextlib import ExitStack
        self._stack = ExitStack()
        try:
            self.mic_rec = None
            if self.mic is not None:
                self.mic_rec = self._stack.enter_context(
                    self.mic.recorder(samplerate=self.rate, channels=1,
                                      blocksize=self.block))
            self.ref_rec = None
            if self.loopback is not None:
                self.ref_rec = self._stack.enter_context(
                    self.loopback.recorder(samplerate=self.rate, channels=1,
                                           blocksize=self.block))
        except Exception:
            self._stack.close()
            raise
        return self

    def __exit__(self, *exc):
        if self._stack:
            self._stack.close()
        return False

    def read(self, numframes: int):
        ref = None
        if self.ref_rec is not None:
            ref = self.ref_rec.record(numframes=numframes)
        if self.mic_rec is None:
            # 仅系统回放模式：把 loopback 当作输出源，AEC 关闭
            if ref is None:
                raise RuntimeError("没有可用的音频输入（麦克风与系统回放都不可用）")
            return _mono(ref, numframes), None
        mic = self.mic_rec.record(numframes=numframes)
        return _mono(mic, numframes), (None if ref is None else _mono(ref, numframes))


def _mono(data, numframes: int) -> np.ndarray:
    arr = np.asarray(data, dtype=np.float32)
    if arr.ndim > 1:
        arr = arr[:, 0]
    if arr.size < numframes:
        arr = np.pad(arr, (0, numframes - arr.size))
    return arr[:numframes]


class _SounddeviceInput:
    """Blocking reader around sounddevice InputStream (dev fallback only)."""

    def __init__(self, device, rate: int, block: int):
        import sounddevice as sd  # type: ignore
        self._queue: queue.Queue = queue.Queue(maxsize=64)
        self._stream = sd.InputStream(
            samplerate=rate, channels=1, dtype="float32", blocksize=block,
            device=device, callback=self._callback,
        )

    def _callback(self, indata, frames, time_info, status):
        try:
            self._queue.put_nowait(np.asarray(indata[:, 0], dtype=np.float32))
        except queue.Full:
            pass

    def __enter__(self):
        self._stream.__enter__()
        return self

    def __exit__(self, *exc):
        return self._stream.__exit__(*exc)

    def read(self, numframes: int) -> np.ndarray:
        try:
            data = self._queue.get(timeout=3)
        except queue.Empty:
            raise RuntimeError("麦克风 3 秒没有数据，请检查设备是否被其他程序独占")
        return _mono(data, numframes)


@dataclass
class CaptureConfig:
    server: str = DEFAULT_SERVER
    mic: Optional[str] = None
    loopback: Optional[str] = None
    capture_rate: int = 48000
    frame_ms: int = FRAME_MS
    block_ms: int = 20
    aec: bool = True
    no_mic: bool = False
    vad_threshold_db: float = -35.0
    vad_zcr_max: float = 0.45
    vad_gate: bool = False
    filter_ms: float = 64.0
    mu: float = 0.5
    insecure: bool = False
    ca_file: Optional[str] = None
    status_interval: float = 1.0
    backoff_base: float = 1.0
    backoff_max: float = 30.0
    no_ui: bool = False
    ui: bool = True
    autostart: bool = False


class CaptureWorker:
    """Owns devices, pipeline and WebSocket sender in a background thread."""

    def __init__(self, config: CaptureConfig, log=None):
        self.config = config
        self._log = log or (lambda msg: print(msg, flush=True))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.ws: Optional[ReconnectingPcmSocket] = None
        self.pipeline: Optional[CapturePipeline] = None
        self.devices: Optional[ResolvedDevices] = None
        self.error: Optional[str] = None
        self.waiting_reason: Optional[str] = None
        self.running = False
        self.started_at: Optional[float] = None
        self.frames_emitted = 0
        self._status: dict = {}
        self._last_report = 0.0

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self.error = None
        self.devices = resolve_devices(self.config)  # raises actionable error
        self.ws = ReconnectingPcmSocket(
            self.config.server, insecure=self.config.insecure,
            ca_file=self.config.ca_file,
            backoff_base=self.config.backoff_base,
            backoff_max=self.config.backoff_max,
            on_event=self._on_ws_event,
        )
        self.ws.start()
        self._thread = threading.Thread(target=self._run, name="capture",
                                        daemon=True)
        self._thread.start()
        self.running = True
        self.started_at = time.time()

    def _on_ws_event(self, event: str, fields: dict):
        if event == "rejected":
            reason = str(fields.get("error") or "服务器拒绝采集连接")
            hint = str(fields.get("hint") or "")
            if fields.get("fatal"):
                # 被另一个采集器实例接管：本实例退出，避免两个实例互踢。
                self.error = ("%s %s" % (reason, hint)).strip()
                self._stop.set()
                self._log(self.error)
                return
            # 会议未开始/采集模式不符等拒绝都会在会议开始后恢复：
            # 不停止采集，保持等待并自动重连，减少现场操作顺序。
            self.waiting_reason = ("%s %s" % (reason, hint)).strip()
            self._log("等待会议开始：%s" % self.waiting_reason)
        elif event == "connected":
            self.waiting_reason = None
            self._log("已连接服务器")

    def _new_pipeline(self, rate: int) -> CapturePipeline:
        effective_aec = bool(self.config.aec and self.devices
                             and self.devices.mic is not None
                             and self.devices.loopback is not None)
        return CapturePipeline(
            rate, frame_ms=self.config.frame_ms, aec_enabled=effective_aec,
            vad_threshold_db=self.config.vad_threshold_db,
            vad_zcr_max=self.config.vad_zcr_max,
            vad_gate=self.config.vad_gate,
            filter_ms=self.config.filter_ms, mu=self.config.mu,
        )

    def _run(self):
        block_ms = max(5, int(self.config.block_ms))
        try:
            rates = [self.config.capture_rate, 48000, 44100, 32000, 16000]
            rates = [r for r in rates if r >= SAMPLE_RATE]
            if not sys.platform.startswith("win") or self.devices.backend == "sounddevice":
                rates = [self.config.capture_rate]
            last_error = None
            for rate in rates:
                block = max(64, int(rate * block_ms / 1000.0))
                try:
                    if self.devices.backend == "soundcard":
                        pair = _SoundcardPair(self.devices.mic, self.devices.loopback,
                                              rate, block)
                    else:
                        pair = None
                    self.pipeline = self._new_pipeline(rate)
                    if pair is not None:
                        with pair:
                            self._loop_soundcard(pair, block)
                    else:
                        inp = _SounddeviceInput(self.devices.mic, rate, block)
                        with inp:
                            self._loop_sounddevice(inp, block)
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
                    # Only retry when the device rejected the requested rate
                    # (common with odd USB microphones); missing devices are
                    # not improved by trying 44.1 kHz.
                    if rate > SAMPLE_RATE and _looks_like_rate_error(exc):
                        continue
                    raise
            if last_error:
                raise last_error
        except Exception as exc:
            self.error = str(exc)
            self._log("[capture] 采集失败: %s" % exc)
        finally:
            with self._lock:
                self.running = False

    def _loop_soundcard(self, pair: _SoundcardPair, block: int):
        self._log("[capture] 开始采集：麦克风=%s 回放=%s 采样率=%s" % (
            self.devices.mic_name, self.devices.loopback_name or "无(仅麦克风)",
            pair.rate))
        while not self._stop.is_set():
            mic, ref = pair.read(block)
            self._emit(mic, ref)

    def _loop_sounddevice(self, inp: _SounddeviceInput, block: int):
        self._log("[capture] 开始采集（开发回退）：麦克风=%s 采样率=%s" % (
            self.devices.mic_name, self.config.capture_rate))
        while not self._stop.is_set():
            self._emit(inp.read(block), None)

    def _emit(self, mic: np.ndarray, ref: Optional[np.ndarray]):
        frames = self.pipeline.feed(mic, ref)
        for pcm in frames:
            if self.ws:
                self.ws.send(pcm)
            self.frames_emitted += 1

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._thread = None
        if self.ws:
            self.ws.stop()
            self.ws = None
        self.running = False

    def snapshot(self) -> dict:
        pipe = self.pipeline.status if self.pipeline else PipelineStatus()
        ws = self.ws
        devices = self.devices
        return {
            "running": bool(self.running and self._thread and self._thread.is_alive()),
            "error": self.error,
            "waiting": self.waiting_reason,
            "frames": self.frames_emitted,
            "sent_frames": ws.sent_frames if ws else 0,
            "connected": bool(ws.connected) if ws else False,
            "reconnects": ws.reconnects if ws else 0,
            "connections": ws.connections if ws else 0,
            "ws_error": ws.last_error if ws else None,
            "url": ws.url if ws else build_ws_url(self.config.server),
            "backend": devices.backend if devices else None,
            "mic_name": devices.mic_name if devices else None,
            "loopback_name": devices.loopback_name if devices else None,
            "device_note": devices.note if devices else None,
            "aec": bool(pipe.aec_enabled),
            "vad_gate": bool(pipe.vad_gate),
            "input_rms": pipe.input_rms,
            "output_rms": pipe.output_rms,
            "vad_speech": pipe.vad_speech,
            "vad_db": pipe.vad_db,
            "zcr": pipe.zcr,
            "erle_db": pipe.erle_db,
            "delay_ms": pipe.delay_ms,
            "double_talk": pipe.double_talk,
            "double_talk_frames": pipe.double_talk_frames,
            "pipeline_frames": pipe.frames,
            "started_at": self.started_at,
        }

    def status_line(self) -> str:
        s = self.snapshot()
        state = "connected" if s["connected"] else (
            "reconnecting" if s["reconnects"] else "connecting")
        return (
            "[capture] state=%s frames=%d sent=%d rms=%.1fdB vad=%s erle=%.1fdB "
            "delay=%.0fms reconnects=%d%s"
            % (state, s["frames"], s["sent_frames"],
               20 * math.log10(max(s["output_rms"], 1e-9)),
               "on" if s["vad_speech"] else "off", s["erle_db"],
               s["delay_ms"], s["reconnects"],
               (" error=" + (s["error"] or s["ws_error"]))
               if (s["error"] or s["ws_error"]) else ""
            ))


class _RateRejected(Exception):
    pass


def _looks_like_rate_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(token in text for token in (
        "samplerate", "sample rate", "sampling rate", "invalid rate",
        "waveformat", "format", "0x80070057",
    ))


# ──────────────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────────────
def _default_config() -> CaptureConfig:
    def _int(name, default):
        try:
            return int(_env(name, default))
        except (TypeError, ValueError):
            return default

    def _float(name, default):
        try:
            return float(_env(name, default))
        except (TypeError, ValueError):
            return default

    return CaptureConfig(
        server=_env("server", DEFAULT_SERVER) or DEFAULT_SERVER,
        mic=_env("mic"),
        loopback=_env("loopback"),
        capture_rate=_int("capture_rate", 48000),
        aec=_env_bool("aec", True),
        no_mic=_env_bool("no_mic", False),
        vad_threshold_db=_float("vad_threshold_db", -35.0),
        vad_zcr_max=_float("vad_zcr_max", 0.45),
        vad_gate=_env_bool("vad_gate", False),
        insecure=_env_bool("insecure", False),
        ca_file=_env("ca_file"),
        block_ms=_int("block_ms", 20),
    )


def build_arg_parser() -> argparse.ArgumentParser:
    defaults = _default_config()
    parser = argparse.ArgumentParser(
        description="鲲语外挂音频采集器：麦克风 + 系统回放，AEC/VAD 后送 16k PCM",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--server", default=defaults.server,
                        help="服务地址，如 https://127.0.0.1:8010 或 wss://host:8010")
    parser.add_argument("--mic", default=defaults.mic,
                        help="麦克风名称/id 片段；默认使用系统默认麦克风")
    parser.add_argument("--loopback", default=defaults.loopback,
                        help="扬声器 loopback 名称/id 片段；默认默认扬声器")
    parser.add_argument("--capture-rate", type=int, default=defaults.capture_rate,
                        help="采集采样率（会重采样到 16k）")
    parser.add_argument("--no-aec", action="store_true",
                        help="关闭回声消除，只采集麦克风")
    parser.add_argument("--no-mic", action="store_true", default=defaults.no_mic,
                        help="不使用麦克风，仅采集系统回放（适合没有麦克风的演示机）")
    parser.add_argument("--vad-threshold-db", type=float,
                        default=defaults.vad_threshold_db,
                        help="VAD 能量阈值（dBFS）")
    parser.add_argument("--vad-zcr-max", type=float,
                        default=defaults.vad_zcr_max,
                        help="VAD 过零率上限（越高越宽松）")
    parser.add_argument("--vad-gate", action="store_true",
                        help="VAD 未检出语音时送静音（默认送原始 AEC 输出）")
    parser.add_argument("--insecure", "--tls-insecure", dest="insecure",
                        action="store_true", default=defaults.insecure,
                        help="容忍自签名证书（仅演示/内网）")
    parser.add_argument("--ca-file", default=defaults.ca_file,
                        help="自定义 CA 证书路径")
    parser.add_argument("--filter-ms", type=float, default=64.0,
                        help="NLMS 自适应滤波器长度（毫秒）")
    parser.add_argument("--mu", type=float, default=0.5,
                        help="NLMS 步长 0..1")
    parser.add_argument("--block-ms", type=int, default=defaults.block_ms,
                        help="设备读取块大小（毫秒）")
    parser.add_argument("--status-interval", type=float, default=1.0,
                        help="状态行输出间隔（秒）")
    parser.add_argument("--backoff-base", type=float, default=1.0,
                        help="断线重连初始退避（秒）")
    parser.add_argument("--backoff-max", type=float, default=30.0,
                        help="断线重连最大退避（秒）")
    parser.add_argument("--list-devices", action="store_true",
                        help="列出音频设备后退出（JSON）")
    parser.add_argument("--no-ui", action="store_true",
                        help="不打开 tkinter 界面，使用命令行状态行")
    parser.add_argument("--autostart", action="store_true",
                        help="窗口打开后自动开始采集（会议未开始时等待并自动重连）")
    parser.add_argument("--log-level", default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    return parser


def config_from_args(args) -> CaptureConfig:
    env = _default_config()
    return replace(
        env,
        server=args.server,
        mic=args.mic,
        loopback=args.loopback,
        capture_rate=args.capture_rate,
        frame_ms=FRAME_MS,
        block_ms=args.block_ms,
        aec=bool(env.aec and not args.no_aec),
        no_mic=bool(env.no_mic or args.no_mic),
        vad_threshold_db=args.vad_threshold_db,
        vad_zcr_max=args.vad_zcr_max,
        vad_gate=bool(env.vad_gate or args.vad_gate),
        filter_ms=args.filter_ms,
        mu=args.mu,
        insecure=bool(env.insecure or args.insecure),
        ca_file=args.ca_file,
        status_interval=max(0.2, args.status_interval),
        backoff_base=max(0.05, args.backoff_base),
        backoff_max=max(0.05, args.backoff_max),
        no_ui=args.no_ui,
        autostart=bool(args.autostart),
    )


def run_cli(config: CaptureConfig) -> int:
    worker = CaptureWorker(config)
    try:
        worker.start()
    except Exception as exc:
        print("[capture] 启动失败: %s" % exc, file=sys.stderr, flush=True)
        return 2
    print("[capture] 服务地址: %s" % worker.snapshot()["url"], flush=True)
    print("[capture] AEC=%s VAD阈值=%.1fdB 帧长=%dms" % (
        "on" if config.aec else "off", config.vad_threshold_db, config.frame_ms),
        flush=True)
    try:
        while worker.running:
            time.sleep(config.status_interval)
            print(worker.status_line(), flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        worker.stop()
    if worker.error:
        print("[capture] 结束: %s" % worker.error, file=sys.stderr, flush=True)
        return 2
    return 0


def run_ui(config: CaptureConfig) -> int:
    try:
        import tkinter as tk
        from tkinter import ttk
    except Exception as exc:
        print("[capture] 无法加载 tkinter（%s），自动切换到命令行模式；也可直接使用 --no-ui。" % exc,
              file=sys.stderr, flush=True)
        return run_cli(config)
    try:
        ui = CaptureAppUI(tk, ttk, config)
        ui.run()
        return 0
    except Exception as exc:
        # Windows 上常见的是 Tcl/Tk 初始化失败（init.tcl 找不到），tkinter 能 import 但 Tk() 失败。
        print("[capture] 图形界面启动失败（%s），自动切换到命令行模式；也可直接使用 --no-ui。" % exc,
              file=sys.stderr, flush=True)
        return run_cli(config)


class CaptureAppUI:
    """Minimal tkinter control panel (stdlib only).

    It exposes device selection, AEC, VAD threshold, server address,
    start/stop, a level meter and the connection status.  It never changes
    system audio settings or installs drivers.
    """

    def __init__(self, tk, ttk, config: CaptureConfig):
        self.tk = tk
        self.ttk = ttk
        self.config = config
        self.worker: Optional[CaptureWorker] = None
        self.inventory = list_devices()
        self._closing = False
        self.root = tk.Tk()
        self.root.title("鲲语外挂音频采集器")
        self.root.geometry("640x420")
        self.root.resizable(False, False)
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        if config.autostart:
            # 一键模式：窗口显示后自动开始采集；会议未开始时由 WS 层等待重连。
            self.root.after(600, self._autostart)

    def _autostart(self):
        if not self._closing and not (self.worker and self.worker.running):
            self._start()

    # -- widgets ----------------------------------------------------------
    def _build(self):
        tk, ttk = self.tk, self.ttk
        pad = {"padx": 10, "pady": 4}
        frame = ttk.Frame(self.root, padding=12)
        frame.grid(row=0, column=0, sticky="nsew")
        self.root.columnconfigure(0, weight=1)

        ttk.Label(frame, text="服务器地址（https:// 或 wss://）").grid(
            row=0, column=0, sticky="w", **pad)
        self.server_var = tk.StringVar(value=self.config.server)
        ttk.Entry(frame, textvariable=self.server_var, width=52).grid(
            row=0, column=1, columnspan=2, sticky="we", **pad)
        self.insecure_var = tk.BooleanVar(value=self.config.insecure)
        ttk.Checkbutton(frame, text="容忍自签名证书（仅内网/演示）",
                        variable=self.insecure_var).grid(
            row=1, column=1, sticky="w", **pad)

        ttk.Label(frame, text="麦克风").grid(row=2, column=0, sticky="w", **pad)
        mic_values = ["默认麦克风"] + [d.name for d in self.inventory.mics]
        self.mic_var = tk.StringVar(value="默认麦克风")
        ttk.Combobox(frame, textvariable=self.mic_var, values=mic_values,
                     width=42, state="readonly").grid(
            row=2, column=1, columnspan=2, sticky="we", **pad)

        ttk.Label(frame, text="系统回放（loopback）").grid(
            row=3, column=0, sticky="w", **pad)
        loop_values = ["默认扬声器（loopback）"]
        if self.inventory.loopbacks:
            loop_values += [d.name for d in self.inventory.loopbacks]
        else:
            loop_values.append("（当前平台无 WASAPI loopback）")
        self.loop_var = tk.StringVar(value=loop_values[0])
        ttk.Combobox(frame, textvariable=self.loop_var, values=loop_values,
                     width=42, state="readonly").grid(
            row=3, column=1, columnspan=2, sticky="we", **pad)

        self.aec_var = tk.BooleanVar(value=self.config.aec)
        ttk.Checkbutton(frame, text="启用 AEC 回声消除（参考=系统回放）",
                        variable=self.aec_var).grid(
            row=4, column=1, sticky="w", **pad)

        ttk.Label(frame, text="VAD 能量阈值 (dBFS)").grid(
            row=5, column=0, sticky="w", **pad)
        self.vad_var = tk.DoubleVar(value=self.config.vad_threshold_db)
        ttk.Scale(frame, from_=-60.0, to=-10.0, variable=self.vad_var,
                  orient="horizontal", length=300).grid(
            row=5, column=1, sticky="we", **pad)
        self.vad_label = ttk.Label(frame, text="%.0f" % self.config.vad_threshold_db)
        self.vad_label.grid(row=5, column=2, sticky="w", **pad)
        self.vad_var.trace_add("write", lambda *_: self.vad_label.configure(
            text="%.0f" % self.vad_var.get()))

        self.vad_gate_var = tk.BooleanVar(value=self.config.vad_gate)
        ttk.Checkbutton(frame, text="VAD 未检出语音时送静音（可选）",
                        variable=self.vad_gate_var).grid(
            row=6, column=1, sticky="w", **pad)

        buttons = ttk.Frame(frame)
        buttons.grid(row=7, column=0, columnspan=3, sticky="w", **pad)
        self.start_btn = ttk.Button(buttons, text="开始采集", command=self._start)
        self.start_btn.grid(row=0, column=0, padx=(0, 8))
        self.stop_btn = ttk.Button(buttons, text="停止", command=self._stop,
                                   state="disabled")
        self.stop_btn.grid(row=0, column=1)

        self.meter = tk.Canvas(frame, width=420, height=18, bg="#1b1b1b",
                               highlightthickness=0)
        self.meter.grid(row=8, column=1, columnspan=2, sticky="w", **pad)
        self.meter_bar = self.meter.create_rectangle(0, 0, 0, 18, fill="#37b26c")

        self.status_var = tk.StringVar(value="未开始")
        self.status_label = ttk.Label(frame, textvariable=self.status_var)
        self.status_label.grid(row=9, column=0, columnspan=3, sticky="w", **pad)
        self.device_var = tk.StringVar(value=self.inventory.error or "设备就绪")
        ttk.Label(frame, textvariable=self.device_var, foreground="#666").grid(
            row=10, column=0, columnspan=3, sticky="w", **pad)
        for col in (1, 2):
            frame.columnconfigure(col, weight=1)

    # -- lifecycle --------------------------------------------------------
    def _start(self):
        if self.worker and self.worker.running:
            return
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.status_var.set("正在打开设备…")
        cfg = replace(
            self.config,
            server=self.server_var.get().strip() or DEFAULT_SERVER,
            insecure=bool(self.insecure_var.get()),
            mic=None if self.mic_var.get() == "默认麦克风" else self.mic_var.get(),
            loopback=None if self.loop_var.get() in
            ("默认扬声器（loopback）", "（当前平台无 WASAPI loopback）")
            else self.loop_var.get(),
            aec=bool(self.aec_var.get()),
            vad_threshold_db=float(self.vad_var.get()),
            vad_gate=bool(self.vad_gate_var.get()),
        )
        self.worker = CaptureWorker(cfg, log=lambda m: self.status_var.set(m))

        def boot():
            try:
                self.worker.start()
            except Exception as exc:
                self.status_var.set("启动失败：%s" % exc)
                self.start_btn.configure(state="normal")
                self.stop_btn.configure(state="disabled")
        threading.Thread(target=boot, daemon=True).start()
        self.root.after(200, self._poll)

    def _stop(self):
        self.stop_btn.configure(state="disabled")
        self.status_var.set("正在停止…")

        def shutdown():
            if self.worker:
                self.worker.stop()
            self.status_var.set("已停止")
            self.start_btn.configure(state="normal")
        threading.Thread(target=shutdown, daemon=True).start()
        self.root.after(500, self._enable_start)

    def _enable_start(self):
        if not self._closing:
            self.start_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")

    def _poll(self):
        if self._closing:
            return
        worker = self.worker
        if worker:
            snap = worker.snapshot()
            if snap["error"]:
                self.status_var.set("采集失败：%s" % snap["error"])
            elif snap["running"] and snap.get("waiting") and not snap["connected"]:
                # 会议未开始/模式不符：不停止，会议一开始会自动接上。
                self.status_var.set("等待会议开始（自动连接）… %s" % snap["waiting"])
            elif snap["running"]:
                state = "已连接" if snap["connected"] else (
                    "重连中（%d 次）" % snap["reconnects"] if snap["reconnects"]
                    else "连接中")
                self.status_var.set(
                    "服务：%s · %s · 已送 %d 帧 · %s · ERLE %.1fdB · 延迟 %.0fms"
                    % (snap["url"], state, snap["sent_frames"],
                       "检测到语音" if snap["vad_speech"] else "静音",
                       snap["erle_db"], snap["delay_ms"]))
                level = min(1.0, max(0.0, (20 * math.log10(
                    max(snap["output_rms"], 1e-9)) + 60.0) / 60.0))
                self.meter.coords(self.meter_bar, 0, 0,
                                  int(420 * level), 18)
            elif self.worker and not worker.running and self.stop_btn["state"] == "normal":
                self.status_var.set("采集已停止")
                self.start_btn.configure(state="normal")
                self.stop_btn.configure(state="disabled")
            if snap["device_note"]:
                self.device_var.set(snap["device_note"])
        self.root.after(300, self._poll)

    def _on_close(self):
        self._closing = True
        try:
            if self.worker:
                self.worker.stop()
        finally:
            self.root.destroy()

    def run(self):
        self.root.mainloop()


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.list_devices:
        inv = list_devices()
        payload = {
            "backend": inv.backend,
            "loopback_supported": inv.loopback_supported,
            "error": inv.error,
            "mics": [d.__dict__ for d in inv.mics],
            "loopbacks": [d.__dict__ for d in inv.loopbacks],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    config = config_from_args(args)
    if config.no_ui:
        return run_cli(config)
    return run_ui(config)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
