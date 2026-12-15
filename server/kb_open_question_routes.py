"""拒答问题清单只读 API（#344）。

`GET /api/kb/open-questions?meeting_id=&reason=&limit=`

- 鉴权沿用 `control_auth_middleware` 的 `/api/` 前缀，没有公开白名单；
- `meeting_id` 必填（缺省/非法 → 400）；
- `reason` 可选，必须是 `no_kb_hit|low_confidence|llm_error`；
- 不存在的 meeting_id 返回 200 空列表，不伪造记录；
- 只读，不提供标记「已补充」的写接口。
"""
from __future__ import annotations

import asyncio

from aiohttp import web

from host.kb.base import require_meeting_id
from host.kb.refusals import REASONS, REASON_LABELS, list_open_questions
from utils.logger import logger

_NO_STORE = {"Cache-Control": "no-store"}


def _ok(data):
    return web.json_response({"code": 0, "data": data}, headers=_NO_STORE)


def _error(message, status=400):
    return web.json_response({"code": "invalid", "message": str(message)},
                             status=status, headers=_NO_STORE)


async def open_questions(request):
    try:
        meeting_id = require_meeting_id(request.query.get("meeting_id"))
    except ValueError as exc:
        return _error(exc)
    reason = (request.query.get("reason") or "").strip()
    if reason and reason not in REASONS:
        return _error("reason must be one of: " + ", ".join(REASONS))
    raw_limit = request.query.get("limit")
    try:
        limit = int(raw_limit) if raw_limit not in (None, "") else 100
    except (TypeError, ValueError):
        return _error("limit must be an integer")
    if not 1 <= limit <= 500:
        return _error("limit must be 1-500")
    try:
        data = await asyncio.to_thread(
            list_open_questions, meeting_id, reason or None, limit)
    except Exception:
        logger.exception("[KB] open-question list failed:")
        return _error("open questions unavailable", 500)
    data["reason_labels"] = dict(REASON_LABELS)
    return _ok(data)


def setup_kb_open_question_routes(app: web.Application) -> None:
    app.router.add_get("/api/kb/open-questions", open_questions)
