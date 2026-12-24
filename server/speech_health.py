"""Normalized speech/TTS health for Show Control and host status (#923).

``tts.status`` already records why the latest sentence produced no playable
audio (HTTP 500, silent WAV, blocked fallback).  Show Control and the stage
page consume a normalized snapshot only while a host meeting is live, so a
stale error from a finished meeting never leaks into the idle stage.

Separate from ``render_health`` (#924): render degradation is about the
digital-human picture, this is about whether the sentence was actually spoken.
"""
from __future__ import annotations

import sys
from typing import Any, Dict, Optional

LIVE_STATES = ("discussing", "closing")


def normalize_speech_health(raw: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    error = str(raw.get("error") or "").strip() or None
    silent = bool(raw.get("silent")) or (error is not None and "静音" in error)
    degraded = bool(raw.get("degraded")) or bool(error)
    return {
        "ok": not degraded,
        "degraded": degraded,
        "error": error,
        "silent": silent,
    }


def _runner_brain():
    try:
        module = sys.modules.get("host.runner")
        runner = getattr(module, "runner", None)
        return getattr(runner, "brain", None)
    except Exception:  # noqa: BLE001 - diagnostics must not break a snapshot
        return None


def host_speech_live() -> bool:
    """True only while the host brain is in a live meeting state."""
    return getattr(_runner_brain(), "state", None) in LIVE_STATES


def current_speech_health() -> Dict[str, Any]:
    error = None
    if host_speech_live():
        try:
            from tts import status as tts_status
            error = tts_status.last_error()
        except Exception:  # noqa: BLE001 - diagnostics must not break a snapshot
            error = None
    return normalize_speech_health({"error": error})
