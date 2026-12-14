"""Read-only pre-meeting brief API (#333).

    GET /api/kb/brief?meeting_id=<id>

Returns the short Markdown brief that the local pack already builds for a
meeting (`kb_packs.brief_md`) plus the document list needed to label sources.
No table, no write, no model call: `provider.brief()` is the same read path the
host uses for overview answers.

The route is a private control-surface read.  `server.auth_middleware` rejects
anonymous calls whenever a control token is configured; the handler repeats
the same token check so the route stays private even if a test app or a relay
mounts it without the global middleware.
"""
from __future__ import annotations

import asyncio
import hmac
import os

from aiohttp import web

from host.kb import get_provider, require_meeting_id
from utils.logger import logger

COOKIE_NAME = "kunyu_control_token_v1"
_NO_STORE = {"Cache-Control": "no-store"}
_DOC_KEYS = ("doc_id", "title", "filename", "status", "chunks")


def _env_token() -> str:
    return (os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or "").strip()


def _authorized(request: web.Request) -> bool:
    token = _env_token()
    if not token:
        return True
    provided = (request.headers.get("X-Control-Token")
                or request.query.get("token")
                or request.cookies.get(COOKIE_NAME)
                or "")
    return hmac.compare_digest(str(provided), token)


def _invalid(message: str) -> web.Response:
    return web.json_response(
        {"code": "invalid", "message": str(message)}, status=400, headers=_NO_STORE)


def _unauthorized() -> web.Response:
    return web.json_response(
        {"code": "unauthorized", "message": "缺少或错误的控制令牌（X-Control-Token / ?token=）"},
        status=401, headers=_NO_STORE)


def _internal() -> web.Response:
    return web.json_response(
        {"code": "internal", "message": "资料简报暂时不可用"}, status=500, headers=_NO_STORE)


def _docs(status: dict) -> list:
    rows = status.get("docs") if isinstance(status, dict) else None
    if not isinstance(rows, list):
        return []
    docs = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        docs.append({key: row[key] for key in _DOC_KEYS if key in row})
    return docs


def _read(provider, meeting_id: str):
    """One worker turn: status + brief are both cheap SQLite/disk reads."""
    status = provider.status(meeting_id) or {}
    text = provider.brief(meeting_id) or ""
    return status, text


async def kb_brief(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    try:
        meeting_id = require_meeting_id(request.query.get("meeting_id"))
    except ValueError as exc:
        return _invalid(exc)
    name = request.query.get("provider") or os.getenv("KB_PROVIDER", "local")
    try:
        provider = get_provider(name)
        status, text = await asyncio.to_thread(_read, provider, meeting_id)
    except Exception:
        logger.exception("[KB] brief read failed")
        return _internal()
    if not isinstance(status, dict):
        status = {}
    if not isinstance(text, str):
        text = ""
    data = {
        "meeting_id": meeting_id,
        "brief_ready": bool(status.get("brief_ready")) and bool(text.strip()),
        "brief_md": text,
        "docs": _docs(status),
        "updated_at": status.get("updated_at"),
    }
    return web.json_response({"code": 0, "data": data}, headers=_NO_STORE)


def setup_kb_brief_routes(app: web.Application) -> None:
    app.router.add_get("/api/kb/brief", kb_brief)
