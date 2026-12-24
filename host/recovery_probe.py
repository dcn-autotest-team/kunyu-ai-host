"""Periodic recovery probe for one-way ASR downgrades.

The ASR wrappers in this package downgrade when a backend fails twice, but the
downgrade used to be permanent: one network blip pinned the rest of the meeting
to a cloud backend or to local funasr. This helper owns the missing half — a
daemon thread that retries the *preferred* backend on an interval and reports
success so the caller can swap back.

Design notes
------------
* ``probe_once()`` is synchronous and side-effect free apart from the callback,
  so the recovery logic is unit-testable without sleeping.
* The thread never raises into the caller: a failing probe is logged and the
  next tick simply tries again.
* ``interval <= 0`` disables probing entirely (one-way downgrade, old
  behavior) so a deployment can opt out with one env var.
* Every ``start()`` owns a fresh generation and stop event.  A stopped or
  replaced generation can never be revived by a later ``start()``/``stop()``
  pair, at most one physical attempt is ever in flight, and a late result from
  an old generation is discarded instead of being counted as a recovery.
"""
from __future__ import annotations

import threading
from typing import Callable

from utils.logger import logger


class RecoveryProbe:
    def __init__(self, name: str, attempt: Callable[[], bool], interval: float,
                 logger_=logger, *, continue_if: Callable[[], bool] | None = None):
        self.name = name
        self._attempt = attempt
        self.interval = max(0.0, float(interval))
        self._log = logger_
        self._continue_if = continue_if
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.RLock()
        # Serializes physical attempts across generations.  A slow attempt
        # from a stopped generation must finish before a new one can start.
        self._attempt_lock = threading.Lock()
        self._generation = 0
        self.attempts = 0
        self.recoveries = 0

    @property
    def running(self) -> bool:
        with self._lock:
            thread = self._thread
            stop = self._stop
        return bool(thread and thread.is_alive() and not stop.is_set())

    def start(self) -> None:
        if self.interval <= 0:
            self._log.info("[ASR] recovery probe disabled for %s (interval=0)", self.name)
            return
        with self._lock:
            if self.running:
                return
            self._generation += 1
            generation = self._generation
            stop_event = threading.Event()
            self._stop = stop_event
            thread = threading.Thread(
                target=self._loop, args=(generation, stop_event),
                name=f"asr-recover-{self.name}", daemon=True,
            )
            self._thread = thread
            thread.start()
            self._log.info("[ASR] recovery probe armed for %s every %.0fs",
                           self.name, self.interval)

    def stop(self) -> None:
        with self._lock:
            stop_event = self._stop
            stop_event.set()
            thread = self._thread
            self._thread = None
            # Retire this generation: an attempt already executing must not
            # count a late success or report into the next generation.
            self._generation += 1
        if thread is not None and thread is not threading.current_thread():
            # Teardown must never break the ASR close path: a probe thread that
            # was already replaced, or a Thread subclass with a different join
            # signature, must not raise here.
            try:
                thread.join(timeout=2.0)
            except Exception:  # noqa: BLE001
                self._log.debug("[ASR] recovery probe join failed", exc_info=True)

    def probe_once(self) -> bool:
        """Run one synchronous attempt (callers/manual tests)."""
        with self._attempt_lock:
            self.attempts += 1
            try:
                ok = bool(self._attempt())
            except Exception:  # noqa: BLE001 - a probe must never hurt the stream
                self._log.exception("[ASR] recovery probe for %s failed", self.name)
                return False
            if ok:
                self.recoveries += 1
            return ok

    def _attempt_for_generation(self, generation: int,
                                stop_event: threading.Event):
        with self._attempt_lock:
            with self._lock:
                if generation != self._generation or stop_event.is_set():
                    return None
            self.attempts += 1
            try:
                ok = bool(self._attempt())
            except Exception:  # noqa: BLE001 - a probe must never hurt the stream
                self._log.exception("[ASR] recovery probe for %s failed", self.name)
                ok = False
            with self._lock:
                if generation != self._generation or stop_event.is_set():
                    # Late result from a stopped/replaced generation: do not
                    # count it as a recovery.
                    return None
                if ok:
                    self.recoveries += 1
            return ok

    def _loop(self, generation: int = None,
              stop_event: threading.Event = None) -> None:
        if generation is None:
            generation = self._generation
        if stop_event is None:
            stop_event = self._stop
        while not stop_event.wait(self.interval):
            if stop_event.is_set():
                return
            result = self._attempt_for_generation(generation, stop_event)
            if result is None:
                return
            if result:
                keep_running = False
                if self._continue_if is not None:
                    try:
                        keep_running = bool(self._continue_if())
                    except Exception:  # noqa: BLE001
                        self._log.debug(
                            "[ASR] recovery probe continue check failed",
                            exc_info=True,
                        )
                if keep_running:
                    continue
                self._log.info("[ASR] recovery probe for %s succeeded; stopping",
                               self.name)
                return
