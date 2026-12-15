"""Incremental bilingual-caption translation endpoint (#328).

POST /api/host/caption/translate
    {"text": "已定稿的一句字幕", "lang": "en",
     "meeting_id": "可选，缺省取本进程正在开的会",
     "context": ["可选，最多 3 句前文，仅用于理解上下文"],
     "final": true}

The page sends only *final* captions (the current stage pages already emit
``final: true`` caption messages). ``final: false`` is answered without a
request so a page bug cannot multiply cost. Every LLM failure is a normal 200
with the original text and ``translation_unavailable: true``; the endpoint does
not turn an unreachable model into a 500. ``lang`` outside the contract is a
400. The request/parser/cache/breaker live in ``host/translate.py``; this module
only validates the HTTP envelope.
"""
import asyncio
import json

from aiohttp import web

from host import translate
from utils.logger import logger

MAX_BODY_BYTES = 12 * 1024
ENGINE = web.AppKey("caption_translate_engine", translate.Translator)


def _invalid(message, status=400):
    return web.json_response(
        {"code": "invalid", "message": str(message)},
        status=status, headers={"Cache-Control": "no-store"})


def _engine(request) -> translate.Translator:
    return request.app.get(ENGINE) or translate.get_engine()


async def translate_caption(request):
    if (request.content_type != "application/json"
            or request.content_length is None
            or request.content_length > MAX_BODY_BYTES):
        return _invalid("需要小于 12 KB 的 JSON 翻译请求")
    try:
        body = json.loads(await request.text())
    except ValueError:
        return _invalid("body 必须是 JSON 对象")
    if not isinstance(body, dict):
        return _invalid("body 必须是 JSON 对象")

    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        return _invalid("text 必须是非空字符串")
    if len(text.strip()) > translate.MAX_TEXT_CHARS:
        return _invalid("text 超过 %d 字" % translate.MAX_TEXT_CHARS)

    lang = body.get("lang")
    if not isinstance(lang, str) or not lang.strip():
        return _invalid("lang 必填")
    try:
        target = translate.canonical_lang(lang)
    except translate.InvalidLanguage as exc:
        return _invalid(exc)

    meeting_id = body.get("meeting_id")
    if meeting_id is not None:
        if not isinstance(meeting_id, str):
            return _invalid("meeting_id 必须是字符串")
        meeting_id = meeting_id.strip() or None

    context = body.get("context")
    if context is not None:
        if not isinstance(context, list) or len(context) > translate.MAX_CONTEXT_LINES:
            return _invalid("context 最多 %d 句字符串" % translate.MAX_CONTEXT_LINES)
        if any(not isinstance(item, str) for item in context):
            return _invalid("context 必须是字符串数组")

    final = body.get("final", True)
    if not isinstance(final, bool):
        return _invalid("final 必须是布尔值")

    try:
        result = await asyncio.to_thread(
            _engine(request).translate, text, target,
            meeting_id=meeting_id, context=context, final=final)
    except ValueError as exc:
        return _invalid(exc)
    except Exception:  # noqa: BLE001 - translation must never break the caption feed
        logger.exception("[TRANSLATE] route failure")
        result = {
            "original": text.strip(), "translation": "", "lang": target,
            "target_language": translate.LANGUAGES.get(target, ""),
            "terms": [], "terms_enforced": False, "cached": False,
            "translation_unavailable": True, "reason": "internal_error",
            "elapsed_ms": 0.0, "vocab_version": "", "meeting_id": meeting_id or "",
        }
    return web.json_response({"code": 0, "data": result},
                             headers={"Cache-Control": "no-store"})


def setup_translate_routes(app, engine=None):
    if engine is not None:
        app[ENGINE] = engine
    app.router.add_post("/api/host/caption/translate", translate_caption)
