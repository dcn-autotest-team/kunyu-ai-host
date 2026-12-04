"""Meeting host runner: loopback/WAV -> realtime ASR -> host brain -> LiveTalking."""
import os
import threading
import time
from pathlib import Path

import numpy as np
import requests

from host.audio_capture import LoopbackCapture, MicrophoneCapture, WavFeeder, list_input_devices
from host.brain import MeetingHost, SERVER
from host.sensetime_asr import RealtimeASR
from utils.logger import logger

# HOST_ASR_BACKEND=kuntai uses the 150 sensevoice service; sensetime keeps the
# original VAD WebSocket path as a fallback.
ASR_BACKEND = os.getenv("HOST_ASR_BACKEND", "kuntai").strip().lower()

# 会议仍在进行的状态：此时再次 start 只续跑，不重建 brain
LIVE_STATES = ("discussing", "closing")

MINUTES_DIR = Path(os.getenv("HOST_MINUTES_DIR", "meeting_host/minutes"))

# 与 note_audio_activity 使用同一 RMS 阈值；HOST_FLOOR_V2=1 时也用它判 voiced。
VOICE_RMS_THRESHOLD = 0.004


def latest_minutes_path():
    """最近一份纪要；服务重启后内存里的 brain 没了，页面仍能打开它。"""
    try:
        files = sorted(MINUTES_DIR.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
        return str(files[0]) if files else None
    except Exception:
        return None


def _asr_class():
    if ASR_BACKEND in ("kuntai", "150", "sherpa"):
        from host.failover_asr import FailoverASR
        return FailoverASR
    return RealtimeASR


class HostRunner:
    def __init__(self):
        self.brain = None
        self.asr = None
        self.source = None
        self.mode = None
        self.device = None
        self.capture = "server"
        self.wav_path = None
        self.started_at = None
        self.error = None
        self.tts_plugin = None
        self._lock = threading.Lock()

    def set_tts_plugin(self, name):
        """主 TTS 插件名（app.py 启动时写入），用于 /api/host/status 如实上报。"""
        self.tts_plugin = (name or "").strip().lower() or None

    def start(self, sessionid, agenda=None, mode="loopback", wav_path=None, device=None,
              meeting_id=None, *, new_only=False, capture="server"):
        with self._lock:
            if mode not in (None, "loopback", "mic", "wav"):
                raise ValueError("mode must be loopback, mic or wav")
            if capture not in ("server", "browser", None):
                raise ValueError("capture must be server or browser")
            capture = capture or "server"
            if self._meeting_live():
                if new_only:
                    raise ValueError("已有会议进行中，请先结束后再试跑")
                # 页面刷新/重连后再点“开始听会”：会议进行中只续跑（必要时重绑会话、
                # 恢复收音），不重建 brain，已收集的转写和议程原样保留
                return self._resume_internal(sessionid, mode, wav_path, device, capture)
            mode = mode or "loopback"
            self.capture = capture
            self._stop_internal()
            self.error = None
            if not isinstance(sessionid, str) or not sessionid.strip():
                raise ValueError("sessionid is required")
            if mode == "wav" and not wav_path:
                raise ValueError("wav_path is required for wav mode")
            if not self._session_exists(sessionid):
                raise ValueError("sessionid not found; connect the web page first")

            brain = MeetingHost(sessionid, agenda, meeting_id=meeting_id)
            self.brain = brain
            try:
                self._start_input(mode, wav_path, device, defer_wav=(mode == "wav"),
                                  capture=capture)
                brain.start()
            except Exception:
                # 收音没起来就不留一个空 brain，避免下次 start 把空会议写出纪要
                self._stop_input()
                brain.release_speech_worker()
                self.brain = None
                raise
            if mode == "wav":
                # 试跑录音等开场白播完再喂：否则录音前几秒会被“主持人说话时静音”的门吞掉
                threading.Thread(target=self._start_wav_after_opening, args=(self.source, brain),
                                 name="wav-delay", daemon=True).start()
            self.started_at = time.time()
            logger.info("[HOST] runner started mode=%s session=%s", mode, sessionid)
            return self.status()

    def rebind(self, sessionid):
        """把进行中的会议绑到页面新建立的 WebRTC 会话（刷新后可继续说话）。"""
        with self._lock:
            if not self._meeting_live():
                raise ValueError("meeting is not running")
            if not sessionid or not str(sessionid).strip():
                raise ValueError("sessionid is required")
            sessionid = str(sessionid).strip()
            if sessionid == self.brain.sessionid:
                return self.status()
            if not self._session_exists(sessionid):
                raise ValueError("sessionid not found")
            old = self.brain.sessionid
            self.brain.set_sessionid(sessionid)
            logger.info("[HOST] session rebound: %s -> %s", old, sessionid)
            return self.status()

    def stop(self):
        with self._lock:
            return self._stop_internal()

    # ── internal ──────────────────────────────────────────────
    def _meeting_live(self):
        return bool(self.brain and self.brain.state in LIVE_STATES)

    def _resume_internal(self, sessionid, mode, wav_path, device, capture="server"):
        self.error = None
        target_mode = mode or self.mode or "loopback"
        target_wav = wav_path or self.wav_path
        target_capture = capture or self.capture or "server"
        if target_mode == "wav" and not target_wav:
            raise ValueError("wav_path is required for wav mode")
        if sessionid:
            sessionid = str(sessionid).strip()
            if sessionid != self.brain.sessionid:
                if not self._session_exists(sessionid):
                    raise ValueError("sessionid not found; connect the web page first")
        target_device = None if device in ("", None) else str(device)
        input_ok = bool(
            self.asr and self.asr.connected and self.source
            and not getattr(self.source, "error", None)
            and not getattr(self.source, "completed", False)
        )
        if (not input_ok or target_mode != self.mode or target_device != self.device
                or target_capture != self.capture
                or (target_mode == "wav" and target_wav != self.wav_path)):
            self._stop_input()
            self.capture = target_capture
            try:
                self._start_input(target_mode, target_wav, device, capture=target_capture)
            except Exception as exc:
                self._stop_input()
                self.error = str(exc)
                raise
            logger.info("[HOST] runner input (re)started mode=%s device=%s capture=%s", target_mode, target_device, target_capture)
        if sessionid and sessionid != self.brain.sessionid:
            old = self.brain.sessionid
            self.brain.set_sessionid(sessionid)
            logger.info("[HOST] session rebound: %s -> %s", old, sessionid)
        return self.status()

    def _start_input(self, mode, wav_path=None, device=None, defer_wav=False, capture="server"):
        if not self.brain:
            raise RuntimeError("host brain is not running")
        self.mode = mode
        asr_cls = _asr_class()
        self.asr = asr_cls(
            on_final=self.brain.on_final,
            on_delta=self.brain.on_delta,
            on_error=self._on_asr_error,
        )
        self.asr.start()
        if not self.asr.connected:
            self.error = self.asr.error or "realtime ASR not connected"
            raise RuntimeError(self.error)

        asr, brain = self.asr, self.brain

        def on_frame(pcm):
            if self.asr is asr:
                self._gated_frame(pcm, input_state=(asr, brain, mode))

        if mode == "wav":
            if not os.path.isfile(wav_path):
                raise RuntimeError("录音文件不存在：%s" % wav_path)
            self.source = WavFeeder(wav_path, on_frame)
            self.wav_path = wav_path
        elif capture == "browser":
            # 浏览器采集：页面经 /api/host/audio 推 PCM；host 上没有音频设备也能跑
            from host.audio_capture import ClientAudioSource
            self.source = ClientAudioSource(on_frame)
        elif mode == "mic":
            self.source = MicrophoneCapture(on_frame, device=device)
        else:
            self.source = LoopbackCapture(on_frame, device=device)
        if capture == "browser" and mode != "wav":
            # 浏览器采集不等“1 秒内有帧”：连接由页面建立，WS 接入后 running 才为真
            self.source.start()
        elif not (mode == "wav" and defer_wav):
            self.source.start()
            # 设备解析失败已在 start() 里抛出；录音器打开失败会在采集线程里落到
            # source.error。等一小会儿把它当成启动失败，避免主持人开场后其实在空听。
            deadline = time.time() + 1.0
            while time.time() < deadline and not getattr(self.source, "error", None):
                if getattr(self.source, "frames", 0) > 0:
                    break
                time.sleep(0.05)
            if getattr(self.source, "error", None):
                raise RuntimeError(self.source.error)
            if getattr(self.source, "frames", 0) == 0:
                raise RuntimeError("音频输入未就绪：1 秒内没有采集到音频帧，请检查设备")
        if mode == "wav":
            threading.Thread(target=self._watch_wav, args=(self.source, self.asr), name="wav-watch", daemon=True).start()
        self.device = None if device in ("", None) else str(device)

    def _start_wav_after_opening(self, source, brain):
        """WAV 试跑：等主持人开场白播完再喂录音，避免前几秒被静音门吞掉。"""
        time.sleep(3.0)
        deadline = time.time() + 30
        while time.time() < deadline and source is self.source:
            speaking = bool(brain and brain.is_speaking())
            if not speaking:
                break
            time.sleep(0.2)
        with self._lock:
            if source is not self.source:
                return
            try:
                source.start()
                logger.info("[HOST] wav feed started after opening")
            except Exception as e:
                source.error = str(e)
                logger.exception("[HOST] wav feed failed:")

    def _stop_input(self):
        if self.source:
            try:
                self.source.stop()
            except Exception:
                pass
        if self.asr:
            try:
                self.asr.finish()
                time.sleep(1.0)
            except Exception:
                logger.exception("[HOST] ASR finish failed:")
            try:
                self.asr.close()
            except Exception:
                logger.exception("[HOST] ASR close failed:")
        self.source = None
        self.asr = None
        self.mode = None
        self.device = None

    def _stop_internal(self):
        self._stop_input()
        if self.brain:
            try:
                self.brain.stop()
            except Exception:
                logger.exception("[HOST] brain stop failed:")
        self.mode = None
        self.device = None
        self.started_at = None
        logger.info("[HOST] runner stopped")
        return self.status()

    def feed_pcm(self, pcm: bytes):
        """浏览器采集通路：页面 WebSocket 推来的 16k PCM16 帧。"""
        source = self.source
        feed = getattr(source, "feed_pcm", None) if source is not None else None
        if feed is None:
            return False
        feed(pcm)
        return True

    def _gated_frame(self, pcm, input_state=None):
        asr, brain, mode = input_state or (self.asr, self.brain, self.mode)
        if asr is None:
            return
        # 有声帧（含 WAV 试跑）就记一次活动，避免 VAD 迟迟不给 final 被当成冷场
        try:
            samples = np.frombuffer(pcm, dtype=np.int16)
            rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) / 32768.0
            voiced = rms > VOICE_RMS_THRESHOLD
            if brain:
                if voiced:
                    brain.note_audio_activity()
                # HOST_FLOOR_V2：真实 PCM 的 VAD 只喂话权状态机；ASR 门控保持原样，
                # 没有 AEC 不开真打断（PAUSED 也不放开静音）。
                if getattr(brain, "floor_v2", False) and getattr(brain, "floor", None):
                    brain.floor.on_voice_activity(voiced)
        except Exception:
            pass
        # WAV 试跑不含主持回声，不需要门控；关掉它才能验证“边说边被打断”。
        # While the host is speaking, feed silence to ASR so its own TTS is not
        # transcribed back into the brain (no AEC available on this machine).
        if mode != "wav" and brain and brain.is_speaking():
            pcm = bytes(len(pcm))
        asr.send_pcm(pcm)

    def _watch_wav(self, source, asr):
        while source is self.source and not source.completed:
            if getattr(source, "error", None):
                break
            time.sleep(0.5)
        if source is self.source:
            time.sleep(2.0)
            if asr is self.asr:
                try:
                    asr.finish()
                except Exception:
                    pass

    def _session_exists(self, sessionid):
        try:
            r = requests.post(
                SERVER + "/is_speaking",
                json={"sessionid": sessionid},
                timeout=5,
            )
            data = r.json()
            return r.status_code == 200 and data.get("code") == 0
        except Exception:
            return False

    def _on_asr_error(self, message):
        self.error = message

    def status(self):
        host, asr, source = self.brain, self.asr, self.source
        brain = host.status() if host else None
        if self.tts_plugin and self.tts_plugin != "kuntai":
            tts_backend = lambda: self.tts_plugin
        else:
            try:
                from tts.kuntai import current_backend as tts_backend
            except Exception:
                tts_backend = lambda: None
        # running 表示“ASR 在听且收音还活着”；收音线程死了要显示听会中断，
        # 不能因为 ASR 连接还在就假装正在听会。浏览器采集还要求 WS 已接入。
        source_alive = bool(source and not getattr(source, "error", None)
                            and not getattr(source, "completed", False))
        if getattr(source, "requires_connection", False):
            source_alive = source_alive and bool(getattr(source, "connected", False))
        return {
            "running": bool(asr and asr.connected and source_alive),
            "mode": self.mode,
            "device": self.device,
            "capture": self.capture,
            "started_at": self.started_at,
            "sessionid": host.sessionid if host else None,
            "meeting_id": host.meeting_id if host else None,
            "asr_connected": bool(asr and asr.connected),
            "asr_backend": getattr(asr, "backend", None),
            "tts_backend": tts_backend(),
            "asr_error": getattr(asr, "error", None),
            "wav_started_at": getattr(source, "started_at", None) if self.mode == "wav" else None,
            "source_frames": getattr(source, "frames", 0),
            "source_rms": getattr(source, "last_rms", 0.0),
            "wav_completed": bool(getattr(source, "completed", False)),
            "source_error": getattr(source, "error", None),
            "error": self.error,
            "last_minutes_path": latest_minutes_path(),
            "agenda_editable": bool(host and host.state in LIVE_STATES),
            "brain": brain,
        }


runner = HostRunner()


def devices():
    return list_input_devices()
