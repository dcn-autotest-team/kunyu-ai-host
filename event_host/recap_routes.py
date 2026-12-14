"""大会复盘 / 备份台词 / 会前预检只读接口。

路径：
- GET /api/event/recap?pack=<id>       -> text/markdown 复盘简报
- GET /api/event/backup?pack=<id>      -> text/markdown 备份台词
- GET /api/event/preflight?pack=<id>   -> JSON 会前检查汇总

接入方式（本模块不修改 server/routes.py，需要由调用方显式挂载）：
    from event_host.recap_routes import setup_recap_routes
    setup_recap_routes(app)

建议放在 setup_event_routes(app) 之后、app.router.add_static('/', ...) 之前。
未挂载时这些路径返回 404，不影响主应用；本模块也不会启动 WebRTC、
不会调用 /offer、/api/host/start、/api/host/audio。

读接口与现有 /api/event/state、/api/event/health 一致，不鉴权。
所有错误统一 400/404，绝不返回 500。
"""
from __future__ import annotations

import asyncio
import os

import aiohttp
from aiohttp import web

from event_host import control, store
from event_host.recap import (build_backup_script, build_preflight, build_recap,
                              load_minutes_source)
from event_host.schema import PackValidationError
from utils.logger import logger

KB_TIMEOUT_SECONDS = 2.0
KB_STATUS_URL_ENV = "EVENT_KB_STATUS_URL"
KB_STATUS_URL_DEFAULT = "https://127.0.0.1:8010/api/kb/status"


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


def _markdown_response(text, filename):
    return web.Response(
        text=text,
        content_type="text/markdown",
        charset="utf-8",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'inline; filename="{filename}"',
        },
    )


def _pack_name(request):
    """读接口统一用 ?pack=<id>；兼容 ?name=<id>。"""
    for key in ("pack", "name"):
        value = request.query.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


async def _load_pack(name):
    """在线程里读文件，避免阻塞事件循环；异常交给调用方分类。"""
    return await asyncio.to_thread(store.load_pack, name)


def _current_runner():
    """每次请求重新读 host.runner.runner，测试可直接 patch 模块属性。"""
    try:
        from host import runner as host_runner

        return host_runner.runner
    except Exception as exc:
        logger.warning("[EVENT-RECAP] runner unavailable: %s", exc)
        return None


def _live_snapshot(runner=None):
    """runner.status() 快照；失败/无 runner 时返回 None，绝不影响简报生成。"""
    runner = _current_runner() if runner is None else runner
    if runner is None:
        return None
    try:
        status = runner.status()
    except Exception as exc:
        logger.warning("[EVENT-RECAP] runner.status failed: %s", exc)
        return None
    return status if isinstance(status, dict) else None


def kb_status_url():
    """KB 状态地址，可在 150 用 EVENT_KB_STATUS_URL 覆盖。"""
    return os.getenv(KB_STATUS_URL_ENV, "").strip() or KB_STATUS_URL_DEFAULT


async def _fetch_kb_status(meeting_id):
    """GET /api/kb/status?meeting_id=<id>，2 秒超时；异常只返回错误摘要。"""
    url = kb_status_url()
    timeout = aiohttp.ClientTimeout(total=KB_TIMEOUT_SECONDS)
    kwargs = {"ssl": False} if url.lower().startswith("https://") else {}
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, params={"meeting_id": meeting_id}, **kwargs) as resp:
                body = await resp.text()
                if not 200 <= resp.status < 300:
                    return {
                        "available": False,
                        "detail": f"HTTP {resp.status}: {body[:120]}",
                    }
                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    return {
                        "available": False,
                        "detail": f"KB 状态不是合法 JSON：{body[:120]}",
                    }
                return data if isinstance(data, dict) else {
                    "available": False,
                    "detail": "KB 状态返回非对象",
                }
    except Exception as exc:
        return {
            "available": False,
            "detail": f"{type(exc).__name__}: {str(exc)[:160]}",
        }


def _translate_load_error(exc):
    if isinstance(exc, store.PackNotFound):
        return _not_found(str(exc))
    if isinstance(exc, (PackValidationError, ValueError)):
        return _invalid(str(exc))
    # 读接口不允许 500：未知异常按 400 返回，同时记日志
    logger.exception("[EVENT-RECAP] load pack failed:")
    return _invalid(str(exc))


async def event_recap(request):
    name = _pack_name(request)
    if not name:
        return _invalid("pack is required")
    try:
        pack = await _load_pack(name)
    except Exception as exc:
        return _translate_load_error(exc)

    # #237：?meeting=<meeting_id> 时只读取这场会的纪要/转写补进复盘正文；
    # 不传就保持原来的事件包骨架（不同会议的数据不串场）。
    meeting = str(request.query.get("meeting") or "").strip()
    try:
        live = await asyncio.to_thread(_live_snapshot)
        minutes = await asyncio.to_thread(load_minutes_source, meeting, None) if meeting else None
        text = await asyncio.to_thread(build_recap, pack, live, minutes)
    except Exception as exc:
        logger.exception("[EVENT-RECAP] build recap failed:")
        return _invalid(f"生成复盘失败：{exc}")
    return _markdown_response(text, f"recap-{name}.md")


async def event_backup(request):
    name = _pack_name(request)
    if not name:
        return _invalid("pack is required")
    try:
        pack = await _load_pack(name)
    except Exception as exc:
        return _translate_load_error(exc)

    try:
        text = await asyncio.to_thread(build_backup_script, pack)
    except Exception as exc:
        logger.exception("[EVENT-RECAP] build backup failed:")
        return _invalid(f"生成备份台词失败：{exc}")
    return _markdown_response(text, f"backup-{name}.md")


async def event_preflight(request):
    name = _pack_name(request)
    if not name:
        return _invalid("pack is required")
    try:
        pack = await _load_pack(name)
    except Exception as exc:
        return _translate_load_error(exc)

    meeting_id = str(pack.get("meeting_id") or pack.get("id") or "default")
    health, kb = await asyncio.gather(
        control.health(),
        _fetch_kb_status(meeting_id),
        return_exceptions=True,
    )
    if isinstance(health, Exception):
        logger.warning("[EVENT-RECAP] health failed: %s", health)
        health = {"ok": False, "checks": []}
    if isinstance(kb, Exception):
        logger.warning("[EVENT-RECAP] kb status failed: %s", kb)
        kb = {"available": False, "detail": str(kb)[:160]}
    try:
        data = build_preflight(pack, health=health, kb=kb)
    except Exception as exc:
        logger.exception("[EVENT-RECAP] build preflight failed:")
        return _invalid(f"生成会前检查失败：{exc}")
    return web.json_response(
        {"code": 0, "data": data},
        headers={"Cache-Control": "no-store"},
    )


def setup_recap_routes(app):
    """注册复盘 / 备份 / 预检路由；不触碰现有 /api/event/* 注册。"""
    app.router.add_get("/api/event/recap", event_recap)
    app.router.add_get("/api/event/backup", event_backup)
    app.router.add_get("/api/event/preflight", event_preflight)
    logger.info("[EVENT-RECAP] recap/backup/preflight routes enabled")
