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
        self.primary = None
        self.secondary = None
        self.tertiary = None
        self.active = None
        self.backend = None
        self.error = None
        self.last_primary_error = None
        self._switching = False
        self._primary_failures = 0
        self._closed = False
        self._callback_lock = threading.RLock()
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
        self._state_listener = None
        self._probe = RecoveryProbe(
            "150-sensevoice", self._recover_chain, self._recover_seconds,
            continue_if=self._should_continue_probe,
        )

    def _close_backend(self, backend):
        if backend is None:
            return
        try:
            backend.close()
        except Exception:
            pass

    def set_state_listener(self, listener):
        """Register ``listener(connected, backend, error)`` for state changes."""
        with self._lock:
            self._state_listener = listener

    def _emit_state(self, force=False):
        with self._lock:
            if self._closed and not force:
                return
            listener = self._state_listener
            connected = bool(self.active and self.active.connected)
            backend = getattr(self.active, "backend", None) or self.backend
            error = self.error
        if listener is None:
            return
        try:
            listener(connected, backend, error)
        except Exception:
            logger.debug("[ASR] failover state listener failed", exc_info=True)

    def _should_continue_probe(self) -> bool:
        with self._lock:
            if self._closed:
                return False
            return self.active is not self.primary

    @property
    def connected(self):
        return bool(self.active and self.active.connected)

    def _new_primary(self):
        factory = self._primary_factory or KuntaiASR
        source = {}
        backend = factory(
            on_final=lambda text: self._primary_final(
                text, source=source.get("backend")),
            on_delta=lambda text: self._primary_delta(
                text, source=source.get("backend")),
            on_error=lambda message: self._primary_error(
                message, source=source.get("backend")),
        )
        source["backend"] = backend
        return backend

    def _new_secondary(self):
        factory = self._secondary_factory or RealtimeASR
        source = {}
        backend = factory(
            on_final=lambda text: self._secondary_final(
                text, source=source.get("backend")),
            on_delta=lambda text: self._secondary_delta(
                text, source=source.get("backend")),
            on_error=lambda message: self._secondary_error(
                message, source=source.get("backend")),
        )
        source["backend"] = backend
        return backend

    def _new_tertiary(self):
        factory = self._tertiary_factory or LocalASR
        source = {}
        backend = factory(
            on_final=lambda text: self._tertiary_final(
                text, source=source.get("backend")),
            on_delta=lambda text: self._tertiary_delta(
                text, source=source.get("backend")),
            on_error=lambda message: self._tertiary_error(
                message, source=source.get("backend")),
        )
        source["backend"] = backend
        return backend

    def _forward_final(self, text, expected, source, fix_name):
        with self._callback_lock:
            with self._lock:
                if self._closed:
                    return False
                if source is not None and source is not expected:
                    return False
                if expected is None or self.active is not expected:
                    return False
            out = _fix_name(text) if fix_name else text
            if self.on_final:
                self.on_final(out)
            return True

    def _forward_delta(self, text, expected, source):
        with self._callback_lock:
            with self._lock:
                if self._closed:
                    return False
                if source is not None and source is not expected:
                    return False
                if expected is None or self.active is not expected:
                    return False
            if self.on_delta:
                self.on_delta(text)
            return True

    def _primary_final(self, text, source=None):
        # 有一次成功转写就清零：只有连续失败才判定 150 真的挂了。
        with self._callback_lock:
            with self._lock:
                if self._closed:
                    return False
                primary = self.primary
                if primary is None or (source is not None and source is not primary):
                    return False
                if self.active is not primary:
                    return False
                self._primary_failures = 0
            if self.on_final:
                self.on_final(text)
            return True

    def _primary_delta(self, text, source=None):
        return self._forward_delta(text, self.primary, source)

    def start(self):
        with self._lock:
            if self._closed:
                return
        primary = self._new_primary()
        with self._lock:
            if self._closed:
                closed = True
            else:
                closed = False
                self.primary = primary
        if closed:
            self._close_backend(primary)
            return
        try:
            primary.start()
        except Exception as exc:
            if not getattr(primary, "error", None):
                try:
                    primary.error = str(exc)
                except Exception:
                    pass
            logger.warning("[ASR] 150 primary start failed: %s", exc)
        connected = bool(getattr(primary, "connected", False))
        with self._lock:
            if self._closed:
                closed = True
            else:
                closed = False
                if connected:
                    self.active = primary
                    self.backend = "kuntai"
                    self.error = None
        if closed:
            self._close_backend(primary)
            return
        if connected:
            logger.info("[ASR] primary 150 sensevoice connected")
            return
        self.last_primary_error = getattr(primary, "error", None) or "150 ASR unavailable"
        logger.warning("[ASR] 150 unavailable (%s); fallback to SenseTime", self.last_primary_error)
        # Release the failed backend before the recovery probe builds candidates.
        self._close_backend(primary)
        if self._closed:
            return
        self._start_secondary()

    def _start_secondary(self):
        with self._lock:
            if self._closed:
                return
        secondary = self._new_secondary()
        try:
            secondary.start()
        except Exception as exc:
            if not getattr(secondary, "error", None):
                try:
                    secondary.error = str(exc)
                except Exception:
                    pass
            logger.warning("[ASR] SenseTime start failed: %s", exc)
        connected = bool(getattr(secondary, "connected", False))
        with self._lock:
            closed = self._closed
            if not closed:
                self.secondary = secondary
                if connected:
                    self.active = secondary
                    self.backend = "sensetime"
                    self.error = None
        if closed:
            self._close_backend(secondary)
            return
        if connected:
            logger.warning("[ASR] switched to SenseTime cloud ASR")
            self._start_probe()
            self._emit_state()
            return
        self.error = getattr(secondary, "error", None) or "SenseTime ASR unavailable"
        logger.warning("[ASR] SenseTime unavailable (%s); fallback to local funasr", self.error)
        self._close_backend(secondary)
        if self._closed:
            return
        self._emit_state()
        self._start_tertiary()

    def _start_tertiary(self):
        with self._lock:
            if self._closed:
                return
        tertiary = self._new_tertiary()
        try:
            tertiary.start()
        except Exception as exc:
            if not getattr(tertiary, "error", None):
                try:
                    tertiary.error = str(exc)
                except Exception:
                    pass
            logger.warning("[ASR] local funasr start failed: %s", exc)
        connected = bool(getattr(tertiary, "connected", False))
        with self._lock:
            closed = self._closed
            if not closed:
                self.tertiary = tertiary
                if connected:
                    self.active = tertiary
                    self.backend = "local"
                    self.error = None
                else:
                    self.active = None
                    self.backend = None
                    self.error = (getattr(tertiary, "error", None)
                                  or "local funasr ASR unavailable")
        if closed:
            self._close_backend(tertiary)
            return
        if connected:
            logger.warning("[ASR] switched to local funasr ASR")
            self._start_probe()
            self._emit_state()
            return
        logger.error("[ASR] all ASR backends failed: %s", self.error)
        self._start_probe()
        self._emit_state()
        self._notify_outer_error(self.error)

    def _primary_error(self, message, source=None):
        with self._lock:
            if self._closed or self._switching:
                return False
            primary = self.primary
            if primary is None or (source is not None and source is not primary):
                return False
            if self.active is not primary:
                return False
            self._primary_failures += 1
            if self._primary_failures < 2:
                # 单次超时/500 不整场降级；等下一句再试一次。
                logger.warning("[ASR] 150 request failed (%d/2), keep primary: %s",
                               self._primary_failures, message)
                return True
            self._switching = True
            self.last_primary_error = message
            self.active = None
            self.backend = None
            logger.warning("[ASR] 150 ASR failed: %s; switching to SenseTime", message)
        self._emit_state()
        try:
            self._close_backend(primary)
            if not self._closed:
                self._start_secondary()
        finally:
            with self._lock:
                self._switching = False
        return True

    def _secondary_final(self, text, source=None):
        return self._forward_final(text, self.secondary, source, True)

    def _tertiary_final(self, text, source=None):
        return self._forward_final(text, self.tertiary, source, True)

    def _secondary_delta(self, text, source=None):
        return self._forward_delta(text, self.secondary, source)

    def _tertiary_delta(self, text, source=None):
        return self._forward_delta(text, self.tertiary, source)

    def _secondary_error(self, message, source=None):
        with self._lock:
            if self._closed or self._switching:
                return False
            secondary = self.secondary
            if secondary is None or (source is not None and source is not secondary):
                return False
            if self.active is not secondary:
                return False
            self._switching = True
            self.active = None
            self.backend = None
            logger.warning("[ASR] SenseTime ASR failed: %s; switching to local funasr", message)
        self._emit_state()
        try:
            self._close_backend(secondary)
            if not self._closed:
                self._start_tertiary()
        finally:
            with self._lock:
                self._switching = False
        return True

    def _tertiary_error(self, message, source=None):
        with self._callback_lock:
            with self._lock:
                if self._closed:
                    return False
                tertiary = self.tertiary
                if tertiary is None or (source is not None and source is not tertiary):
                    return False
                if self.active is not tertiary:
                    return False
                self.error = message
            logger.warning("[ASR] local funasr ASR error: %s", message)
            if self.on_error:
                try:
                    self.on_error(message)
                except Exception:
                    pass
            return True

    def _notify_outer_error(self, message):
        with self._callback_lock:
            with self._lock:
                if self._closed:
                    return False
            if self.on_error:
                try:
                    self.on_error(message)
                except Exception:
                    pass
            return True

    def _start_probe(self):
        with self._lock:
            if self._closed:
                return
            self._probe.start()

    def _recover_primary(self) -> bool:
        """Probe the 150 service; swap back in only when it really connects."""
        with self._lock:
            if self._closed:
                return False
            if self.active is self.primary:
                return True
            if self._switching:
                return False
            self._switching = True
        recovered = False
        try:
            candidate = self._new_primary()
            try:
                candidate.start()
            except Exception as exc:
                if not getattr(candidate, "error", None):
                    try:
                        candidate.error = str(exc)
                    except Exception:
                        pass
                logger.info("[ASR] 150 recovery probe failed: %s", exc)
            if self._closed:
                self._close_backend(candidate)
                return False
            if not bool(getattr(candidate, "connected", False)):
                logger.info("[ASR] 150 recovery probe: still unavailable (%s)",
                            getattr(candidate, "error", None))
                self._close_backend(candidate)
                return False
            with self._lock:
                if self._closed:
                    closed = True
                    old = None
                    leftovers = ()
                else:
                    closed = False
                    old = self.active
                    leftovers = (self.secondary, self.tertiary)
                    self.primary = candidate
                    self.active = candidate
                    self.backend = "kuntai"
                    self.error = None
                    self._primary_failures = 0
            if closed:
                self._close_backend(candidate)
                return False
            recovered = True
            logger.warning("[ASR] 150 sensevoice recovered; switched back from %s",
                           getattr(old, "backend", None) or "degraded")
            to_close = []
            for backend in (old,) + tuple(leftovers):
                if (backend is not None and backend is not candidate
                        and all(backend is not b for b in to_close)):
                    to_close.append(backend)
            if not self._closed:
                for backend in to_close:
                    self._close_backend(backend)
            self._emit_state()
            return True
        finally:
            with self._lock:
                self._switching = False
            if not recovered:
                self._emit_state()

    def _recover_secondary(self) -> bool:
        """Retry the cloud backup when the whole chain has no active backend."""
        with self._lock:
            if self._closed:
                return False
            if self.active is self.secondary:
                return True
            if self.active is not None or self._switching:
                return False
            self._switching = True
        recovered = False
        try:
            candidate = self._new_secondary()
            try:
                candidate.start()
            except Exception as exc:
                if not getattr(candidate, "error", None):
                    try:
                        candidate.error = str(exc)
                    except Exception:
                        pass
                logger.info("[ASR] SenseTime recovery probe failed: %s", exc)
            if self._closed:
                self._close_backend(candidate)
                return False
            if not bool(getattr(candidate, "connected", False)):
                logger.info("[ASR] SenseTime recovery probe: still unavailable (%s)",
                            getattr(candidate, "error", None))
                self._close_backend(candidate)
                return False
            with self._lock:
                if self._closed:
                    closed = True
                    old = None
                else:
                    closed = False
                    old = self.active
                    self.secondary = candidate
                    self.active = candidate
                    self.backend = "sensetime"
                    self.error = None
            if closed:
                self._close_backend(candidate)
                return False
            recovered = True
            logger.warning("[ASR] SenseTime backup recovered; switched back from %s",
                           getattr(old, "backend", None) or "degraded")
            if old is not None and old is not candidate and not self._closed:
                self._close_backend(old)
            self._emit_state()
            return True
        finally:
            with self._lock:
                self._switching = False
            if not recovered:
                self._emit_state()

    def _recover_tertiary(self) -> bool:
        """Retry local funasr when the whole chain has no active backend."""
        with self._lock:
            if self._closed:
                return False
            if self.active is self.tertiary:
                return True
            if self.active is not None or self._switching:
                return False
            self._switching = True
        recovered = False
        try:
            candidate = self._new_tertiary()
            try:
                candidate.start()
            except Exception as exc:
                if not getattr(candidate, "error", None):
                    try:
                        candidate.error = str(exc)
                    except Exception:
                        pass
                logger.info("[ASR] local funasr recovery probe failed: %s", exc)
            if self._closed:
                self._close_backend(candidate)
                return False
            if not bool(getattr(candidate, "connected", False)):
                logger.info("[ASR] local funasr recovery probe: still unavailable (%s)",
                            getattr(candidate, "error", None))
                self._close_backend(candidate)
                return False
            with self._lock:
                if self._closed:
                    closed = True
                    old = None
                else:
                    closed = False
                    old = self.active
                    self.tertiary = candidate
                    self.active = candidate
                    self.backend = "local"
                    self.error = None
            if closed:
                self._close_backend(candidate)
                return False
            recovered = True
            logger.warning("[ASR] local funasr recovered; serving again")
            if old is not None and old is not candidate and not self._closed:
                self._close_backend(old)
            self._emit_state()
            return True
        finally:
            with self._lock:
                self._switching = False
            if not recovered:
                self._emit_state()

    def _recover_chain(self) -> bool:
        """Probe in preference order; recover a lower backup when all are down."""
        with self._lock:
            if self._closed:
                return False
            if self.active is self.primary:
                return True
            if self._switching:
                return False
        try:
            if self._recover_primary():
                return True
        except Exception:
            logger.debug("[ASR] primary recovery step failed", exc_info=True)
        with self._lock:
            if self._closed or self._switching or self.active is not None:
                return False
        try:
            if self._recover_secondary():
                return True
        except Exception:
            logger.debug("[ASR] secondary recovery step failed", exc_info=True)
        with self._lock:
            if self._closed or self._switching or self.active is not None:
                return False
        try:
            return self._recover_tertiary()
        except Exception:
            logger.debug("[ASR] tertiary recovery step failed", exc_info=True)
            return False

    def stop_recovery(self):
        """Called by the outer wrapper when a higher-priority backend recovered."""
        self._probe.stop()

    def send_pcm(self, pcm: bytes):
        with self._lock:
            active = None if self._closed else self.active
        if active is None or not bool(getattr(active, "connected", False)):
            self.dropped += 1
            return
        active.send_pcm(pcm)
        self.sent += 1

    def finish(self):
        with self._lock:
            active = None if self._closed else self.active
        if active is not None:
            active.finish()

    def close(self):
        with self._callback_lock:
            with self._lock:
                self._closed = True
                backends = (self.primary, self.secondary, self.tertiary, self.active)
                self.active = None
                self.backend = None
        self._probe.stop()
        seen = set()
        for backend in backends:
            if backend is not None and id(backend) not in seen:
                seen.add(id(backend))
                self._close_backend(backend)
        self._emit_state(force=True)
