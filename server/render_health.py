"""Normalized render-service health for Show Control and host status (#924).

Two read-only sources, combined without touching media or the render
service itself:

- ``ProgramSupervisor`` probes ``<render_url>/health`` every few seconds, so
  an unreachable render service is known even before the first line is spoken.
- The active ``RemoteM150`` avatar reports ``audio_only``/``error`` through
  ``render_status()`` after a ``/render`` call actually fails (or clears them
  once a chunk renders again).

``degraded`` means the digital-human picture cannot be trusted: the render
service answered unhealthy, or the avatar fell back to audio-only / reported
a render error.  ``None`` probe state (no supervisor yet, or a standalone
ShowState) is not treated as degraded by itself.
"""
from __future__ import annotations

import sys
from typing import Any, Dict, Optional


def normalize_render_health(raw: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    probe = raw.get("probe_healthy")
    probe_healthy = probe if probe in (True, False) else None
    audio_only = bool(raw.get("audio_only"))
    error = str(raw.get("error") or "").strip() or None
    if error is None and probe_healthy is False:
        error = str(raw.get("probe_error") or "").strip() or "渲染服务健康检查未通过"
    degraded = bool(raw.get("degraded")) or audio_only or bool(error) or probe_healthy is False
    return {
        "ok": not degraded,
        "degraded": degraded,
        "audio_only": audio_only,
        "error": error,
        "probe_healthy": probe_healthy,
    }


def _avatar_render_status() -> Dict[str, Any]:
    try:
        module = sys.modules.get("host.runner")
        runner = getattr(module, "runner", None)
        brain = getattr(runner, "brain", None)
        sid = getattr(brain, "sessionid", None)
        if not sid:
            return {}
        from server.session_manager import session_manager
        avatar = session_manager.get_session(sid)
        snapshot = getattr(avatar, "render_status", None)
        if callable(snapshot):
            return snapshot() or {}
    except Exception:  # noqa: BLE001 - diagnostics must not break a snapshot
        return {}
    return {}


def current_render_health(app=None, *, include_avatar: bool = True) -> Dict[str, Any]:
    probe_healthy: Optional[bool] = None
    probe_error = ""
    if app is not None:
        try:
            supervisor = app.get("program_supervisor")
        except Exception:  # noqa: BLE001
            supervisor = None
        snapshot = getattr(supervisor, "snapshot", None)
        if callable(snapshot):
            try:
                info = snapshot() or {}
            except Exception:  # noqa: BLE001
                info = {}
            if isinstance(info, dict):
                healthy = info.get("healthy")
                probe_healthy = healthy if healthy in (True, False) else None
                probe_error = str(info.get("error") or "")
    avatar = _avatar_render_status() if include_avatar else {}
    return normalize_render_health({
        "probe_healthy": probe_healthy,
        "probe_error": probe_error,
        "audio_only": bool(avatar.get("audio_only")),
        "error": avatar.get("error"),
    })
