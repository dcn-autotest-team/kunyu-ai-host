"""大会 Q&A HTTP API（/api/event/qa/*）。

注册方式（维护者在 ``server/routes.py`` 的 ``setup_routes(app)`` 中加入；
当前 150 生产文件已预留这段 try/except，可直接复用）::

    # 大会 Q&A（附加式；模块缺失时不影响主持主流程）
    try:
        from event_host.qa_routes import setup_qa_routes
        setup_qa_routes(app)
        logger.info("[EVENT] Q&A routes enabled at /api/event/qa/*")
    except Exception as e:
        logger.warning("[EVENT] failed to register Q&A routes: %s", e)

注意：
- 必须在 ``app.router.add_static('/', path='web')`` **之前** 注册/挂载；
  ``/event/`` 静态目录仍由现有 ``event_host/web`` 提供，本模块不重复挂载。
- ``setup_qa_routes`` 只注册 HTTP 路由，不启动 WebRTC、不调用
  ``/offer``、``/api/host/start``、``/api/host/audio``、``/api/host/rebind``。
- 前端页面：``/event/qa.html?pack=<id>``（观众）与
  ``/event/qa-console.html?pack=<id>``（操作者）。

接口
----
======================================  ======  ============================
路径                                    方法    说明
======================================  ======  ============================
/api/event/qa/submit                    POST    观众提交（无鉴权，限流）
/api/event/qa/list?pack=&status=        GET     问题列表（操作者）
/api/event/qa/moderate                  POST    approve/reject/reset
/api/event/qa/draft                     POST    调用 brain.draft_answer
/api/event/qa/speak                     POST    调用 brain.speak 播报
/api/event/qa/export?pack=              GET     Markdown 导出
/api/event/qa/status?pack=              GET     状态计数
======================================  ======  ============================

鉴权：``EVENT_CONTROL_TOKEN`` 非空时，除 ``submit`` 外全部要求
``X-Event-Token`` 完全匹配（含读接口，因为问题里可能有观众个人信息）。
未设置 token 时保持内网开放，与 ``/api/event/*`` 现有行为一致。

核心 brain 契约（可选扩展，本模块不修改 host/）::

    brain.draft_answer(text: str) -> str | (str, citations)
                                  | {"text": str, "citations": list}
    brain.speak(text, kind="answer", interrupt=True,
                citations=[...], force=True)  # citations/force 可缺省

``draft_answer`` 缺失时返回 400 ``{"code":"unsupported"}``；``speak`` 不接受
``citations``/``force`` 时自动降级为最小的可调用参数，并在响应的
``degraded``/``message`` 中说明。
"""
from __future__ import annotations

import asyncio
import hmac
import inspect
import os
import threading
import time

from aiohttp import web

from event_host import qa, store
from event_host.control import LIVE_STATES, assert_pack_scope
from event_host.schema import PackValidationError, validate_name
from utils.logger import logger

_QA_LOCK = web.AppKey("event_qa_lock", asyncio.Lock)
# 直接调用 handler（不经 setup_qa_routes）时的兜底锁
_FALLBACK_LOCK = asyncio.Lock()

RATE_LIMIT_WINDOW = 60.0   # 秒
RATE_LIMIT_MAX = 60        # 每个 IP 每个窗口允许的问题条数
_RATE_LIMIT = {}
_RATE_LIMIT_LOCK = threading.Lock()
_RATE_PRUNE_AT = 4096

_HEADERS = {"Cache-Control": "no-store"}


class _Unsupported(qa.QAError):
    """核心 brain 缺少可选方法；HTTP 层返回 400 {"code":"unsupported"}。"""


# ── 响应 / 错误 ───────────────────────────────────────────────────────────

def _json(data, status=200):
    return web.json_response(data, status=status, headers=_HEADERS)


def _invalid(message, code="invalid"):
    return _json({"code": code, "message": str(message)}, status=400)


def _not_found(message="not found"):
    return _json({"code": "not_found", "message": str(message)}, status=404)


def _unauthorized():
    return _json(
        {"code": "unauthorized", "message": "invalid X-Event-Token"},
        status=401,
    )


def _translate(exc, where):
    """把内部异常映射为契约错误；未知异常只记日志，不把堆栈返回给前端。"""
    if isinstance(exc, (store.PackNotFound, qa.QuestionNotFound)):
        return _not_found(str(exc))
    if isinstance(exc, _Unsupported):
        return _invalid(str(exc), code="unsupported")
    if isinstance(exc, (PackValidationError, qa.QAError, ValueError)):
        return _invalid(str(exc))
    logger.exception("[EVENT-QA] %s failed:", where)
    return _invalid("服务暂时不可用，请稍后重试")


# ── 鉴权 / 限流 / 请求体 ──────────────────────────────────────────────────

def _authorized(request):
    token = os.getenv("EVENT_CONTROL_TOKEN", "")
    if not token:
        return True
    provided = request.headers.get("X-Event-Token", "")
    try:
        return hmac.compare_digest(str(provided), token)
    except TypeError:
        # compare_digest 不接受非 ASCII 字符串
        return False


def _rate_allow(ip, now=None):
    """滑动窗口（固定窗口实现）：每个 IP 每 60 秒最多 60 条。"""
    at = time.monotonic() if now is None else float(now)
    with _RATE_LIMIT_LOCK:
        entry = _RATE_LIMIT.get(ip)
        if entry is None or at - entry[0] >= RATE_LIMIT_WINDOW:
            _RATE_LIMIT[ip] = (at, 1)
            _prune_rate(at)
            return True
        if entry[1] >= RATE_LIMIT_MAX:
            return False
        _RATE_LIMIT[ip] = (entry[0], entry[1] + 1)
        return True


def _prune_rate(now):
    if len(_RATE_LIMIT) <= _RATE_PRUNE_AT:
        return
    stale = [
        ip for ip, (start, _count) in _RATE_LIMIT.items()
        if now - start >= RATE_LIMIT_WINDOW
    ]
    for ip in stale:
        _RATE_LIMIT.pop(ip, None)
    if len(_RATE_LIMIT) <= _RATE_PRUNE_AT:
        return
    # 极端情况下（大量不同 IP 在同一窗口内）按窗口起点淘汰最旧条目
    overflow = len(_RATE_LIMIT) - _RATE_PRUNE_AT
    oldest = sorted(_RATE_LIMIT.items(), key=lambda item: item[1][0])[:overflow]
    for ip, _entry in oldest:
        _RATE_LIMIT.pop(ip, None)


def reset_rate_limits():
    """清空限流状态（测试/运维用）。"""
    with _RATE_LIMIT_LOCK:
        _RATE_LIMIT.clear()


def _client_ip(request):
    return str(getattr(request, "remote", None) or "unknown")


async def _json_object(request):
    try:
        params = await request.json()
    except Exception as exc:
        raise qa.QAError("请求体必须是合法 JSON 对象") from exc
    if not isinstance(params, dict):
        raise qa.QAError("请求体必须是 JSON 对象")
    return params


def _pack_id(value, where="pack"):
    if not isinstance(value, str) or not value.strip():
        raise qa.QAError(f"{where} is required")
    name = value.strip()
    validate_name(name)
    return name


# ── 事件包 / runner / brain ───────────────────────────────────────────────

async def _load_pack(pack):
    return await asyncio.to_thread(store.load_pack, pack)


def _current_runner():
    """每次请求重新读 host.runner.runner，测试可直接 patch。"""
    try:
        from host import runner as host_runner
        return host_runner.runner
    except Exception as exc:
        logger.warning("[EVENT-QA] runner unavailable: %s", exc)
        return None


def _brain_for_operator():
    """返回可操作的 brain；不在会议中时抛 QAError（API 层 400）。"""
    runner = _current_runner()
    brain = getattr(runner, "brain", None) if runner is not None else None
    if brain is None or getattr(brain, "state", None) not in LIVE_STATES:
        raise qa.QAError("host is not running，请先在 host.html 开始会议")
    return brain


def _speak_flags(speak):
    """detect 可选关键字：kind/interrupt/citations/force。"""
    flags = {"kind": False, "interrupt": False, "citations": False, "force": False}
    try:
        signature = inspect.signature(speak)
    except (TypeError, ValueError):
        return flags
    params = signature.parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return {key: True for key in flags}
    for key in flags:
        flags[key] = key in params
    return flags


async def _call_speak(brain, text, citations):
    speak = getattr(brain, "speak", None)
    if not callable(speak):
        raise _Unsupported("核心 brain 不支持播报（缺少 speak()）")
    flags = _speak_flags(speak)
    kwargs = {}
    if flags["kind"]:
        kwargs["kind"] = "answer"
    if flags["interrupt"]:
        kwargs["interrupt"] = True
    if flags["citations"]:
        kwargs["citations"] = list(citations or [])
    if flags["force"]:
        kwargs["force"] = True
    if inspect.iscoroutinefunction(speak):
        result = await speak(text, **kwargs)
    else:
        result = speak(text, **kwargs)
    if result is False:
        raise qa.QAError("播报被拒绝（可能已静音或播报队列已关闭）")
    degraded = not (flags["citations"] and flags["force"])
    message = None
    if degraded:
        message = "核心 brain.speak 不接受 citations/force，已降级播报（依据仍会写入问答导出）"
    return degraded, message


def _draft_text(result):
    """把 draft_answer 的多种返回形态统一成 (text, citations)。"""
    citations = []
    if isinstance(result, str):
        text = result
    elif isinstance(result, dict):
        text = result.get("text") or result.get("answer") or result.get("content") or ""
        citations = result.get("citations") or []
    elif isinstance(result, (tuple, list)):
        text = result[0] if result else ""
        citations = result[1] if len(result) > 1 else []
    else:
        text = ""
    if not isinstance(text, str) or not text.strip():
        raise qa.QAError("draft_answer 返回了空草稿")
    if citations is None:
        citations = []
    if isinstance(citations, str):
        citations = [{"title": citations.strip()}] if citations.strip() else []
    if not isinstance(citations, list):
        raise qa.QAError("draft_answer 返回的 citations 不是数组")
    return text.strip(), citations


async def _call_draft(brain, text):
    draft = getattr(brain, "draft_answer", None)
    if not callable(draft):
        raise _Unsupported(
            "核心 brain 未实现 draft_answer()；"
            "需要先在 host/brain.py 增加 draft_answer(text) 方法"
        )
    if inspect.iscoroutinefunction(draft):
        return await draft(text)
    return await asyncio.to_thread(draft, text)


def _qa_lock(request):
    return request.app.get(_QA_LOCK) or _FALLBACK_LOCK


async def _question_of(pack, qid):
    return await asyncio.to_thread(qa.require_question, pack, qid)


# ── 观众接口 ─────────────────────────────────────────────────────────────

async def submit(request):
    """POST /api/event/qa/submit（无鉴权，按 IP 限流）。"""
    try:
        params = await _json_object(request)
        pack = _pack_id(params.get("pack"))
        name = params.get("name", "")
        if name is None:
            name = ""
        if not isinstance(name, str):
            raise qa.QAError("姓名必须是文本")
        text = params.get("question")
        if text is None:
            text = params.get("text")
        if not isinstance(text, str):
            raise qa.QAError("question 必须是文本")

        pack_obj = await _load_pack(pack)
        qa_cfg = pack_obj.get("qa")
        if isinstance(qa_cfg, dict) and qa_cfg.get("collect") is False:
            raise qa.QAError("本场未开放观众提问")
        if not _rate_allow(_client_ip(request)):
            raise qa.QAError(
                f"提交过于频繁，每个 IP {int(RATE_LIMIT_WINDOW)} 秒最多 "
                f"{RATE_LIMIT_MAX} 条，请稍后再试"
            )

        async with _qa_lock(request):
            question, count = await asyncio.to_thread(
                qa.add_question, pack, text, name, "audience"
            )
        return _json(
            {"id": question["id"], "status": question["status"], "count": count}
        )
    except Exception as exc:
        return _translate(exc, "qa submit")


# ── 操作者接口 ───────────────────────────────────────────────────────────

async def list_questions(request):
    """GET /api/event/qa/list?pack=&status=（pending 优先/新到旧）。"""
    if not _authorized(request):
        return _unauthorized()
    try:
        pack = _pack_id(request.query.get("pack"))
        status = (request.query.get("status") or "").strip()
        if status in ("", "all", "全部"):
            status = None
        if status is not None and status not in qa.STATUSES:
            raise qa.QAError(
                f"status 必须是 {', '.join(qa.STATUSES)} 之一"
            )
        await _load_pack(pack)
        questions, warnings = await asyncio.to_thread(
            qa.load_questions, pack, status
        )
        body = {"pack": pack, "questions": questions, "count": len(questions)}
        if status is not None:
            body["status"] = status
        if warnings:
            body["warning"] = "；".join(warnings)
        return _json(body)
    except Exception as exc:
        return _translate(exc, "qa list")


async def moderate(request):
    """POST /api/event/qa/moderate {pack,id,action}。"""
    if not _authorized(request):
        return _unauthorized()
    try:
        params = await _json_object(request)
        pack = _pack_id(params.get("pack"))
        qid = params.get("id")
        if not isinstance(qid, str) or not qid.strip():
            raise qa.QAError("id is required")
        action = params.get("action")
        if not isinstance(action, str) or action.strip() not in (
            "approve", "reject", "reset"
        ):
            raise qa.QAError("action 必须是 approve、reject 或 reset")
        await _load_pack(pack)
        async with _qa_lock(request):
            question = await asyncio.to_thread(
                qa.moderate, pack, qid.strip(), action.strip()
            )
        return _json(
            {"id": question["id"], "status": question["status"],
             "question": question}
        )
    except Exception as exc:
        return _translate(exc, "qa moderate")


async def draft(request):
    """POST /api/event/qa/draft {pack,id}：生成草稿，不播报、不改状态。"""
    if not _authorized(request):
        return _unauthorized()
    try:
        params = await _json_object(request)
        pack = _pack_id(params.get("pack"))
        qid = params.get("id")
        if not isinstance(qid, str) or not qid.strip():
            raise qa.QAError("id is required")
        loaded_pack = await _load_pack(pack)
        question = await _question_of(pack, qid.strip())
        if question["status"] == "rejected":
            raise qa.QAError("已拒绝的问题不能生成回答，请先重置")
        brain = _brain_for_operator()
        assert_pack_scope(_current_runner(), loaded_pack)
        result = await _call_draft(brain, question["text"])
        text, citations = _draft_text(result)
        async with _qa_lock(request):
            saved = await asyncio.to_thread(
                qa.save_draft, pack, question["id"], text, citations
            )
        return _json(
            {
                "id": saved["id"],
                "text": saved["answer"],
                "citations": saved["citations"],
                "status": saved["status"],
            }
        )
    except Exception as exc:
        return _translate(exc, "qa draft")


async def speak(request):
    """POST /api/event/qa/speak {pack,id,text?}：播报并标记已回答。"""
    if not _authorized(request):
        return _unauthorized()
    try:
        params = await _json_object(request)
        pack = _pack_id(params.get("pack"))
        qid = params.get("id")
        if not isinstance(qid, str) or not qid.strip():
            raise qa.QAError("id is required")
        loaded_pack = await _load_pack(pack)
        question = await _question_of(pack, qid.strip())

        override = params.get("text")
        if override is not None and not isinstance(override, str):
            raise qa.QAError("text 必须是文本")
        text = (override or "").strip()
        if not text:
            text = str(question.get("answer") or "").strip()
        if not text:
            raise qa.QAError("该问题还没有回答草稿，请先生成回答或传入 text")
        if len(text) > qa.MAX_ANSWER_CHARS:
            raise qa.QAError(f"播报文本最多 {qa.MAX_ANSWER_CHARS} 字")

        brain = _brain_for_operator()
        assert_pack_scope(_current_runner(), loaded_pack)
        # The say worker drops non-manual lines while muted; marking a question
        # answered without audio would be worse than asking the operator to
        # unmute first.
        if getattr(brain, "_muted", False) or bool(getattr(brain, "muted", False)):
            raise qa.QAError("主持已静音，请先在控制台恢复声音再播报")
        citations = question.get("citations") or []
        async with _qa_lock(request):
            degraded, message = await _call_speak(brain, text, citations)
            saved = await asyncio.to_thread(
                qa.save_answer, pack, question["id"], text, citations
            )
        body = {
            "spoken": True,
            "id": saved["id"],
            "status": saved["status"],
            "degraded": degraded,
            "question": saved,
        }
        if message:
            body["message"] = message
        return _json(body)
    except Exception as exc:
        return _translate(exc, "qa speak")


async def export(request):
    """GET /api/event/qa/export?pack=：Markdown 附件。"""
    if not _authorized(request):
        return _unauthorized()
    try:
        pack = _pack_id(request.query.get("pack"))
        pack_obj = await _load_pack(pack)
        markdown = await asyncio.to_thread(
            qa.export_markdown,
            pack,
            {
                "title": pack_obj.get("title"),
                "subtitle": pack_obj.get("subtitle"),
                "date": pack_obj.get("date"),
                "venue": pack_obj.get("venue"),
            },
        )
        return web.Response(
            text=markdown,
            content_type="text/markdown",
            charset="utf-8",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="{pack}-qa.md"',
            },
        )
    except Exception as exc:
        return _translate(exc, "qa export")


async def status(request):
    """GET /api/event/qa/status?pack=：四状态计数 + total。"""
    if not _authorized(request):
        return _unauthorized()
    try:
        pack = _pack_id(request.query.get("pack"))
        await _load_pack(pack)
        counts = await asyncio.to_thread(qa.status_counts, pack)
        return _json(dict(counts))
    except Exception as exc:
        return _translate(exc, "qa status")


def setup_qa_routes(app):
    """注册 /api/event/qa/*（只注册路由，不启动任何媒体链路）。"""
    app[_QA_LOCK] = asyncio.Lock()
    app.router.add_post("/api/event/qa/submit", submit)
    app.router.add_get("/api/event/qa/list", list_questions)
    app.router.add_post("/api/event/qa/moderate", moderate)
    app.router.add_post("/api/event/qa/draft", draft)
    app.router.add_post("/api/event/qa/speak", speak)
    app.router.add_get("/api/event/qa/export", export)
    app.router.add_get("/api/event/qa/status", status)
    logger.info("[EVENT-QA] Q&A routes enabled at /api/event/qa/*")
