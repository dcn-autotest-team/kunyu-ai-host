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
"""
from __future__ import annotations

import threading
from typing import Callable

from utils.logger import logger


class RecoveryProbe:
    def __init__(self, name: str, attempt: Callable[[], bool], interval: float,
                 logger_=logger):
        self.name = name
        self._attempt = attempt
        self.interval = max(0.0, float(interval))
        self._log = logger_
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self.attempts = 0
        self.recoveries = 0

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive() and not self._stop.is_set())

    def start(self) -> None:
        if self.interval <= 0:
            self._log.info("[ASR] recovery probe disabled for %s (interval=0)", self.name)
            return
        with self._lock:
            if self.running:
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name=f"asr-recover-{self.name}", daemon=True,
            )
            self._thread.start()
            self._log.info("[ASR] recovery probe armed for %s every %.0fs",
                           self.name, self.interval)

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            # Teardown must never break the ASR close path: a probe thread that
            # was already replaced, or a Thread subclass with a different join
            # signature, must not raise here.
            try:
                thread.join(timeout=2.0)
            except Exception:  # noqa: BLE001
                self._log.debug("[ASR] recovery probe join failed", exc_info=True)
        self._thread = None

    def probe_once(self) -> bool:
        self.attempts += 1
        try:
            ok = bool(self._attempt())
        except Exception:  # noqa: BLE001 - a probe must never hurt the stream
            self._log.exception("[ASR] recovery probe for %s failed", self.name)
            return False
        if ok:
            self.recoveries += 1
        return ok

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            if self.probe_once():
                self._log.info("[ASR] recovery probe for %s succeeded; stopping",
                               self.name)
                return
