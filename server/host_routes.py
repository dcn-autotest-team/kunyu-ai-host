"""HTTP control API for the meeting host runner."""
import asyncio
import json
import os
import time
import uuid
from datetime import datetime
from functools import wraps
from pathlib import Path

from aiohttp import web

from host.runner import devices, runner, latest_minutes_path, MINUTES_DIR, LIVE_STATES
from host.minutes.store import list_meetings, lookup_markdown, meeting_db_path
from server.session_manager import session_manager
from utils.logger import logger

TMP_DIR = Path(os.getenv("HOST_TMP_DIR", "meeting_host/tmp"))
_lifecycle_lock = web.AppKey("host_lifecycle_lock", asyncio.Lock)


def _serialize_lifecycle(handler):
    @wraps(handler)
    async def serialized(request):
        async with request.app[_lifecycle_lock]:
            return await handler(request)
    return serialized


async def _json_object(request):
    params = await request.json()
    if not isinstance(params, dict):
        raise ValueError("expected a JSON object")
    return params


async def _cleanup_old_session(request, sessionid):
    """会议已迁移到新 WebRTC 会话后，关掉旧连接、回收旧数字人会话。"""
    if not sessionid:
        return
    rtc = request.app.get("rtc_manager")
    if rtc is not None:
        await rtc.close_session(sessionid)
    else:
        session_manager.remove_session(sessionid)


@_serialize_lifecycle
async def start(request):
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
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
            capture=params.get("capture") or "server",
        )
    except ValueError as e:
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    except Exception as e:
        logger.exception("[HOST] start failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)
    if was_live and old and status.get("sessionid") and status["sessionid"] != old:
        await _cleanup_old_session(request, old)
    return web.json_response({"code": 0, "data": status})


@_serialize_lifecycle
async def rebind(request):
    """页面刷新/重连后：把进行中的会议绑到新的 WebRTC 会话，保留全部会议状态。"""
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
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


@_serialize_lifecycle
async def stop(request):
    try:
        status = await asyncio.to_thread(runner.stop)
        return web.json_response({"code": 0, "data": status})
    except Exception as e:
        logger.exception("[HOST] stop failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)


async def status(request):
    return web.json_response(
        {"code": 0, "data": await asyncio.to_thread(runner.status)},
        headers={"Cache-Control": "no-store"},
    )


async def speak(request):
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    brain = runner.brain
    if not brain or brain.state not in LIVE_STATES:
        return web.json_response({"code": "invalid", "message": "host is not running"}, status=400)
    text = params.get("text")
    if not isinstance(text, str) or not text.strip():
        return web.json_response({"code": "invalid", "message": "text is required"}, status=400)
    await asyncio.to_thread(brain.speak, text.strip(), params.get("kind") or "manual",
                            bool(params.get("interrupt")))
    return web.json_response({"code": 0})


async def interrupt(request):
    if not runner.brain:
        return web.json_response({"code": "invalid", "message": "host is not running"}, status=400)
    await asyncio.to_thread(runner.brain.interrupt)
    return web.json_response({"code": 0})


async def list_devices(request):
    data = await asyncio.to_thread(devices)
    # 150 等无声卡机器：服务端没设备，前端改用浏览器 enumerateDevices()
    return web.json_response({"code": 0, "data": data,
                              "server_capture": bool(data),
                              "capture": runner.capture})


# 浏览器采集上行：同一时间只允许一个页面推音频
_audio_ws_owner = {"ws": None}


async def audio_ws(request):
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    if runner.capture != "browser":
        await ws.send_json({"code": -1, "msg": "当前会议不是浏览器采集模式"})
        await ws.close()
        return ws
    if not runner.brain or runner.brain.state not in LIVE_STATES:
        await ws.send_json({"code": -1, "msg": "会议未开始"})
        await ws.close()
        return ws
    prev = _audio_ws_owner.get("ws")
    if prev is not None and prev is not ws:
        try:
            await prev.close(code=4001, message=b"another capture client took over")
        except Exception:
            pass
    _audio_ws_owner["ws"] = ws
    logger.info("[HOST] browser audio capture connected")
    try:
        async for msg in ws:
            if msg.type == web.WSMsgType.BINARY:
                pcm = msg.data
                if isinstance(pcm, (bytes, bytearray)):
                    await asyncio.to_thread(runner.feed_pcm, bytes(pcm))
            elif msg.type == web.WSMsgType.TEXT:
                if msg.data == "stop":
                    break
    finally:
        if _audio_ws_owner.get("ws") is ws:
            _audio_ws_owner["ws"] = None
        logger.info("[HOST] browser audio capture disconnected")
    return ws


@_serialize_lifecycle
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
    path = TMP_DIR / f"upload_{uuid.uuid4().hex}.wav"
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
    except ValueError as e:
        path.unlink(missing_ok=True)
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    except Exception as e:
        path.unlink(missing_ok=True)
        logger.exception("[HOST] feed failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)


async def agenda_update(request):
    """会议进行中动态调整议程；不重建会议、不重启播报。"""
    if not runner.brain:
        return web.json_response({"code": "invalid", "message": "host is not running"}, status=400)
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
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


def _minutes_stamp(row):
    """纪要时间：兼容 ISO 串和旧数据里的 Unix 时间戳字符串。"""
    raw = row.get("ended_at") or row.get("started_at") or row.get("updated_at") or ""
    text = str(raw).strip()
    if not text:
        return 0.0
    try:
        if text.replace(".", "", 1).isdigit():
            return float(text)
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError, OSError, OverflowError):
        return 0.0


async def minutes_list(request):
    """最近的会议与纪要：数据来自 SQLite，不依赖内存里的 brain。"""
    try:
        rows = await asyncio.to_thread(list_meetings, 30)
        items = []
        for row in rows:
            ts = _minutes_stamp(row)
            when = datetime.fromtimestamp(ts) if ts else None
            items.append({
                "meeting_id": row["meeting_id"],
                "title": row.get("title") or "",
                "status": row.get("status") or "",
                "file": row.get("md_name") or "",
                "mtime": ts,
                "time": when.strftime("%m-%d %H:%M") if when else "",
                "size": int(row.get("size") or 0),
                "latest": False,
            })
        items.sort(key=lambda item: item["mtime"], reverse=True)
        if items:
            items[0]["latest"] = True
        return web.json_response({"code": 0, "data": {
            "dir": str(meeting_db_path()), "items": items,
        }}, headers={"Cache-Control": "no-store"})
    except Exception as e:
        logger.exception("[HOST] minutes list failed:")
        return web.json_response(
            {"code": "internal", "message": str(e)}, status=500,
            headers={"Cache-Control": "no-store"},
        )


async def minutes(request):
    # 指定文件优先：页面从纪要列表点进来时不再只拿“最新一份”
    file_name = request.query.get("file")
    meeting_id = request.query.get("meeting_id")
    if file_name:
        if (Path(file_name).name != file_name or "\\" in file_name
                or Path(file_name).suffix.lower() != ".md"):
            return web.json_response({"code": "invalid", "message": "invalid file"}, status=400)
    else:
        if runner.brain and runner.brain.meeting_id:
            meeting_id = runner.brain.meeting_id
        if not meeting_id:
            # 服务重启后 brain 已清空：用库里最新一场会
            rows = await asyncio.to_thread(list_meetings, 1)
            if rows:
                meeting_id = rows[0]["meeting_id"]
    try:
        text = await asyncio.to_thread(
            lookup_markdown,
            md_name=file_name or None,
            meeting_id=None if file_name else meeting_id,
        )
    except Exception as exc:
        logger.warning("[HOST] minutes db read failed: %s", exc)
        text = ""
    if text:
        return web.Response(
            text=text, content_type="text/markdown",
            headers={"Cache-Control": "no-store"},
        )
    # 兼容改造前留下的 Markdown 文件
    path = None
    if file_name:
        path = MINUTES_DIR / file_name
        if path.resolve().parent != MINUTES_DIR.resolve():
            return web.json_response({"code": "invalid", "message": "invalid file"}, status=400)
    else:
        latest = latest_minutes_path()
        path = Path(latest) if latest else None
    if not path or not path.exists():
        return web.json_response({"code": "invalid", "message": "minutes not ready"}, status=404)
    try:
        text = await asyncio.to_thread(path.read_text, encoding="utf-8")
    except (FileNotFoundError, IsADirectoryError):
        return web.json_response({"code": "invalid", "message": "minutes not ready"}, status=404)
    return web.Response(
        text=text, content_type="text/markdown",
        headers={"Cache-Control": "no-store"},
    )


def setup_host_routes(app):
    app[_lifecycle_lock] = asyncio.Lock()
    app.router.add_post("/api/host/start", start)
    app.router.add_post("/api/host/stop", stop)
    app.router.add_get("/api/host/status", status)
    app.router.add_post("/api/host/rebind", rebind)
    app.router.add_post("/api/host/speak", speak)
    app.router.add_post("/api/host/interrupt", interrupt)
    app.router.add_post("/api/host/agenda", agenda_update)
    app.router.add_get("/api/host/devices", list_devices)
    app.router.add_get("/api/host/audio", audio_ws)
    app.router.add_post("/api/host/feed", feed)
    app.router.add_get("/api/host/minutes/list", minutes_list)
    app.router.add_get("/api/host/minutes", minutes)
