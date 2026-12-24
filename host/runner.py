"""Meeting host runner: loopback/WAV -> realtime ASR -> host brain -> LiveTalking."""
import os
import threading
import time
from pathlib import Path

import numpy as np

from host.asr_errors import ASR_UNAVAILABLE_MESSAGE, ASRUnavailableError
from host.audio_capture import LoopbackCapture, MicrophoneCapture, WavFeeder, list_input_devices
from host.brain import MeetingHost, host_state_resume_enabled, local_post
from host.minutes.store import close_meeting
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

FAILED_START_REASON_MAX = 300


def reset_tts_status():
    """New meeting starts from a clean speech state; a prior failure is stale (#923)."""
    try:
        from tts.status import mark_ok
        mark_ok()
    except Exception:  # noqa: BLE001 - cleanup must never block a meeting start
        pass


def close_failed_start_minutes(brain, error, *, reason="start_failed"):
    """Close the meeting row that MinutesEngine registered before audio came up.

    The row is written as ``live`` during MeetingHost construction; a failed
    capture/start must not leave it "进行中" forever (#600). Returns the
    meeting_key that was closed, or None when no row was registered.
    """
    store = getattr(getattr(brain, "minutes_engine", None), "store", None)
    key = str(getattr(store, "meeting_key", "") or "")
    if not key:
        return None
    text = " ".join(str(error or "").split()) or error.__class__.__name__
    try:
        close_meeting(key, db_path=getattr(store, "db_path", None),
                      ended_reason=("%s: %s" % (reason, text))[:FAILED_START_REASON_MAX])
    except Exception as exc:  # noqa: BLE001 — closing the row must not hide the start error
        logger.warning("[HOST] close failed-start meeting row failed: %s", exc)
        return None
    logger.info("[HOST] failed start closed meeting row %s", key)
    return key


def latest_minutes_path():
    """最近一份纪要；服务重启后内存里的 brain 没了，页面仍能打开它。"""
    try:
        files = sorted(MINUTES_DIR.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
        return str(files[0]) if files else None
    except Exception:
        return None


def _asr_class():
    if ASR_BACKEND in ("qwen3", "qwen", "8001"):
        from host.hybrid_asr import HybridASR
        return HybridASR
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
        self.last_source_frames = 0
        self.started_at = None
        self.error = None
        # 最近一次开局 ASR 不可用时的用户可读原因；新的开局/停止会清空。
        self.asr_error = None
        self.tts_plugin = None
        # 停顿探针（语音打断）：默认 None；只有 BARGEIN_ENABLE=1 且 mode=mic
        # 才在 _start_input 里创建。关闭时这里只是一次属性赋值，不建线程、
        # 不 import bargein、不产生日志，_gated_frame 也走原来的置零路径。
        self.bargein = None
        # 台架/非 WebRTC 输出的播报能量注入：返回 (rms, monotonic_ts)。
        self._playback_provider = None
        self._lock = threading.Lock()

    def set_playback_provider(self, provider):
        """测试/替身输出注入“当前播报 RMS”；生产默认从 WebRTC 输出读取。"""
        self._playback_provider = provider

    def set_tts_plugin(self, name):
        """主 TTS 插件名（app.py 启动时写入），用于 /api/host/status 如实上报。"""
        self.tts_plugin = (name or "").strip().lower() or None

    def start(self, sessionid, agenda=None, mode="loopback", wav_path=None, device=None,
              meeting_id=None, *, new_only=False, capture="server", event=None,
              start_at=0):
        with self._lock:
            if mode not in (None, "loopback", "mic", "wav"):
                raise ValueError("mode must be loopback, mic or wav")
            if capture not in ("server", "browser", "app", "none", None):
                raise ValueError("capture must be server, browser, app or none")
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

            brain = MeetingHost(sessionid, agenda, meeting_id=meeting_id,
                                event=event, start_at=start_at)
            # WAV rehearsal is a brand-new run; it must never overwrite the
            # snapshot of the real meeting that happens to share meeting_id.
            if new_only:
                brain._state_snapshot_enabled = False
            self.brain = brain
            restored = False
            if not new_only and host_state_resume_enabled():
                try:
                    restored = brain.restore_from_snapshot()
                except Exception:
                    logger.exception("[HOST] state restore failed; starting a new meeting")
                    brain.release_speech_worker()
                    brain = MeetingHost(sessionid, agenda, meeting_id=meeting_id,
                                        event=event, start_at=start_at)
                    self.brain = brain
                    restored = False
            try:
                self._start_input(mode, wav_path, device, defer_wav=(mode == "wav"),
                                  capture=capture)
                if not restored:
                    reset_tts_status()
                    brain.start()
            except Exception as exc:
                # 收音没起来就不留一个空 brain，也不把这一场留在“进行中”（#600）。
                self._stop_input()
                close_failed_start_minutes(brain, exc)
                brain.release_speech_worker()
                self.brain = None
                raise
            if mode == "wav":
                # 试跑录音等开场白播完再喂：否则录音前几秒会被“主持人说话时静音”的门吞掉
                threading.Thread(target=self._start_wav_after_opening, args=(self.source, brain),
                                 name="wav-delay", daemon=True).start()
            self.started_at = (brain.started_at if restored and brain.started_at
                               else time.time())
            if restored:
                logger.info("[HOST] runner restored meeting_id=%s session=%s "
                            "transcript=%d", brain.meeting_id, sessionid,
                            len(brain.transcript))
            logger.info("[HOST] runner started mode=%s session=%s", mode, sessionid)
            return self.status()

    def prepare_playback(self, sessionid, agenda, meeting_id, event):
        """Prepare a new, silent-input host off-loop; never resume or publish it."""
        if not self._session_exists(sessionid):
            raise ValueError("programme session is unavailable")
        brain = MeetingHost(sessionid, agenda, meeting_id=meeting_id, event=event,
                            defer_registration=True)
        try:
            if not brain.minutes_engine:
                raise ValueError("structured minutes unavailable")
            brain.minutes_engine.store.ensure()
        except BaseException:
            brain.release_speech_worker()
            raise
        return brain

    def install_playback(self, brain, register, opening_guard):
        """Commit only while idle. No implicit rebind, fresh capture or takeover."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self._meeting_live() or self.source is not None or self.asr is not None:
                return False
            try:
                register()
            except BaseException:
                brain.release_speech_worker()
                raise
            self.capture, self.error = "none", None
            self.brain = brain
            self.started_at = time.time()
            try:
                self._start_input("loopback", capture="none")
                reset_tts_status()
                brain.start(opening_guard=opening_guard)
            except BaseException:
                # Disarm the new dispatch guard before any cleanup. Never call
                # brain.stop(): its usual closing speech would be a live action.
                self.brain, self.started_at = None, None
                self._stop_input()
                brain.release_speech_worker()
                raise
            return True
        finally:
            self._lock.release()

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
                self.error = getattr(exc, "detail", None) or str(exc)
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
        self.asr_error = None
        self.mode = mode
        if capture == "none":
            # 仅播放：不连 ASR、不打开任何音频设备；会议主持词照常走 TTS/数字人。
            from host.audio_capture import SilentSource
            self.asr = None
            self.bargein = None
            self.source = SilentSource()
            self.source.start()
            self.device = None
            logger.info("[HOST] playback-only input (no audio capture)")
            return
        asr_cls = _asr_class()
        self.asr = asr_cls(
            on_final=self.brain.on_final,
            on_delta=self.brain.on_delta,
            on_error=self._on_asr_error,
        )
        try:
            self.asr.start()
        except Exception as exc:
            detail = getattr(self.asr, "error", None) or str(exc) or "ASR start failed"
            self.error = detail
            self.asr_error = ASR_UNAVAILABLE_MESSAGE
            raise ASRUnavailableError(detail) from exc
        if not self.asr.connected:
            detail = self.asr.error or "realtime ASR not connected"
            self.error = detail
            self.asr_error = ASR_UNAVAILABLE_MESSAGE
            raise ASRUnavailableError(detail)

        asr, brain = self.asr, self.brain

        def on_frame(pcm):
            if self.asr is asr:
                self._gated_frame(pcm, input_state=(asr, brain, mode))

        if mode == "wav":
            if not os.path.isfile(wav_path):
                raise RuntimeError("录音文件不存在：%s" % wav_path)
            self.source = WavFeeder(wav_path, on_frame)
            self.wav_path = wav_path
        elif capture in ("browser", "app"):
            # 浏览器/外挂程序采集：页面或外挂程序经 /api/host/audio 推 PCM；
            # host 上没有音频设备也能跑，会话与健康检查语义完全一致。
            from host.audio_capture import ClientAudioSource
            self.source = ClientAudioSource(on_frame)
        elif mode == "mic":
            self.source = MicrophoneCapture(on_frame, device=device)
        else:
            self.source = LoopbackCapture(on_frame, device=device)
        if capture in ("browser", "app") and mode != "wav":
            # 浏览器/外挂采集不等“1 秒内有帧”：连接由页面/外挂程序建立，
            # WS 接入后 running 才为真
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
        self._setup_bargein(mode)

    # ── pause-probe barge-in ──────────────────────────────────
    @staticmethod
    def _bargein_switch_on():
        for name in ("BARGEIN_ENABLE", "BARGERIN_ENABLE"):
            value = (os.getenv(name) or "").strip().lower()
            if value in ("1", "true", "yes", "on"):
                return True
        return False

    def _avatar_output(self):
        """当前会议会话的输出对象（WebRTCOutput）；拿不到就 fail-safe。"""
        brain = self.brain
        if not brain:
            return None
        try:
            from server.session_manager import session_manager
            avatar = session_manager.get_session(brain.sessionid)
        except Exception:
            return None
        return getattr(avatar, "output", None) if avatar is not None else None

    def _playback_level(self):
        """当前播报 RMS：优先注入 provider，其次输出组件上报，再其次调试常量。"""
        provider = self._playback_provider
        if provider is not None:
            try:
                return provider()
            except Exception:
                return None
        fixed = (os.getenv("BARGEIN_PLAYBACK_RMS") or "").strip()
        if fixed:
            try:
                value = float(fixed)
                if value > 0:
                    return value, time.monotonic()
            except ValueError:
                pass
        output = self._avatar_output()
        level = getattr(output, "playback_level", None) if output is not None else None
        if not callable(level):
            return None
        try:
            return level()
        except Exception:
            return None

    def _duck_output(self, ms):
        output = self._avatar_output()
        duck = getattr(output, "duck", None) if output is not None else None
        if not callable(duck):
            return False
        try:
            return bool(duck(ms))
        except Exception:
            logger.exception("[BARGEIN] output duck failed:")
            return False

    def _setup_bargein(self, mode=None):
        self.bargein = None
        if (mode or self.mode) != "mic" or not self._bargein_switch_on():
            return
        try:
            from host.bargein import BargeInConfig, PauseProbe
            config = BargeInConfig.from_env()
            if not config.enabled or self.asr is None or self.brain is None:
                return
            brain = self.brain
            probe = PauseProbe(
                config=config,
                playback_level=self._playback_level,
                duck=self._duck_output,
                interrupt=lambda: self._schedule_bargein_interrupt(brain),
            )
            self.bargein = probe
            logger.info(
                "[BARGEIN] pause-probe armed trigger=%.0fms duck=%.0fms floor=%.3f",
                config.trigger_ms, config.duck_ms, config.voice_floor,
            )
        except Exception:
            self.bargein = None
            logger.exception("[BARGEIN] setup failed; stay on baseline gate")

    def _schedule_bargein_interrupt(self, brain):
        # brain.interrupt() 会发 HTTP；不能在采集线程里阻塞，否则麦克风帧积压。
        if brain is None:
            return
        threading.Thread(
            target=self._bargein_interrupt_worker, args=(brain,),
            name="host-bargein", daemon=True,
        ).start()

    @staticmethod
    def _bargein_interrupt_worker(brain):
        try:
            brain.interrupt()
            logger.info("[BARGEIN] brain.interrupt() sent")
        except Exception:
            logger.exception("[BARGEIN] interrupt failed; keep baseline gate")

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
        # 先摘掉探针，避免停止/重连过程中旧采集帧触发打断。
        self.bargein = None
        if self.source:
            try:
                self.source.stop()
            except Exception:
                pass
        if self.asr:
            connected = bool(getattr(self.asr, "connected", False))
            try:
                self.asr.finish()
                # 只有真正连上过才等 1s 收尾未完成转写；开局即失败不等，
                # 让 ASR 不可达的中文提示尽快返回（#934）。
                if connected:
                    time.sleep(1.0)
            except Exception:
                logger.exception("[HOST] ASR finish failed:")
            try:
                self.asr.close()
            except Exception:
                logger.exception("[HOST] ASR close failed:")
        self.last_source_frames = int(getattr(self.source, "frames", 0) or 0)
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
        self.asr_error = None
        logger.info("[HOST] runner stopped")
        return self.status()

    def feed_pcm(self, pcm: bytes, expected_source=None):
        """浏览器采集通路：页面 WebSocket 推来的 16k PCM16 帧。"""
        source = self.source
        if expected_source is not None and source is not expected_source:
            return False
        feed = getattr(source, "feed_pcm", None) if source is not None else None
        if feed is None:
            return False
        feed(pcm)
        return True

    def disconnect_pcm(self, source):
        """只断开与该 WebSocket 绑定的采集源，不能影响接管后的新源。"""
        if source is not None and self.source is source:
            disconnect = getattr(source, "disconnect", None)
            if disconnect is not None:
                disconnect()

    def _gated_frame(self, pcm, input_state=None):
        asr, brain, mode = input_state or (self.asr, self.brain, self.mode)
        if asr is None:
            return
        # 有声帧（含 WAV 试跑）就记一次活动，避免 VAD 迟迟不给 final 被当成冷场
        rms = 0.0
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
        # 停顿探针：只在开关打开时存在（默认 None，不 import、不建线程、不记日志）。
        # 它只读取麦克风 RMS 与输出侧播报 RMS，不改变送 ASR 的置零门控；
        # 只有确认是真打断后才由回调调 brain.interrupt()，让后续帧自然放行。
        probe = self.bargein
        if probe is not None and brain is not None:
            try:
                probe.observe(pcm, input_rms=rms,
                              speaking=bool(brain.is_speaking()), mode=mode)
            except Exception:
                self.bargein = None
                logger.exception("[BARGEIN] observe failed; disabled until input restart")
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
            r = local_post(
                "/is_speaking",
                {"sessionid": sessionid},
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
        if self.capture == "none":
            # 仅播放模式：没人收音，但主持人已经在播，不能显示成“未开始”。
            running = bool(host and host.state in LIVE_STATES)
        else:
            running = bool(asr and asr.connected and source_alive)
        # 静默失败显性化：新增字段，不动旧字段语义。
        # tts_error 来自 tts.status（omnitts/kuntai 与兜底链共写同一份），
        # 主链+兜底全失败或只吐静音才置位，任一后端非静音成功即清空。
        try:
            from tts.status import last_error as _tts_last_error
            tts_error = _tts_last_error()
        except Exception:
            tts_error = None
        # render_* 来自当前会话的 remote_m150 头像（audio-only 兜底标志/最近错误）。
        render_audio_only, render_error, fixed_cache = False, None, None
        try:
            from server.session_manager import session_manager
            avatar = session_manager.get_session(host.sessionid) if host else None
            snap = getattr(avatar, "render_status", None)
            if snap is not None:
                st = snap() or {}
                render_audio_only = bool(st.get("audio_only"))
                render_error = st.get("error")
                fixed_cache = st.get("fixed_cache")
        except Exception:
            pass
        return {
            "running": running,
            "mode": self.mode,
            "device": self.device,
            "capture": self.capture,
            "started_at": self.started_at,
            "sessionid": host.sessionid if host else None,
            "meeting_id": host.meeting_id if host else None,
            "asr_connected": bool(asr and asr.connected),
            "asr_backend": getattr(asr, "backend", None),
            # Candidate diagnostics: preferred vs actually-serving backend and
            # per-utterance Qwen->SenseVoice recovery counters.
            "asr_effective_backend": getattr(asr, "effective_backend", None)
            or getattr(asr, "backend", None),
            "asr_diagnostics": (
                asr.diagnostics()
                if asr is not None and callable(getattr(asr, "diagnostics", None))
                else None
            ),
            "tts_backend": tts_backend(),
            # 开局失败后 asr 已被清理，仍要把分类后的 ASR 故障留给页面/监控。
            "asr_error": self.asr_error or getattr(asr, "error", None),
            "wav_started_at": getattr(source, "started_at", None) if self.mode == "wav" else None,
            "source_frames": (getattr(source, "frames", 0) if source is not None
                               else self.last_source_frames),
            "source_rms": getattr(source, "last_rms", 0.0),
            "wav_completed": bool(getattr(source, "completed", False)),
            "source_error": getattr(source, "error", None),
            "error": self.error,
            "tts_error": tts_error,
            "tts_degraded": bool(tts_error),
            # 没有 brain 时不能把通用启动错误（如 ASR 不可达）冒名成「问答异常」。
            "llm_error": (brain or {}).get("error") if brain else None,
            "render_audio_only": render_audio_only,
            "render_error": render_error,
            # 固定话术缓存的音色覆盖情况（voice_missing=True 表示该音色没有
            # clip，固定行会实时合成、首声慢 1-3s）。
            "fixed_cache": fixed_cache,
            "last_minutes_path": latest_minutes_path(),
            "agenda_editable": bool(host and host.state in LIVE_STATES),
            "brain": brain,
        }


runner = HostRunner()


def devices():
    return list_input_devices()
