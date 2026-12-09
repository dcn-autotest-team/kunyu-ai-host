"""节目设置 API。

``GET  /api/programme`` 读当前节目音色（舞台/编导台都可读）。
``POST /api/programme`` 写音色；控制令牌与 Show Control 共用
``KUNYU_CONTROL_TOKEN`` / ``EVENT_CONTROL_TOKEN``（未配置时放行，和现网一致）。

形象不在这里写：切换仍走 ``/api/avatar/activate``（会做会议门禁、备份与回滚），
编导台只是把入口从舞台页搬过来。
"""
from __future__ import annotations

import asyncio
import hmac
import os

import aiohttp
from aiohttp import web

from server import programme_state
from utils.logger import logger


def _control_token() -> str:
    return (os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or "").strip()


def _authorized(request: web.Request) -> bool:
    token = _control_token()
    if not token:
        return True
    return hmac.compare_digest(str(request.headers.get("X-Control-Token", "")), token)


def _json(payload, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


async def get_programme(request: web.Request) -> web.Response:
    data = await asyncio.to_thread(programme_state.load)
    opt = request.app.get("opt")
    data["default_voice"] = str(getattr(opt, "REF_FILE", "") or "")
    return _json({"code": 0, "data": data})


async def _known_voices(request: web.Request) -> list[str] | None:
    """Read the 8002 voice library; ``None`` means "cannot tell, do not block".

    Saving a voice that is not registered only fails later, when the stage
    session starts, so reject obvious typos while keeping the desk usable when
    TTS is temporarily unreachable.
    """
    opt = request.app.get("opt")
    base = str(getattr(opt, "TTS_SERVER", "") or os.getenv("TTS_SERVER", "")).rstrip("/")
    if not base:
        return None
    try:
        timeout = aiohttp.ClientTimeout(total=3)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{base}/v1/audio/voices") as resp:
                if resp.status != 200:
                    return None
                payload = await resp.json(content_type=None)
    except Exception as exc:  # noqa: BLE001 - 音色库不可达时不阻塞保存
        logger.warning("[PROGRAMME] voice check skipped: %s", exc)
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("voices"), list):
        return None
    names = [str(name).strip() for name in payload["voices"] if str(name).strip()]
    return names or None


async def set_programme(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _json({"code": "unauthorized", "message": "invalid control token"}, 401)
    try:
        body = await request.json()
    except Exception:
        return _json({"code": "invalid", "message": "invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"code": "invalid", "message": "expected a JSON object"}, 400)
    voice = str(body.get("voice") or "").strip()
    if len(voice) > programme_state.MAX_VOICE_LEN:
        return _json({"code": "invalid", "message": "voice name too long"}, 400)
    if voice:
        known = await _known_voices(request)
        if known is not None and voice not in known:
            return _json({
                "code": "unknown_voice",
                "message": f"音色 {voice} 不在 8002 音色库；请重新选择，或先运行 seed-voices",
                "data": {"voices": known},
            }, 400)
    actor = str(body.get("actor") or "").strip()[:programme_state.MAX_ACTOR_LEN]
    try:
        data = await asyncio.to_thread(programme_state.save, voice, actor)
    except Exception as exc:  # noqa: BLE001 - 磁盘满/只读目录
        logger.warning("[PROGRAMME] save failed: %s", exc)
        return _json({"code": "error", "message": "节目设置写入失败"}, 500)
    return _json({"code": 0, "data": data})


def setup_programme_routes(app: web.Application) -> None:
    app.router.add_get("/api/programme", get_programme)
    app.router.add_post("/api/programme", set_programme)
