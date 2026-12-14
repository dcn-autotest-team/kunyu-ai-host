"""Meeting-memory management API (#332).

Four routes, all behind the existing control-auth middleware (the `/api/`
prefix is already protected; this module adds no auth rules of its own):

    GET  /api/kb/memory             list entries (optional meeting_id filter)
    POST /api/kb/memory/delete      soft delete by id, or a whole meeting_id
    POST /api/kb/memory/restore     undo the soft delete
    POST /api/kb/memory/entries     structured write (operator/test path)

The automatic write side runs at meeting close through the local provider's
build pipeline (source="memory"); this API is the management/correction
surface. `KB_MEMORY_INGEST=0` turns a write request into 409, and recall
returns no memory hits, but the rows stay in the database.
"""
from __future__ import annotations

import asyncio
import os
import re

from aiohttp import web

from host.kb.base import get_provider, require_meeting_id, validate_meeting_id
from host.kb.memory import MemoryDisabled, MemoryValidationError
from utils.logger import logger

_MEMORY_ID_RE = re.compile(r"^mem-[0-9a-f]{12}$")
_NO_STORE = {"Cache-Control": "no-store"}


def _provider(request):
    name = request.query.get("provider") or os.getenv("KB_PROVIDER", "local")
    return get_provider(name)


def _ok(data):
    return web.json_response({"code": 0, "data": data}, headers=_NO_STORE)


def _error(code, message, status=400):
    return web.json_response({"code": code, "message": str(message)},
                             status=status, headers=_NO_STORE)


def _unsupported(provider):
    return web.json_response(
        {"code": "unsupported",
         "message": f"知识库后端 {getattr(provider, 'name', '')} 不支持会议记忆"},
        status=501, headers=_NO_STORE)


async def _params(request) -> dict:
    try:
        data = await request.json()
    except Exception:
        raise ValueError("invalid JSON")
    if not isinstance(data, dict):
        raise ValueError("invalid JSON")
    return data


def _int_param(raw, default, low, high):
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError("参数需为整数")
    return max(low, min(high, value))


async def list_memory(request):
    try:
        meeting_id = request.query.get("meeting_id")
        if meeting_id:
            meeting_id = validate_meeting_id(meeting_id)
        include_deleted = (request.query.get("include_deleted", "1")
                           .strip().lower() not in ("0", "false", "off", "no"))
        limit = _int_param(request.query.get("limit"), 200, 1, 500)
    except ValueError as exc:
        return _error("invalid", exc)
    try:
        provider = _provider(request)
        if not callable(getattr(provider, "memory_list", None)):
            return _unsupported(provider)
        items = await asyncio.to_thread(
            provider.memory_list, meeting_id, include_deleted, limit)
        counts = (await asyncio.to_thread(provider.memory_counts, meeting_id)
                  if callable(getattr(provider, "memory_counts", None))
                  else {"active": 0, "deleted": 0})
        ingests = (await asyncio.to_thread(provider.memory_ingests, meeting_id)
                   if callable(getattr(provider, "memory_ingests", None)) else [])
        enabled = (provider.memory_enabled()
                   if callable(getattr(provider, "memory_enabled", None)) else None)
        return _ok({"meeting_id": meeting_id or "",
                    "items": items, "counts": counts, "ingests": ingests,
                    "memory_enabled": enabled})
    except Exception as exc:
        logger.exception("[KB] memory list failed:")
        return _error("internal", "会议记忆列表暂时不可用", 500)


async def _set_deleted(request, deleted: bool):
    try:
        params = await _params(request)
    except ValueError as exc:
        return _error("invalid", exc)
    memory_id = str(params.get("id") or "").strip()
    meeting_id = str(params.get("meeting_id") or "").strip()
    if memory_id and not _MEMORY_ID_RE.fullmatch(memory_id):
        return _error("invalid", "memory id 格式不正确")
    if not memory_id and not meeting_id:
        return _error("invalid", "需要 id 或 meeting_id")
    try:
        if meeting_id:
            meeting_id = require_meeting_id(meeting_id)
        provider = _provider(request)
        method = getattr(provider, "memory_delete" if deleted else "memory_restore", None)
        if not callable(method):
            return _unsupported(provider)
        result = await asyncio.to_thread(method, memory_id or None, meeting_id or None)
        if result is None:
            return _error("not_found", "会议记忆不存在", 404)
        row = result.get("row")
        data = {"changed": bool(result.get("changed")),
                "affected": int(result.get("affected") or 0),
                "deleted": bool(deleted),
                "id": memory_id or None,
                "meeting_id": meeting_id or (row or {}).get("meeting_id")}
        if row is not None:
            data["active"] = bool(row.get("active"))
            data["deleted_at"] = row.get("deleted_at")
        return _ok(data)
    except ValueError as exc:
        return _error("invalid", exc)
    except Exception:
        logger.exception("[KB] memory %s failed:", "delete" if deleted else "restore")
        return _error("internal", "会议记忆操作暂时不可用", 500)


async def delete_memory(request):
    return await _set_deleted(request, True)


async def restore_memory(request):
    return await _set_deleted(request, False)


async def write_entries(request):
    try:
        params = await _params(request)
    except ValueError as exc:
        return _error("invalid", exc)
    raw_meeting_id = params.get("meeting_id")
    if raw_meeting_id is None or not str(raw_meeting_id).strip():
        return _error("invalid", "meeting_id 不能为空")
    try:
        meeting_id = require_meeting_id(raw_meeting_id)
    except ValueError as exc:
        return _error("invalid", exc)
    entries = params.get("entries")
    if not isinstance(entries, list) or not entries:
        return _error("invalid", "entries 必须是非空数组")
    try:
        provider = _provider(request)
        if not callable(getattr(provider, "memory_write", None)):
            return _unsupported(provider)
        data = await asyncio.to_thread(
            provider.memory_write, meeting_id, entries,
            str(params.get("meeting_key") or ""),
            str(params.get("meeting_title") or ""))
        return _ok(data)
    except MemoryDisabled as exc:
        return _error("disabled", f"{exc}；关闭开关不会删除历史条目", 409)
    except MemoryValidationError as exc:
        return _error("invalid", exc)
    except ValueError as exc:
        return _error("invalid", exc)
    except Exception:
        logger.exception("[KB] memory write failed:")
        return _error("internal", "会议记忆写入暂时不可用", 500)


def setup_kb_memory_routes(app: web.Application) -> None:
    app.router.add_get("/api/kb/memory", list_memory)
    app.router.add_post("/api/kb/memory/delete", delete_memory)
    app.router.add_post("/api/kb/memory/restore", restore_memory)
    app.router.add_post("/api/kb/memory/entries", write_entries)
