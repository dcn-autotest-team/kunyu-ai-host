"""HTTP control API for the meeting host runner."""
import asyncio
import json
import os
import time
from pathlib import Path

from aiohttp import web

from host.runner import devices, runner, latest_minutes_path, MINUTES_DIR
from server.session_manager import session_manager
from utils.logger import logger

TMP_DIR = Path(os.getenv("HOST_TMP_DIR", "meeting_host/tmp"))
LIVE_STATES = ("discussing", "closing")


async def _cleanup_old_session(request, sessionid):
    """会议已迁移到新 WebRTC 会话后，关掉旧连接、回收旧数字人会话。"""
    if not sessionid:
        return
    rtc = request.app.get("rtc_manager")
    if rtc is not None:
        await rtc.close_session(sessionid)
    session_manager.remove_session(sessionid)


async def start(request):
    try:
        params = await request.json()
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    brain = runner.brain
    old = brain.sessionid if brain else None
    was_live = bool(brain and brain.state in LIVE_STATES)
    try:
        status = await asyncio.to_thread(
            runner.start,
            params.get("sessionid"),
            params.get("agenda"),
            params.get("mode") or "loopback",
            params.get("wav_path"),
            params.get("device"),
            params.get("meeting_id"),
        )
    except ValueError as e:
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    except Exception as e:
        logger.exception("[HOST] start failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)
    if was_live and old and status.get("sessionid") and status["sessionid"] != old:
        await _cleanup_old_session(request, old)
    return web.json_response({"code": 0, "data": status})


async def rebind(request):
    """页面刷新/重连后：把进行中的会议绑到新的 WebRTC 会话，保留全部会议状态。"""
    try:
        params = await request.json()
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    sessionid = str(params.get("sessionid") or "").strip()
    old = runner.brain.sessionid if runner.brain else None
    try:
        status = await asyncio.to_thread(runner.rebind, sessionid)
    except ValueError as e:
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    except Exception as e:
        logger.exception("[HOST] rebind failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)
    if old and status.get("sessionid") and status["sessionid"] != old:
        await _cleanup_old_session(request, old)
    return web.json_response({"code": 0, "data": status})


async def stop(request):
    try:
        status = await asyncio.to_thread(runner.stop)
        return web.json_response({"code": 0, "data": status})
    except Exception as e:
        logger.exception("[HOST] stop failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)


async def status(request):
    return web.json_response({"code": 0, "data": runner.status()})


async def speak(request):
    try:
        params = await request.json()
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    if not runner.brain:
        return web.json_response({"code": "invalid", "message": "host is not running"}, status=400)
    text = (params.get("text") or "").strip()
    if not text:
        return web.json_response({"code": "invalid", "message": "text is required"}, status=400)
    await asyncio.to_thread(runner.brain.speak, text, params.get("kind") or "manual", bool(params.get("interrupt")))
    return web.json_response({"code": 0})


async def interrupt(request):
    if not runner.brain:
        return web.json_response({"code": "invalid", "message": "host is not running"}, status=400)
    await asyncio.to_thread(runner.brain.interrupt)
    return web.json_response({"code": 0})


async def list_devices(request):
    return web.json_response({"code": 0, "data": devices()})


async def feed(request):
    """Upload a WAV and start a WAV-mode host run (requires sessionid)."""
    try:
        form = await request.post()
    except Exception as e:
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    file_field = form.get("file")
    sessionid = form.get("sessionid")
    if not file_field or not hasattr(file_field, "file"):
        return web.json_response({"code": "invalid", "message": "file is required"}, status=400)
    if not sessionid:
        return web.json_response({"code": "invalid", "message": "sessionid is required"}, status=400)
    if runner.brain and runner.brain.state in LIVE_STATES:
        return web.json_response({"code": "invalid", "message": "meeting in progress; stop it before a test run"}, status=400)
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    path = TMP_DIR / f"upload_{int(time.time() * 1000)}.wav"
    path.write_bytes(file_field.file.read())
    agenda_raw = form.get("agenda")
    if isinstance(agenda_raw, str) and agenda_raw.strip().startswith("["):
        try:
            agenda_raw = json.loads(agenda_raw)
        except Exception:
            pass
    try:
        status = await asyncio.to_thread(
            runner.start, sessionid, agenda_raw, "wav", str(path), None, form.get("meeting_id"), new_only=True
        )
        return web.json_response({"code": 0, "data": status, "path": str(path)})
    except Exception as e:
        logger.exception("[HOST] feed failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)


async def agenda_update(request):
    """会议进行中动态调整议程；不重建会议、不重启播报。"""
    if not runner.brain:
        return web.json_response({"code": "invalid", "message": "host is not running"}, status=400)
    try:
        params = await request.json()
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    items = params.get("items") or params.get("agenda")
    if not isinstance(items, list) or not items:
        return web.json_response({"code": "invalid", "message": "items is required"}, status=400)
    try:
        status = await asyncio.to_thread(runner.brain.update_agenda, items)
        return web.json_response({"code": 0, "data": status})
    except ValueError as e:
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    except Exception as e:
        logger.exception("[HOST] agenda update failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)


async def minutes_list(request):
    """最近的纪要列表；供页面按时间/文件查找，不依赖内存里的 brain。"""
    try:
        files = sorted(MINUTES_DIR.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:30]
        items = []
        for f in files:
            st = f.stat()
            items.append({
                "file": f.name,
                "mtime": st.st_mtime,
                "time": time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime)),
                "size": st.st_size,
                "latest": False,
            })
        if items:
            items[0]["latest"] = True
        return web.json_response({"code": 0, "data": {"dir": str(MINUTES_DIR), "items": items}})
    except Exception as e:
        logger.exception("[HOST] minutes list failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)


async def minutes(request):
    # 指定文件优先：页面从纪要列表点进来时不再只拿“最新一份”
    file_name = request.query.get("file")
    if file_name:
        if Path(file_name).name != file_name:
            return web.json_response({"code": "invalid", "message": "invalid file"}, status=400)
        path = MINUTES_DIR / file_name
    else:
        path = None
        if runner.brain and runner.brain.minutes_path:
            path = Path(runner.brain.minutes_path)
        if not path or not path.exists():
            # 服务重启后 brain 已清空：回退到最近一份纪要，页面链接仍可用
            latest = latest_minutes_path()
            path = Path(latest) if latest else None
    if not path or not path.exists():
        return web.json_response({"code": "invalid", "message": "minutes not ready"}, status=404)
    return web.Response(text=path.read_text(encoding="utf-8"), content_type="text/markdown")


def setup_host_routes(app):
    app.router.add_post("/api/host/start", start)
    app.router.add_post("/api/host/stop", stop)
    app.router.add_get("/api/host/status", status)
    app.router.add_post("/api/host/rebind", rebind)
    app.router.add_post("/api/host/speak", speak)
    app.router.add_post("/api/host/interrupt", interrupt)
    app.router.add_post("/api/host/agenda", agenda_update)
    app.router.add_get("/api/host/devices", list_devices)
    app.router.add_post("/api/host/feed", feed)
    app.router.add_get("/api/host/minutes/list", minutes_list)
    app.router.add_get("/api/host/minutes", minutes)
