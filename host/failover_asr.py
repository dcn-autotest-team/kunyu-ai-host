"""ASR failover: 150 sensevoice -> SenseTime VAD -> local funasr.

The host runner uses this wrapper when ``HOST_ASR_BACKEND=kuntai``. A failed
primary health check or runtime error switches the same PCM stream down the
chain without restarting the host; the tertiary local funasr runs in the same
8010 process.

Recovery (2026-12-07): the chain only ever moved down. One blip on the 150 ASR
pinned the rest of the meeting to the cloud or to local funasr. A background
probe now retries the 150 service every ``HOST_ASR_RECOVER_SECONDS`` (default
30 s, 0 disables) and swaps it back in when it answers again.
"""
import os
import threading

from host.kuntai_asr import KuntaiASR, _fix_name
from host.local_asr import LocalASR
from host.recovery_probe import RecoveryProbe
from host.sensetime_asr import RealtimeASR
from utils.logger import logger


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


class FailoverASR:
    def __init__(self, on_final, on_delta=None, on_error=None, *,
                 primary_factory=None, secondary_factory=None,
                 tertiary_factory=None, recover_seconds=None):
        self.on_final = on_final
        self.on_delta = on_delta
        self.on_error = on_error
        self._secondary_final = (
            (lambda text: on_final(_fix_name(text))) if on_final else None
        )
        self.primary = None
        self.secondary = None
        self.tertiary = None
        self.active = None
        self.backend = None
        self.error = None
        self.last_primary_error = None
        self._switching = False
        self._primary_failures = 0
        self._lock = threading.Lock()
        self.sent = 0
        self.dropped = 0
        self._primary_factory = primary_factory
        self._secondary_factory = secondary_factory
        self._tertiary_factory = tertiary_factory
        self._recover_seconds = (
            _env_float("HOST_ASR_RECOVER_SECONDS", 30.0)
            if recover_seconds is None else float(recover_seconds)
        )
        self._probe = RecoveryProbe("150-sensevoice", self._recover_primary,
                                    self._recover_seconds)

    @property
    def connected(self):
        return bool(self.active and self.active.connected)

    def _new_primary(self):
        factory = self._primary_factory or KuntaiASR
        return factory(
            on_final=self._primary_final,
            on_delta=self.on_delta,
            on_error=self._primary_error,
        )

    def _primary_final(self, text):
        # 有一次成功转写就清零：只有连续失败才判定 150 真的挂了。
        self._primary_failures = 0
        if self.on_final:
            self.on_final(text)

    def start(self):
        self.primary = self._new_primary()
        self.primary.start()
        if self.primary.connected:
            self.active = self.primary
            self.backend = "kuntai"
            logger.info("[ASR] primary 150 sensevoice connected")
            return
        self.last_primary_error = self.primary.error or "150 ASR unavailable"
        logger.warning("[ASR] 150 unavailable (%s); fallback to SenseTime", self.last_primary_error)
        # Release the failed backend before the recovery probe builds candidates.
        try:
            self.primary.close()
        except Exception:
            logger.debug("[ASR] closing failed 150 backend failed", exc_info=True)
        self._start_secondary()

    def _start_secondary(self):
        factory = self._secondary_factory or RealtimeASR
        self.secondary = factory(
            on_final=self._secondary_final,
            on_delta=self.on_delta,
            on_error=self._secondary_error,
        )
        self.secondary.start()
        if self.secondary.connected:
            self.active = self.secondary
            self.backend = "sensetime"
            self.error = None
            logger.warning("[ASR] switched to SenseTime cloud ASR")
            self._probe.start()
            return
        self.error = self.secondary.error or "SenseTime ASR unavailable"
        logger.warning("[ASR] SenseTime unavailable (%s); fallback to local funasr", self.error)
        try:
            self.secondary.close()
        except Exception:
            logger.debug("[ASR] closing failed SenseTime backend failed", exc_info=True)
        self._start_tertiary()

    def _start_tertiary(self):
        factory = self._tertiary_factory or LocalASR
        self.tertiary = factory(
            on_final=self._secondary_final,
            on_delta=self.on_delta,
            on_error=self._tertiary_error,
        )
        self.tertiary.start()
        if self.tertiary.connected:
            self.active = self.tertiary
            self.backend = "local"
            self.error = None
            logger.warning("[ASR] switched to local funasr ASR")
            self._probe.start()
            return
        self.active = None
        self.backend = None
        self.error = self.tertiary.error or "local funasr ASR unavailable"
        logger.error("[ASR] all ASR backends failed: %s", self.error)
        self._probe.start()
        if self.on_error:
            try:
                self.on_error(self.error)
            except Exception:
                pass

    def _primary_error(self, message):
        with self._lock:
            if self._switching or self.active is not self.primary:
                return
            self._primary_failures += 1
            if self._primary_failures < 2:
                # 单次超时/500 不整场降级；等下一句再试一次。
                logger.warning("[ASR] 150 request failed (%d/2), keep primary: %s",
                               self._primary_failures, message)
                return
            self._switching = True
            self.last_primary_error = message
            logger.warning("[ASR] 150 ASR failed: %s; switching to SenseTime", message)
            try:
                self.primary.close()
            except Exception:
                pass
        try:
            self._start_secondary()
        finally:
            with self._lock:
                self._switching = False

    def _secondary_error(self, message):
        with self._lock:
            if self._switching or self.active is not self.secondary:
                return
            self._switching = True
            logger.warning("[ASR] SenseTime ASR failed: %s; switching to local funasr", message)
            try:
                self.secondary.close()
            except Exception:
                pass
        try:
            self._start_tertiary()
        finally:
            with self._lock:
                self._switching = False

    def _tertiary_error(self, message):
        self.error = message
        logger.warning("[ASR] local funasr ASR error: %s", message)
        if self.on_error:
            try:
                self.on_error(message)
            except Exception:
                pass

    def _recover_primary(self) -> bool:
        """Probe the 150 service; swap back in only when it really connects."""
        with self._lock:
            if self._switching or self.active is self.primary:
                return True
            self._switching = True
        try:
            candidate = self._new_primary()
            candidate.start()
            if not candidate.connected:
                logger.info("[ASR] 150 recovery probe: still unavailable (%s)",
                            getattr(candidate, "error", None))
                try:
                    candidate.close()
                except Exception:
                    pass
                return False
            old = self.active
            self.primary = candidate
            self.active = candidate
            self.backend = "kuntai"
            self.error = None
            self._primary_failures = 0
            logger.warning("[ASR] 150 sensevoice recovered; switched back from %s",
                           getattr(old, "backend", None) or "degraded")
            if old is not None and old is not candidate:
                try:
                    old.close()
                except Exception:
                    pass
            return True
        finally:
            with self._lock:
                self._switching = False

    def stop_recovery(self):
        """Called by the outer wrapper when a higher-priority backend recovered."""
        self._probe.stop()

    def send_pcm(self, pcm: bytes):
        active = self.active
        if active is None:
            self.dropped += 1
            return
        active.send_pcm(pcm)
        self.sent += 1

    def finish(self):
        active = self.active
        if active is not None:
            active.finish()

    def close(self):
        self._probe.stop()
        for backend in (self.primary, self.secondary, self.tertiary):
            if backend is not None:
                try:
                    backend.close()
                except Exception:
                    pass
        self.active = None
        self.backend = None
