"""HTTP API for server-persisted voiceprints and speaker labels.

All endpoints are additive to the meeting host API and use the same SQLite
database as meeting minutes (``meeting_host/minutes/meetings.db``).
"""
from __future__ import annotations

import asyncio

from aiohttp import web

from server import voiceprint_store
from utils.logger import logger


def _ok(data=None):
    return web.json_response({"code": 0, "data": data}, headers={"Cache-Control": "no-store"})


def _bad(message, status=400):
    return web.json_response({"code": "invalid", "message": message}, status=status)


async def _json_object(request):
    payload = await request.json()
    if not isinstance(payload, dict):
        raise ValueError("expected a JSON object")
    return payload


async def list_voiceprints(request):
    try:
        rows = await asyncio.to_thread(voiceprint_store.list_voiceprints)
        return _ok(rows)
    except Exception as exc:
        logger.exception("[voiceprint] list failed:")
        return _bad(str(exc), 500)


async def create_voiceprint(request):
    try:
        payload = await _json_object(request)
    except Exception:
        return _bad("invalid JSON")
    try:
        record = await asyncio.to_thread(voiceprint_store.upsert_voiceprint, payload)
        return _ok(record)
    except ValueError as exc:
        return _bad(str(exc))
    except Exception as exc:
        logger.exception("[voiceprint] save failed:")
        return _bad(str(exc), 500)


async def delete_voiceprint(request):
    voiceprint_id = request.match_info.get("id", "")
    try:
        removed = await asyncio.to_thread(voiceprint_store.delete_voiceprint, voiceprint_id)
    except Exception as exc:
        logger.exception("[voiceprint] delete failed:")
        return _bad(str(exc), 500)
    if not removed:
        return _bad("voiceprint not found", 404)
    return _ok({"id": voiceprint_id, "deleted": True})


async def list_speaker_labels(request):
    meeting_key = request.query.get("meeting_key", "")
    meeting_id = request.query.get("meeting_id", "")
    if not meeting_key and not meeting_id:
        return _bad("meeting_key or meeting_id required", 400)
    try:
        rows = await asyncio.to_thread(
            voiceprint_store.list_speaker_labels, meeting_key, meeting_id
        )
        return _ok(rows)
    except Exception as exc:
        logger.exception("[voiceprint] labels list failed:")
        return _bad(str(exc), 500)


async def save_speaker_labels(request):
    try:
        payload = await request.json()
    except Exception:
        return _bad("invalid JSON")
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("labels"), list):
        items = payload["labels"]
    elif isinstance(payload, dict):
        items = [payload]
    else:
        return _bad("expected an object or a list of labels")
    if not items:
        return _ok({"saved": 0})
    saved = []
    try:
        for item in items:
            saved.append(await asyncio.to_thread(voiceprint_store.upsert_speaker_label, item))
    except ValueError as exc:
        return _bad(str(exc))
    except Exception as exc:
        logger.exception("[voiceprint] label save failed:")
        return _bad(str(exc), 500)
    return _ok({"saved": len(saved), "labels": saved})


def setup_voiceprint_routes(app):
    try:
        voiceprint_store.init_schema()
    except Exception as exc:
        logger.warning("[voiceprint] schema init failed: %s", exc)
    app.router.add_get("/api/host/voiceprints", list_voiceprints)
    app.router.add_post("/api/host/voiceprints", create_voiceprint)
    app.router.add_delete("/api/host/voiceprints/{id}", delete_voiceprint)
    app.router.add_get("/api/host/speaker-labels", list_speaker_labels)
    app.router.add_post("/api/host/speaker-labels", save_speaker_labels)
