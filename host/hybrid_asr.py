"""Qwen3-ASR primary with the existing Kuntai/SenseTime/local failover chain.

``HOST_ASR_BACKEND=qwen3`` used to select QwenASR directly, so an 8001 outage
left the meeting without ASR.  This wrapper keeps Qwen3's better CER while
starting the proven failover chain when Qwen3 is unreachable, and switching
after two consecutive runtime errors.

Recovery (2026-12-07): the downgrade used to be permanent — after two Qwen3
errors the meeting stayed on the fallback chain for the rest of the session
even when 8001 came back. A background probe now retries the preferred backend
every ``HOST_ASR_RECOVER_SECONDS`` (default 30 s) and swaps back on success.
Set that variable to 0 to restore the old one-way behavior.
"""
import os
import threading

from host.failover_asr import FailoverASR
from host.qwen_asr import QwenASR
from host.recovery_probe import RecoveryProbe
from utils.logger import logger


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


class HybridASR:
    def __init__(self, on_final, on_delta=None, on_error=None, *,
                 qwen_factory=None, failover_factory=None,
                 recover_seconds=None):
        self.on_final = on_final
        self.on_delta = on_delta
        self.on_error = on_error
        self.primary = None
        self.fallback = None
        self.active = None
        self.backend = None
        self.error = None
        self.sent = 0
        self.dropped = 0
        self._failures = 0
        self._switching = False
        self._closed = False
        # Serializes outer callbacks with close(): once close() returns no
        # late final/delta/error can reach the brain.
        self._callback_lock = threading.RLock()
        self._lock = threading.Lock()
        self._qwen_factory = qwen_factory
        self._failover_factory = failover_factory
        self._recover_seconds = (
            _env_float("HOST_ASR_RECOVER_SECONDS", 30.0)
            if recover_seconds is None else float(recover_seconds)
        )
        self._probe = RecoveryProbe("qwen3", self._recover_primary,
                                    self._recover_seconds)

    def _close_backend(self, backend):
        if backend is None:
            return
        try:
            backend.close()
        except Exception:
            pass

    @property
    def connected(self):
        active = None if self._closed else self.active
        if (not self._closed and (active is None or active is self.fallback)
                and self.fallback is not None):
            self._sync_fallback_state()
            active = self.active
        return bool(active and active.connected)

    @property
    def effective_backend(self):
        """Backend that is actually serving PCM now (fallback chain can move)."""
        active = None if self._closed else self.active
        if (not self._closed and active is None
                and self.fallback is not None):
            self._sync_fallback_state()
            active = self.active
        if active is self.fallback and self.fallback is not None:
            return getattr(self.fallback, "backend", None) or self.backend
        return getattr(active, "backend", None) or self.backend

    def diagnostics(self):
        primary = self.primary
        primary_diag = None
        if primary is not None and callable(getattr(primary, "diagnostics", None)):
            try:
                primary_diag = primary.diagnostics()
            except Exception:
                primary_diag = None
        return {
            "preferred_backend": self.backend,
            "effective_backend": self.effective_backend,
            "qwen_failures": self._failures,
            "primary": primary_diag,
            "fallback_backend": getattr(self.fallback, "backend", None),
            "recovery_probe": {
                "interval_s": self._probe.interval,
                "running": self._probe.running,
                "attempts": self._probe.attempts,
                "recoveries": self._probe.recoveries,
            },
        }

    def _new_primary(self):
        factory = self._qwen_factory or QwenASR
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

    def _primary_final(self, text, source=None):
        # A SenseVoice-recovered final proves the worker is alive, not that
        # Qwen is healthy. Keep counting consecutive Qwen failures so the
        # existing two-error promotion still happens after local recovery.
        with self._callback_lock:
            with self._lock:
                if self._closed:
                    return False
                primary = self.primary
                if primary is None or (source is not None and source is not primary):
                    return False
                if self.active is not primary:
                    return False
                if not getattr(primary, "last_transcript_recovered", False):
                    self._failures = 0
            if self.on_final:
                self.on_final(text)
            return True

    def _primary_delta(self, text, source=None):
        with self._callback_lock:
            with self._lock:
                if self._closed:
                    return False
                primary = self.primary
                if primary is None or (source is not None and source is not primary):
                    return False
                if self.active is not primary:
                    return False
            if self.on_delta:
                self.on_delta(text)
            return True

    def _primary_error(self, message, source=None):
        with self._lock:
            if self._closed or self._switching:
                return False
            primary = self.primary
            if primary is None or (source is not None and source is not primary):
                return False
            if self.active is not primary:
                return False
            self._failures += 1
            if self._failures < 2:
                logger.warning("[ASR] Qwen3 request failed (%d/2), keep primary: %s",
                               self._failures, message)
                return True
            self._switching = True
            self.active = None
            self.backend = None
            logger.warning("[ASR] Qwen3 ASR failed: %s; switching to failover chain", message)
        try:
            self._close_backend(primary)
            if not self._closed:
                self._start_fallback()
        finally:
            with self._lock:
                self._switching = False
            self._sync_fallback_state()
        return True

    def _fallback_final(self, text, source=None):
        with self._callback_lock:
            with self._lock:
                if self._closed:
                    return False
                fallback = self.fallback
                if fallback is None or (source is not None and source is not fallback):
                    return False
                if self.active is not fallback:
                    return False
            if self.on_final:
                self.on_final(text)
            return True

    def _fallback_delta(self, text, source=None):
        with self._callback_lock:
            with self._lock:
                if self._closed:
                    return False
                fallback = self.fallback
                if fallback is None or (source is not None and source is not fallback):
                    return False
                if self.active is not fallback:
                    return False
            if self.on_delta:
                self.on_delta(text)
            return True

    def _fallback_error(self, message, source=None):
        with self._callback_lock:
            with self._lock:
                if self._closed:
                    return False
                fallback = self.fallback
                if fallback is None or (source is not None and source is not fallback):
                    return False
                if self.active is not fallback:
                    return False
                self.error = message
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

    def _on_fallback_state(self, fallback, connected, backend=None, error=None):
        with self._lock:
            if self._closed:
                return False
            if self.fallback is not fallback:
                return False
            if self._switching:
                return False
            if self.active is self.primary:
                return False
            if connected:
                self.active = fallback
                self.backend = (backend or getattr(fallback, "backend", None)
                                or "kuntai")
                self.error = None
                return True
            if self.active is fallback or self.active is None:
                self.active = None
                self.backend = None
                self.error = (error or getattr(fallback, "error", None)
                              or "all ASR backends failed")
            return False

    def _sync_fallback_state(self):
        with self._lock:
            if self._closed or self._switching:
                return False
            fallback = self.fallback
            if fallback is None or self.active is self.primary:
                return False
            connected = bool(getattr(fallback, "connected", False))
            if connected:
                changed = self.active is not fallback
                if changed:
                    self.active = fallback
                    self.error = None
                self.backend = (getattr(fallback, "backend", None)
                                or self.backend or "kuntai")
                return changed
            if self.active is fallback:
                self.active = None
                self.backend = None
                self.error = (getattr(fallback, "error", None)
                              or "all ASR backends failed")
                return True
            if self.active is None:
                self.error = (getattr(fallback, "error", None)
                              or self.error)
            return False

    def _start_probe(self):
        with self._lock:
            if self._closed:
                return
            self._probe.start()

    def _start_fallback(self):
        with self._lock:
            if self._closed:
                return
        factory = self._failover_factory or FailoverASR
        source = {}
        fallback = factory(
            on_final=lambda text: self._fallback_final(
                text, source=source.get("backend")),
            on_delta=lambda text: self._fallback_delta(
                text, source=source.get("backend")),
            on_error=lambda message: self._fallback_error(
                message, source=source.get("backend")),
        )
        source["backend"] = fallback
        set_listener = getattr(fallback, "set_state_listener", None)
        if callable(set_listener):
            try:
                set_listener(
                    lambda connected, backend=None, error=None:
                    self._on_fallback_state(fallback, connected, backend, error)
                )
            except Exception:
                logger.debug("[ASR] fallback state listener registration failed",
                             exc_info=True)
        try:
            fallback.start()
        except Exception as exc:
            if not getattr(fallback, "error", None):
                try:
                    fallback.error = str(exc)
                except Exception:
                    pass
            logger.warning("[ASR] failover chain start failed: %s", exc)
        with self._lock:
            closed = self._closed
            connected = False
            backend_label = None
            if not closed:
                self.fallback = fallback
                connected = bool(getattr(fallback, "connected", False))
                if connected:
                    self.active = fallback
                    self.backend = getattr(fallback, "backend", None) or "kuntai"
                    backend_label = self.backend
                    self.error = None
                else:
                    self.active = None
                    self.backend = None
                    self.error = getattr(fallback, "error", None) or "all ASR backends failed"
        if closed:
            self._close_backend(fallback)
            return
        if not connected:
            # The inner chain may recover between start() and this snapshot.
            self._sync_fallback_state()
            with self._lock:
                connected = self.active is fallback
                backend_label = self.backend
        if connected:
            logger.warning("[ASR] Qwen3 unavailable; failover chain active (%s)",
                           backend_label)
            self._start_probe()
            return
        logger.error("[ASR] Qwen3 and failover chain failed: %s", self.error)
        # The chain may still come up later (e.g. the cloud WS accepting again),
        # so keep probing even when nothing is serving PCM right now.
        self._start_probe()
        self._notify_outer_error(self.error)

    def _recover_primary(self) -> bool:
        """Try to bring Qwen3 back; swap it in only when it really connects."""
        with self._lock:
            if self._closed:
                return False
            if self.active is self.primary:
                return True
            if self._switching:
                return False
            self._switching = True
        candidate = None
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
                logger.info("[ASR] Qwen3 recovery probe failed: %s", exc)
            if self._closed:
                self._close_backend(candidate)
                return False
            if not bool(getattr(candidate, "connected", False)):
                logger.info("[ASR] Qwen3 recovery probe: still unavailable (%s)",
                            getattr(candidate, "error", None))
                self._close_backend(candidate)
                return False
            with self._lock:
                if self._closed:
                    closed = True
                    old = None
                    fallback = None
                else:
                    closed = False
                    old = self.active
                    fallback = self.fallback
                    self.primary = candidate
                    self.active = candidate
                    self.backend = "qwen3"
                    self.error = None
                    self._failures = 0
                    self.fallback = None
            if closed:
                self._close_backend(candidate)
                return False
            recovered = True
            logger.warning("[ASR] Qwen3 recovered; switched back from %s",
                           getattr(old, "backend", None) or "fallback")
            if fallback is not None:
                stop_recovery = getattr(fallback, "stop_recovery", None)
                if callable(stop_recovery):
                    try:
                        stop_recovery()
                    except Exception:
                        logger.debug("[ASR] fallback probe stop failed", exc_info=True)
            to_close = []
            for backend in (old, fallback):
                if (backend is not None and backend is not candidate
                        and all(backend is not b for b in to_close)):
                    to_close.append(backend)
            # The swap detached these backends from ``self`` under the lock,
            # so this recovery owns their release even if close() ran after
            # the swap (it can only see the new primary now).
            for backend in to_close:
                self._close_backend(backend)
            return True
        finally:
            with self._lock:
                self._switching = False
            if not recovered:
                self._sync_fallback_state()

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
            logger.warning("[ASR] Qwen3 primary start failed: %s", exc)
        connected = bool(getattr(primary, "connected", False))
        with self._lock:
            if self._closed:
                closed = True
            else:
                closed = False
                if connected:
                    self.active = primary
                    self.backend = "qwen3"
                    self.error = None
                else:
                    self.error = getattr(primary, "error", None) or "Qwen3 ASR unavailable"
        if closed:
            self._close_backend(primary)
            return
        if connected:
            logger.info("[ASR] Qwen3 primary connected (failover chain armed)")
            return
        logger.warning("[ASR] Qwen3 primary unavailable: %s", self.error)
        # A failed backend still owns sockets/threads; release it before the
        # recovery probe starts building new candidates.
        self._close_backend(primary)
        if self._closed:
            return
        self._start_fallback()

    def send_pcm(self, pcm: bytes):
        self._sync_fallback_state()
        with self._lock:
            active = None if self._closed else self.active
        if active is None:
            self.dropped += 1
            return
        active.send_pcm(pcm)
        self.sent += 1

    def finish(self):
        self._sync_fallback_state()
        with self._lock:
            active = None if self._closed else self.active
        if active is not None:
            active.finish()

    def close(self):
        with self._callback_lock:
            with self._lock:
                self._closed = True
                backends = (self.primary, self.fallback, self.active)
                self.active = None
                self.backend = None
        self._probe.stop()
        seen = set()
        for backend in backends:
            if backend is not None and id(backend) not in seen:
                seen.add(id(backend))
                self._close_backend(backend)
