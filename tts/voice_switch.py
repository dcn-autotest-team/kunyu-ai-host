"""Operator-gated voice switching for the meeting host.

Why: when the primary TTS backend fails, the fallback backends speak in a
*different* voice. A silent swap mid-meeting is worse than a short pause — the
audience hears a different person introduce the same meeting. Since 2026-12-07
the switch is therefore a decision the operator makes:

* ``ask``  (default) — raise a request, wait for the page to approve, then
  switch. On timeout follow ``KUNYU_TTS_SWITCH_ON_TIMEOUT`` (``speak`` keeps
  the meeting audible, ``skip`` keeps the voice and drops the sentence).
* ``auto`` — old behavior: switch immediately, still logged loudly.
* ``never`` — never change voice; failed sentences are skipped.

The gate is process-wide (one meeting per process) and safe to call from the
TTS worker thread while the HTTP handler resolves it.
"""
from __future__ import annotations

import os
import threading
import time

from utils.logger import logger

POLICIES = ("ask", "auto", "never")
TIMEOUT_ACTIONS = ("speak", "skip")


def _env_str(name: str, default: str) -> str:
    value = (os.getenv(name) or "").strip().lower()
    return value or default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


class VoiceSwitchGate:
    """Decides whether a degraded backend may speak in a different voice."""

    def __init__(self, policy: str | None = None, wait_seconds: float | None = None,
                 on_timeout: str | None = None, deny_cooldown: float = 60.0,
                 clock=time.monotonic, logger_=logger):
        policy = (policy or _env_str("KUNYU_TTS_VOICE_SWITCH_POLICY", "ask")).lower()
        self.policy = policy if policy in POLICIES else "ask"
        self.wait_seconds = (
            _env_float("KUNYU_TTS_SWITCH_WAIT_SEC", 8.0)
            if wait_seconds is None else float(wait_seconds)
        )
        action = (on_timeout or _env_str("KUNYU_TTS_SWITCH_ON_TIMEOUT", "speak")).lower()
        self.on_timeout = action if action in TIMEOUT_ACTIONS else "speak"
        self.deny_cooldown = max(0.0, float(deny_cooldown))
        self._clock = clock
        self._log = logger_
        self._cond = threading.Condition()
        self._approved = False
        self._pending = None          # {"reason", "since", "deadline"}
        self._aborted = False         # explicit retry cancelled a pending ask (#923)
        self._denied_until = 0.0
        self._requests = 0
        self._approvals = 0
        self._denials = 0
        self._timeouts = 0

    # ── queries ────────────────────────────────────────────────────────────
    @property
    def approved(self) -> bool:
        with self._cond:
            return self._approved

    def pending(self) -> dict | None:
        with self._cond:
            return dict(self._pending) if self._pending else None

    def snapshot(self) -> dict:
        now = self._clock()
        with self._cond:
            pending = dict(self._pending) if self._pending else None
            return {
                "policy": self.policy,
                "wait_seconds": self.wait_seconds,
                "on_timeout": self.on_timeout,
                "approved": self._approved,
                "pending": bool(pending),
                "reason": (pending or {}).get("reason"),
                "waited_s": round(now - pending["since"], 1) if pending else 0.0,
                "deny_cooldown_s": round(max(0.0, self._denied_until - now), 1),
                "requests": self._requests,
                "approvals": self._approvals,
                "denials": self._denials,
                "timeouts": self._timeouts,
            }

    # ── decision ───────────────────────────────────────────────────────────
    def allow(self, reason: str = "") -> bool:
        """True when the caller may use a backend with a different voice."""
        if self.policy == "auto":
            return True
        if self.policy == "never":
            self._log.warning("[TTS] voice switch policy=never; sentence skipped (%s)", reason)
            return False

        now = self._clock()
        with self._cond:
            if self._approved:
                return True
            if now < self._denied_until:
                return False
            self._requests += 1
            self._pending = {"reason": reason, "since": now, "deadline": now + self.wait_seconds}
            self._log.warning(
                "[TTS] voice change needs approval (%.0fs window): %s", self.wait_seconds, reason
            )
            self._cond.notify_all()
            deadline = self._pending["deadline"]
            while self._pending is not None and not self._aborted:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=remaining)
            aborted = self._aborted
            self._aborted = False
            pending = self._pending
            self._pending = None
            if aborted:
                self._log.warning(
                    "[TTS] pending voice switch cancelled (explicit retry); keeping the primary voice"
                )
                return False
            if self._approved:
                self._approvals += 1
                self._log.warning("[TTS] operator approved the voice switch")
                return True
            if pending is not None:
                # Still pending => the wait ran out without a decision.
                self._timeouts += 1
                if self.on_timeout == "speak":
                    self._approved = True
                    self._log.warning(
                        "[TTS] no decision in %.0fs; continuing with the fallback voice "
                        "(KUNYU_TTS_SWITCH_ON_TIMEOUT=speak)", self.wait_seconds,
                    )
                    return True
                self._denied_until = self._clock() + self.deny_cooldown
                self._log.warning(
                    "[TTS] no decision in %.0fs; keeping the primary voice and skipping "
                    "sentences for %.0fs", self.wait_seconds, self.deny_cooldown,
                )
                return False
            # Resolved as a denial.
            self._denials += 1
            self._denied_until = self._clock() + self.deny_cooldown
            self._log.warning(
                "[TTS] operator declined the voice switch; keeping the primary voice "
                "for %.0fs", self.deny_cooldown,
            )
            return False

    def resolve(self, approve: bool) -> bool:
        """Page-side decision. Returns True when it applied to a pending request."""
        with self._cond:
            if self._pending is None:
                return False
            if approve:
                self._approved = True
                self._pending = None
            else:
                self._pending = None
                self._denied_until = self._clock() + self.deny_cooldown
            self._cond.notify_all()
            return True

    def abort_pending(self) -> bool:
        """Cancel a waiting ask without cooling down the fallback voice (#923).

        Called when the operator explicitly retries the primary TTS: the old
        sentence's fallback ask must not hold the TTS worker for 8 seconds.
        """
        with self._cond:
            if self._pending is None:
                return False
            self._pending = None
            self._aborted = True
            self._cond.notify_all()
            return True

    def reset(self) -> None:
        """Forget approvals/denials (new meeting, or the primary voice recovered)."""
        with self._cond:
            self._approved = False
            self._pending = None
            self._aborted = False
            self._denied_until = 0.0
            self._cond.notify_all()


_GATE = None
_GATE_LOCK = threading.Lock()


def get_gate() -> VoiceSwitchGate:
    global _GATE
    if _GATE is not None:
        return _GATE
    with _GATE_LOCK:
        if _GATE is None:
            _GATE = VoiceSwitchGate()
            _GATE._log.info(
                "[TTS] voice switch gate: policy=%s wait=%.0fs on_timeout=%s",
                _GATE.policy, _GATE.wait_seconds, _GATE.on_timeout,
            )
        return _GATE


def reset_gate_for_tests(gate: VoiceSwitchGate | None = None) -> None:
    global _GATE
    _GATE = gate
