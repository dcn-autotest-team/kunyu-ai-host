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
        self._lock = threading.Lock()
        self._qwen_factory = qwen_factory
        self._failover_factory = failover_factory
        self._recover_seconds = (
            _env_float("HOST_ASR_RECOVER_SECONDS", 30.0)
            if recover_seconds is None else float(recover_seconds)
        )
        self._probe = RecoveryProbe("qwen3", self._recover_primary,
                                    self._recover_seconds)

    @property
    def connected(self):
        return bool(self.active and self.active.connected)

    @property
    def effective_backend(self):
        """Backend that is actually serving PCM now (fallback chain can move)."""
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
        return factory(
            on_final=self._primary_final,
            on_delta=self.on_delta,
            on_error=self._primary_error,
        )

    def _primary_final(self, text):
        # A SenseVoice-recovered final proves the worker is alive, not that
        # Qwen is healthy. Keep counting consecutive Qwen failures so the
        # existing two-error promotion still happens after local recovery.
        if not getattr(self.primary, "last_transcript_recovered", False):
            self._failures = 0
        if self.on_final:
            self.on_final(text)

    def _primary_error(self, message):
        with self._lock:
            if self._closed or self._switching or self.active is not self.primary:
                return
            self._failures += 1
            if self._failures < 2:
                logger.warning("[ASR] Qwen3 request failed (%d/2), keep primary: %s",
                               self._failures, message)
                return
            self._switching = True
            logger.warning("[ASR] Qwen3 ASR failed: %s; switching to failover chain", message)
            try:
                self.primary.close()
            except Exception:
                pass
        try:
            self._start_fallback()
        finally:
            with self._lock:
                self._switching = False

    def _fallback_final(self, text):
        # FailoverASR already applies _fix_name and its own chain callbacks.
        if self.on_final:
            self.on_final(text)

    def _fallback_error(self, message):
        self.error = message
        if self.on_error:
            try:
                self.on_error(message)
            except Exception:
                pass

    def _start_probe(self):
        if self._closed or self._probe.interval <= 0:
            return
        self._probe.start()
        # close() may have raced with start(): stop a probe that armed after
        # the close snapshot instead of leaving it alive.
        if self._closed:
            self._probe.stop()

    def _start_fallback(self):
        factory = self._failover_factory or FailoverASR
        fallback = factory(
            on_final=self._fallback_final,
            on_delta=self.on_delta,
            on_error=self._fallback_error,
        )
        fallback.start()
        connected = bool(fallback.connected)
        with self._lock:
            closed = self._closed
            if not closed:
                self.fallback = fallback
                if connected:
                    self.active = fallback
                    self.backend = fallback.backend or "kuntai"
                    self.error = None
                else:
                    self.active = None
                    self.backend = None
                    self.error = fallback.error or "all ASR backends failed"
        if closed:
            try:
                fallback.close()
            except Exception:
                pass
            return
        if connected:
            logger.warning("[ASR] Qwen3 unavailable; failover chain active (%s)", self.backend)
            self._start_probe()
            return
        logger.error("[ASR] Qwen3 and failover chain failed: %s", self.error)
        # The chain may still come up later (e.g. the cloud WS accepting again),
        # so keep probing even when nothing is serving PCM right now.
        self._start_probe()
        if self.on_error:
            try:
                self.on_error(self.error)
            except Exception:
                pass

    def _recover_primary(self) -> bool:
        """Try to bring Qwen3 back; swap it in only when it really connects."""
        with self._lock:
            if self._closed:
                return False
            if self._switching or self.active is self.primary:
                return True
            self._switching = True
        candidate = None
        try:
            candidate = self._new_primary()
            candidate.start()
            if not candidate.connected:
                logger.info("[ASR] Qwen3 recovery probe: still unavailable (%s)",
                            getattr(candidate, "error", None))
                try:
                    candidate.close()
                except Exception:
                    pass
                return False
            with self._lock:
                if self._closed:
                    closed = True
                    old = None
                else:
                    closed = False
                    old = self.active
                    self.primary = candidate
                    self.active = candidate
                    self.backend = "qwen3"
                    self.error = None
                    self._failures = 0
            if closed:
                try:
                    candidate.close()
                except Exception:
                    pass
                return False
            logger.warning("[ASR] Qwen3 recovered; switched back from %s",
                           getattr(old, "backend", None) or "fallback")
            stop_recovery = getattr(self.fallback, "stop_recovery", None)
            if callable(stop_recovery):
                try:
                    stop_recovery()
                except Exception:
                    logger.debug("[ASR] fallback probe stop failed", exc_info=True)
            if old is not None and old is not candidate:
                try:
                    old.close()
                except Exception:
                    pass
            return True
        finally:
            with self._lock:
                self._switching = False

    def start(self):
        self.primary = self._new_primary()
        self.primary.start()
        if self.primary.connected:
            self.active = self.primary
            self.backend = "qwen3"
            self.error = None
            logger.info("[ASR] Qwen3 primary connected (failover chain armed)")
            return
        self.error = self.primary.error or "Qwen3 ASR unavailable"
        logger.warning("[ASR] Qwen3 primary unavailable: %s", self.error)
        # A failed backend still owns sockets/threads; release it before the
        # recovery probe starts building new candidates.
        try:
            self.primary.close()
        except Exception:
            logger.debug("[ASR] closing failed Qwen3 primary failed", exc_info=True)
        self._start_fallback()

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
                try:
                    backend.close()
                except Exception:
                    pass
