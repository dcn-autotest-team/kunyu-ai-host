"""Live TTS activity gate (2026-12-23).

Fixed-line cache pre-warming runs in background threads during a live meeting.
It must never compete with the TTS request that is currently speaking: the
single Qwen3-TTS instance (8002) is the bottleneck (~1.5x realtime), so a
6-way background pre-warm started mid-utterance would slow the live stream
below realtime and cause audio underruns.

``live_tts()`` marks the live synthesis/feed window; ``wait_for_live_idle()``
is what background builders call before each synthesis request.  Pure stdlib,
no background threads, no polling unless a caller is waiting.
"""
from __future__ import annotations

import contextlib
import threading
import time

_cond = threading.Condition()
_active = 0
#: Background pre-warm cancel tokens.  Entering ``live_tts()`` cancels every
#: already-running background build immediately (no waiting): a build that
#: started earlier must not keep competing with the live utterance, nor write
#: a stale clip after the live line took the TTS/render capacity.
_background_cancels: set = set()


def live_tts_active() -> bool:
    """True while any live TTS utterance is synthesizing/feeding."""
    with _cond:
        return _active > 0


def register_background_cancel(event) -> None:
    """Register a background build's cancel token (``Application`` style)."""
    with _cond:
        _background_cancels.add(event)


def unregister_background_cancel(event) -> None:
    with _cond:
        _background_cancels.discard(event)


@contextlib.contextmanager
def background_cancel_scope(event):
    register_background_cancel(event)
    try:
        yield event
    finally:
        unregister_background_cancel(event)


@contextlib.contextmanager
def live_tts():
    """Mark one live TTS utterance; always decrements, even on exception."""
    global _active
    with _cond:
        _active += 1
        pending = list(_background_cancels)
    for event in pending:
        try:
            event.set()
        except Exception:  # noqa: BLE001 - a dead token must not break live TTS
            pass
    try:
        yield
    finally:
        with _cond:
            _active = max(0, _active - 1)
            _cond.notify_all()


def reset_for_tests() -> None:
    global _active
    with _cond:
        _active = 0
        _background_cancels.clear()
        _cond.notify_all()


def wait_for_live_idle(cancel_event=None, timeout: float | None = None,
                       poll: float = 0.05) -> bool:
    """Block until no live TTS is active.

    Returns ``True`` when idle, ``False`` when cancelled or timed out.
    ``cancel_event`` is the builder's existing supersede/disconnect event.
    """
    deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
    with _cond:
        while _active > 0:
            if cancel_event is not None and cancel_event.is_set():
                return False
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                _cond.wait(min(poll, remaining))
            else:
                _cond.wait(poll)
        if cancel_event is not None and cancel_event.is_set():
            return False
        return True
