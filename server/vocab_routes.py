"""HTTP API for the meeting glossary: global layer + per-meeting override (#324).

GET    /api/vocab?meeting_id=<id>   read both layers + merged terms + hotwords
PUT    /api/vocab                   replace one layer:
                                    {"scope":"global"|"meeting", "meeting_id":..., "terms":[...]}
DELETE /api/vocab                   clear one layer:
                                    ?scope=meeting&meeting_id=<id> | ?scope=global

鉴权沿用 server/auth_middleware：路径在 PROTECTED_PREFIXES 内，语义与
/api/host/* 一致（配置了 KUNYU_CONTROL_TOKEN 才要求令牌）。存储与合并规则
全部在 host/vocab.py；本模块只做参数校验、写落盘和 KB 查询缓存失效。
注入点：ASR 客户端读 host/vocab.current_hotwords()，KB 读 aliases()。
"""
import json

from aiohttp import web

from host import vocab
from host.kb.base import require_meeting_id, validate_meeting_id
from host.kb.local_pack import invalidate_query_cache
from utils.logger import logger


def _invalid(message, status=400):
    return web.json_response({"code": "invalid", "message": str(message)}, status=status)


def _invalidate(meeting_id):
    """写入后立刻让旧别名下的缓存答案失效；返回值只用于日志。"""
    dropped = invalidate_query_cache(meeting_id)
    if dropped:
        logger.info("[VOCAB] dropped %d cached KB queries (%s)",
                    dropped, meeting_id or "all meetings")
    return dropped


async def get_vocab(request):
    raw_meeting = request.query.get("meeting_id")
    meeting_id = None
    if str(raw_meeting or "").strip():
        try:
            meeting_id = validate_meeting_id(raw_meeting)
        except ValueError as exc:
            return _invalid(exc)
    return web.json_response({"code": 0, "data": {
        "global_terms": vocab.load_global(),
        "meeting_id": meeting_id,
        "meeting_terms": vocab.load_meeting(meeting_id) if meeting_id else None,
        "effective_terms": vocab.effective(meeting_id),
        "hotwords": vocab.hotwords(meeting_id),
        "limits": vocab.LIMITS,
        "active_meeting": vocab.active_meeting(),
    }})


async def put_vocab(request):
    try:
        body = json.loads(await request.text())
    except ValueError:
        return _invalid("body 必须是 JSON 对象")
    if not isinstance(body, dict):
        return _invalid("body 必须是 JSON 对象")
    scope = str(body.get("scope") or "").strip().lower()
    try:
        if scope == "global":
            terms = vocab.save_global(body.get("terms"))
            meeting_id = None
        elif scope == "meeting":
            meeting_id = require_meeting_id(body.get("meeting_id"))
            terms = vocab.save_meeting(meeting_id, body.get("terms"))
        else:
            return _invalid('scope 必须是 "global" 或 "meeting"')
    except ValueError as exc:
        return _invalid(exc)
    return web.json_response({"code": 0, "data": {
        "scope": scope,
        "meeting_id": meeting_id,
        "count": len(terms),
        "hotwords": vocab.hotwords(meeting_id),
        "dropped_cached_queries": _invalidate(meeting_id),
    }})


async def delete_vocab(request):
    scope = str(request.query.get("scope") or "meeting").strip().lower()
    try:
        if scope == "global":
            cleared = vocab.clear_global()
            meeting_id = None
        elif scope == "meeting":
            meeting_id = require_meeting_id(request.query.get("meeting_id"))
            cleared = vocab.clear_meeting(meeting_id)
        else:
            return _invalid('scope 必须是 "global" 或 "meeting"')
    except ValueError as exc:
        return _invalid(exc)
    return web.json_response({"code": 0, "data": {
        "scope": scope,
        "meeting_id": meeting_id,
        "cleared": cleared,
        "hotwords": vocab.hotwords(meeting_id),
        "dropped_cached_queries": _invalidate(meeting_id),
    }})


def setup_vocab_routes(app):
    app.router.add_get("/api/vocab", get_vocab)
    app.router.add_put("/api/vocab", put_vocab)
    app.router.add_delete("/api/vocab", delete_vocab)
