"""会议模板 API（#338）：GET 列表 / POST 保存 / GET 单份 / PUT 覆盖 / DELETE 删除。

鉴权不另起一套：``/api/`` 本来就在 ``server/auth_middleware.py`` 的受保护前缀内，
这里再按同一规则做一次路由级兜底（配置了控制令牌时，令牌可从
``X-Control-Token``、``?token=`` 或服务端回写的会话 cookie 来；未配置时保持
150 内网演示的 no-op 行为）。模板目录绝不加入 ``PUBLIC_PREFIXES``，公网 relay
不会匿名读。
"""
from __future__ import annotations

import asyncio
import hmac
import json

from aiohttp import web
from server.auth_middleware import _env_token, _request_token
from server import template_store
from utils.logger import logger

MAX_BODY_BYTES = template_store.MAX_BYTES


class _BadPayload(Exception):
    """请求体不合格，路由层统一回 400 invalid。"""


async def _read_payload(request: web.Request) -> dict:
    declared = request.content_length
    if declared is not None and declared > MAX_BODY_BYTES:
        raise _BadPayload(f"整份模板 JSON 最多 {MAX_BODY_BYTES} 字节。")
    raw = await request.content.read(MAX_BODY_BYTES + 1)
    if len(raw) > MAX_BODY_BYTES:
        raise _BadPayload(f"整份模板 JSON 最多 {MAX_BODY_BYTES} 字节。")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise _BadPayload("请求体必须是合法 JSON。") from None


def _no_store(payload, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


def _ok(data) -> web.Response:
    return _no_store({"code": 0, "data": data})


def _error(code: str, message: str, status: int) -> web.Response:
    return _no_store({"code": code, "message": message}, status)


def _authorized(request: web.Request) -> bool:
    """与 auth_middleware 相同的令牌来源与比较方式；未配置令牌时放行。"""
    configured = _env_token()
    if not configured:
        return True
    provided = _request_token(request)
    return bool(provided) and hmac.compare_digest(str(provided), configured)


def _unauthorized() -> web.Response:
    return _error("unauthorized", "缺少或错误的控制令牌（X-Control-Token / ?token=）", 401)


@web.middleware
async def template_id_guard(request: web.Request, handler):
    """请求到达路由前先看原始路径：``..``/编码斜杠这类非法 id 一律 400。

    aiohttp/yarl 可能在路由前把 ``/api/templates/..`` 规整成别的路径；只看
    ``request.path`` 会漏掉。这里用 ``raw_path``（未解码）先做严格 uuid4 校验。
    """
    prefix = "/api/templates/"
    raw = request.raw_path.split("?", 1)[0]
    if raw.startswith(prefix):
        from urllib.parse import unquote
        template_id = unquote(raw[len(prefix):])
        if not template_store.valid_template_id(template_id):
            return _error("invalid", "模板编号不合法。", 400)
    return await handler(request)


def setup_template_routes(app: web.Application, store: template_store.TemplateStore | None = None) -> None:
    store = store or template_store.TemplateStore()
    app.middlewares.append(template_id_guard)

    async def list_templates(request: web.Request) -> web.Response:
        if not _authorized(request):
            return _unauthorized()
        try:
            items = await asyncio.to_thread(store.list)
        except OSError:
            logger.warning("[TEMPLATE] list failed", exc_info=True)
            return _error("internal", "模板列表读取失败", 500)
        return _ok({"templates": items, "count": len(items)})

    async def create_template(request: web.Request) -> web.Response:
        if not _authorized(request):
            return _unauthorized()
        try:
            payload = await _read_payload(request)
        except _BadPayload as exc:
            return _error("invalid", str(exc), 400)
        try:
            record = await asyncio.to_thread(store.create, payload)
        except template_store.TemplateInvalid as exc:
            return _error("invalid", str(exc), 400)
        except OSError:
            logger.warning("[TEMPLATE] create failed", exc_info=True)
            return _error("internal", "模板保存失败", 500)
        logger.info("[TEMPLATE] saved id=%s items=%s",
                    record["id"], len(record["agenda"]))
        return _ok(record)

    async def replace_template(request: web.Request) -> web.Response:
        if not _authorized(request):
            return _unauthorized()
        template_id = request.match_info.get("template_id", "")
        try:
            payload = await _read_payload(request)
        except _BadPayload as exc:
            return _error("invalid", str(exc), 400)
        try:
            record = await asyncio.to_thread(store.replace, template_id, payload)
        except template_store.TemplateInvalid as exc:
            return _error("invalid", str(exc), 400)
        except template_store.TemplateNotFound:
            return _error("not_found", "模板不存在", 404)
        except template_store.TemplateCorrupt:
            logger.warning("[TEMPLATE] corrupt id=%r", template_id)
            return _error("internal", "模板记录损坏，无法覆盖", 500)
        except OSError:
            logger.warning("[TEMPLATE] replace failed", exc_info=True)
            return _error("internal", "模板保存失败", 500)
        logger.info("[TEMPLATE] replaced id=%s items=%s",
                    template_id, len(record["agenda"]))
        return _ok(record)

    async def delete_template(request: web.Request) -> web.Response:
        if not _authorized(request):
            return _unauthorized()
        template_id = request.match_info.get("template_id", "")
        try:
            await asyncio.to_thread(store.delete, template_id)
        except template_store.TemplateInvalid as exc:
            return _error("invalid", str(exc), 400)
        except template_store.TemplateNotFound:
            return _error("not_found", "模板不存在", 404)
        except template_store.TemplateCorrupt:
            logger.warning("[TEMPLATE] delete failed id=%r", template_id)
            return _error("internal", "模板删除失败", 500)
        logger.info("[TEMPLATE] deleted id=%s", template_id)
        return _ok({"id": template_id, "deleted": True})

    async def get_template(request: web.Request) -> web.Response:
        if not _authorized(request):
            return _unauthorized()
        template_id = request.match_info.get("template_id", "")
        try:
            record = await asyncio.to_thread(store.get, template_id)
        except template_store.TemplateInvalid as exc:
            return _error("invalid", str(exc), 400)
        except template_store.TemplateNotFound:
            return _error("not_found", "模板不存在", 404)
        except template_store.TemplateCorrupt:
            logger.warning("[TEMPLATE] corrupt id=%r", template_id)
            return _error("internal", "模板记录损坏，无法读取", 500)
        except OSError:
            logger.warning("[TEMPLATE] get failed", exc_info=True)
            return _error("internal", "模板读取失败", 500)
        return _ok(record)

    app.router.add_get("/api/templates", list_templates)
    app.router.add_post("/api/templates", create_template)
    app.router.add_get("/api/templates/{template_id}", get_template)
    app.router.add_put("/api/templates/{template_id}", replace_template)
    app.router.add_delete("/api/templates/{template_id}", delete_template)
