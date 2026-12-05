"""大会事件包 HTTP API（/api/event/*）。

注册方式见 event_host/INTEGRATION.md；本模块不修改任何核心文件。
所有写接口在 EVENT_CONTROL_TOKEN 非空时要求 X-Event-Token 完全匹配。
control 动作用 asyncio.Lock 串行化，避免现场双击导致连跳两项。
"""
from __future__ import annotations

import asyncio
import hmac
import os

from aiohttp import web

from event_host import control, store
from event_host.schema import PackValidationError, validate_pack
from utils.logger import logger

_CONTROL_LOCK = web.AppKey("event_control_lock", asyncio.Lock)


def _ok(data=None, message=None):
    body = {"code": 0, "data": data}
    if message:
        # 降级/跳过说明同时放 data.message 和顶层 message，兼容两种读取习惯
        body["message"] = message
    return web.json_response(body, headers={"Cache-Control": "no-store"})


def _invalid(message, status=400):
    return web.json_response(
        {"code": "invalid", "message": str(message)},
        status=status,
        headers={"Cache-Control": "no-store"},
    )


def _not_found(message="event pack not found"):
    return web.json_response(
        {"code": "not_found", "message": str(message)},
        status=404,
        headers={"Cache-Control": "no-store"},
    )


def _internal(message):
    return web.json_response(
        {"code": "internal", "message": str(message)},
        status=500,
        headers={"Cache-Control": "no-store"},
    )


def _authorized(request):
    token = os.getenv("EVENT_CONTROL_TOKEN", "")
    if not token:
        # 与现有系统一致：未设置 token 时保持内网无鉴权
        return True
    provided = request.headers.get("X-Event-Token", "")
    return hmac.compare_digest(str(provided), token)


def _unauthorized():
    return web.json_response(
        {"code": "unauthorized", "message": "invalid X-Event-Token"},
        status=401,
        headers={"Cache-Control": "no-store"},
    )


async def _json_object(request):
    try:
        params = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception as exc:
        raise control.ControlError("invalid JSON") from exc
    if not isinstance(params, dict):
        raise control.ControlError("expected a JSON object")
    return params


def _current_runner():
    """每次请求重新读 host.runner.runner，测试可直接 patch 模块属性。"""
    try:
        from host import runner as host_runner
        return host_runner.runner
    except Exception as exc:
        logger.warning("[EVENT] runner unavailable: %s", exc)
        return None


def _translate(exc, where):
    if isinstance(exc, store.PackNotFound):
        return _not_found(str(exc))
    if isinstance(
        exc,
        (store.PackConflict, PackValidationError, control.ControlError, ValueError),
    ):
        return _invalid(str(exc))
    logger.exception("[EVENT] %s failed:", where)
    return _internal(str(exc))


async def list_packs(request):
    try:
        items = await asyncio.to_thread(store.list_packs)
    except Exception as exc:
        return _translate(exc, "list packs")
    return _ok({"items": items})


async def get_pack(request):
    name = request.query.get("name")
    if not name:
        return _invalid("name is required")
    try:
        pack = await asyncio.to_thread(store.load_pack, name)
    except Exception as exc:
        return _translate(exc, "get pack")
    return _ok(pack)


async def save_pack(request):
    if not _authorized(request):
        return _unauthorized()
    try:
        params = await _json_object(request)
    except ValueError as exc:
        return _invalid(str(exc))
    pack = params.get("pack")
    if not isinstance(pack, dict):
        return _invalid("pack is required")
    try:
        meta = await asyncio.to_thread(store.save_pack, pack)
    except Exception as exc:
        return _translate(exc, "save pack")
    return _ok({"saved": True, "id": meta["id"], "pack": meta})


async def duplicate_pack(request):
    if not _authorized(request):
        return _unauthorized()
    try:
        params = await _json_object(request)
    except ValueError as exc:
        return _invalid(str(exc))
    source = params.get("from")
    target = params.get("to")
    if not isinstance(source, str) or not source:
        return _invalid("from is required")
    if not isinstance(target, str) or not target:
        return _invalid("to is required")
    try:
        meta = await asyncio.to_thread(store.duplicate_pack, source, target)
    except Exception as exc:
        return _translate(exc, "duplicate pack")
    return _ok({"duplicated": True, "id": meta["id"], "pack": meta})


async def delete_pack(request):
    if not _authorized(request):
        return _unauthorized()
    name = request.query.get("name")
    if not name:
        return _invalid("name is required")
    try:
        deleted = await asyncio.to_thread(store.delete_pack, name)
    except Exception as exc:
        return _translate(exc, "delete pack")
    if not deleted:
        return _not_found(f"event pack not found: {name}")
    return _ok({"deleted": True, "id": name})


async def delete_pack_post(request):
    """兼容前端 POST {"name": "..."} 的删除写法；正式契约仍是 DELETE。"""
    if not _authorized(request):
        return _unauthorized()
    try:
        params = await _json_object(request)
    except ValueError as exc:
        return _invalid(str(exc))
    name = params.get("name")
    if not isinstance(name, str) or not name:
        return _invalid("name is required")
    try:
        deleted = await asyncio.to_thread(store.delete_pack, name)
    except Exception as exc:
        return _translate(exc, "delete pack")
    if not deleted:
        return _not_found(f"event pack not found: {name}")
    return _ok({"deleted": True, "id": name})


async def event_state(request):
    name = request.query.get("name")
    if not name:
        return _invalid("name is required")
    try:
        pack = await asyncio.to_thread(store.load_pack, name)
    except Exception as exc:
        return _translate(exc, "event state pack")
    runner = _current_runner()
    try:
        live = await asyncio.to_thread(control.live_state, runner, pack)
    except Exception as exc:
        return _translate(exc, "event state live")
    return _ok({"pack": pack, "live": live})


async def _resolve_control_pack(action, params, request):
    """apply_pack 与 speak_script(index) 需要的 pack。

    pack 来源优先级：body.pack 是完整对象 -> 用它；否则 body.name、
    body.pack（字符串 id）、query name 作为事件包 id 读取。
    console.html 会始终带 {"pack": "<id>"}，这里一并兼容。
    """
    body_pack = params.get("pack")
    name = params.get("name") or request.query.get("name")
    pack_ref = None
    if isinstance(name, str) and name.strip():
        pack_ref = name.strip()
    elif isinstance(body_pack, str) and body_pack.strip():
        pack_ref = body_pack.strip()

    if action == "apply_pack":
        if isinstance(body_pack, dict):
            return validate_pack(body_pack)
        if pack_ref:
            return await asyncio.to_thread(store.load_pack, pack_ref)
        raise control.ControlError("apply_pack requires pack or name")

    if action == "speak_script":
        text = params.get("text")
        has_text = isinstance(text, str) and bool(text.strip())
        if not has_text and params.get("index") is not None:
            if isinstance(body_pack, dict):
                return validate_pack(body_pack)
            if pack_ref:
                return await asyncio.to_thread(store.load_pack, pack_ref)
            raise control.ControlError(
                "pack name is required when speak_script uses index"
            )
    return None


async def _requested_pack(params, request):
    """Load the pack named in the request, even for actions that do not need one.

    This is used only to bind the request to the running meeting before any
    mutation. A body pack object wins over a name/id, matching the existing
    control API. Legacy requests without a pack remain valid.
    """
    body_pack = params.get("pack")
    if isinstance(body_pack, dict):
        return validate_pack(body_pack)
    name = params.get("name") or request.query.get("name")
    pack_ref = name.strip() if isinstance(name, str) and name.strip() else None
    if isinstance(body_pack, str) and body_pack.strip():
        pack_ref = body_pack.strip()
    if not pack_ref:
        return None
    return await asyncio.to_thread(store.load_pack, pack_ref)


async def event_control(request):
    if not _authorized(request):
        return _unauthorized()
    try:
        params = await _json_object(request)
    except ValueError as exc:
        return _invalid(str(exc))
    action = str(params.get("action") or "").strip()
    if not action:
        return _invalid("action is required")

    try:
        pack = await _resolve_control_pack(action, params, request)
        requested = pack if pack is not None else await _requested_pack(params, request)
    except Exception as exc:
        return _translate(exc, "control pack")

    runner = _current_runner()
    # 双击竞态：同一时刻只执行一个控制动作
    async with request.app[_CONTROL_LOCK]:
        try:
            control.assert_pack_scope(runner, requested)
            result = await asyncio.to_thread(
                control.apply_action, action, params, runner, requested
            )
        except Exception as exc:
            return _translate(exc, f"control {action}")
    return _ok(result, message=result.get("message") if isinstance(result, dict) else None)


async def event_health(request):
    try:
        data = await control.health()
    except Exception as exc:
        # 健康检查本身绝不能让接口 500
        logger.exception("[EVENT] health failed:")
        data = {
            "ok": False,
            "checks": [
                {
                    "name": name,
                    "ok": False,
                    "ms": 0,
                    "detail": f"{type(exc).__name__}: {str(exc)[:160]}",
                }
                for name, _env, _default in control.HEALTH_TARGETS
            ],
        }
    return _ok(data)


def setup_event_routes(app):
    """注册 /api/event/*；调用位置与静态目录挂载见 INTEGRATION.md。"""
    app[_CONTROL_LOCK] = asyncio.Lock()
    app.router.add_get("/api/event/packs", list_packs)
    app.router.add_get("/api/event/pack", get_pack)
    app.router.add_post("/api/event/pack", save_pack)
    app.router.add_post("/api/event/pack/duplicate", duplicate_pack)
    app.router.add_delete("/api/event/pack", delete_pack)
    # 兼容 event_host/web/editor.html 的 POST 删除写法
    app.router.add_post("/api/event/pack/delete", delete_pack_post)
    app.router.add_get("/api/event/state", event_state)
    app.router.add_post("/api/event/control", event_control)
    app.router.add_get("/api/event/health", event_health)
    logger.info("[EVENT] event pack routes enabled at /api/event/*")
