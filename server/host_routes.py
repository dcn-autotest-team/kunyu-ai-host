"""HTTP control API for the meeting host runner."""
import asyncio
import json
import os
import time
from pathlib import Path

from aiohttp import web

from host.runner import devices, runner
from utils.logger import logger

TMP_DIR = Path(os.getenv("HOST_TMP_DIR", "meeting_host/tmp"))


async def start(request):
    try:
        params = await request.json()
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    try:
        status = await asyncio.to_thread(
            runner.start,
            params.get("sessionid"),
            params.get("agenda"),
            params.get("mode") or "loopback",
            params.get("wav_path"),
            params.get("device"),
        )
        return web.json_response({"code": 0, "data": status})
    except ValueError as e:
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    except Exception as e:
        logger.exception("[HOST] start failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)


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
            runner.start, sessionid, agenda_raw, "wav", str(path), None
        )
        return web.json_response({"code": 0, "data": status, "path": str(path)})
    except Exception as e:
        logger.exception("[HOST] feed failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)


async def minutes(request):
    if not runner.brain or not runner.brain.minutes_path:
        return web.json_response({"code": "invalid", "message": "minutes not ready"}, status=404)
    path = Path(runner.brain.minutes_path)
    if not path.exists():
        return web.json_response({"code": "invalid", "message": "minutes file missing"}, status=404)
    return web.Response(text=path.read_text(encoding="utf-8"), content_type="text/markdown")


def setup_host_routes(app):
    app.router.add_post("/api/host/start", start)
    app.router.add_post("/api/host/stop", stop)
    app.router.add_get("/api/host/status", status)
    app.router.add_post("/api/host/speak", speak)
    app.router.add_post("/api/host/interrupt", interrupt)
    app.router.add_get("/api/host/devices", list_devices)
    app.router.add_post("/api/host/feed", feed)
    app.router.add_get("/api/host/minutes", minutes)
