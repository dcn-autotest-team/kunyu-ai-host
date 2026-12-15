"""Same-origin access to the local Base engine from the HTTPS voice library."""
import asyncio
import re
from urllib.parse import quote

import aiohttp
from aiohttp import web

BASE = "http://127.0.0.1:8002/v1/audio"
PREFIX = "/api/tts/engine/v1/audio"
VOICE_NAME = re.compile(r"[\w-]{1,48}")


async def _protect(session, name, active):
    if name.casefold() == active.casefold():
        raise web.HTTPConflict(text="当前主持音色不可替换或删除")
    async with session.get(BASE + "/voices", allow_redirects=False) as resp:
        if resp.status != 200:
            raise web.HTTPBadGateway(text="无法核对音色库")
        data = await resp.json()
    if not isinstance(data.get("voices"), list) or not isinstance(data.get("uploaded_voices"), list):
        raise web.HTTPBadGateway(text="无法核对音色库")
    for voice in data["uploaded_voices"]:
        if str(voice.get("name")).casefold() == name.casefold():
            if not str(voice.get("consent")).startswith("consent_v1_"):
                raise web.HTTPConflict(text="受保护的音色不可修改")
            return
    if any(str(v).casefold() == name.casefold() for v in data["voices"]):
        raise web.HTTPConflict(text="内置音色不可修改")


async def _send(session, method, path, **kwargs):
    async with session.request(method, BASE + path, allow_redirects=False, **kwargs) as response:
        if 300 <= response.status < 400:
            raise web.HTTPBadGateway(text="音色服务重定向异常")
        return web.Response(status=response.status, body=await response.read(),
                            content_type=response.content_type, headers={"Cache-Control": "no-store"})


def setup_studio(app, live, profile, write_lock):
    async def studio(request):
        if request.method != "GET":
            if request.headers.get("X-Kunyu-Studio") != "1" or request.headers.get("Sec-Fetch-Site") == "cross-site":
                raise web.HTTPForbidden(text="请使用本站音色管理")
            if live():
                raise web.HTTPConflict(text="会议期间暂停音色管理操作")
            if request.method != "DELETE" and not 0 < (request.content_length or 0) <= 10 * 1024 * 1024:
                raise web.HTTPBadRequest(text="请求大小异常")
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=115)) as session:
                if request.method == "GET":
                    return await _send(session, "GET", "/voices")
                if request.path == PREFIX + "/speech":
                    data = await request.json()
                    if not isinstance(data, dict) or not isinstance(data.get("input"), str) or len(data["input"]) > 6000:
                        raise web.HTTPBadRequest(text="请检查合成文本")
                    allowed = {"input", "voice", "task_type", "language", "speed", "response_format",
                               "instructions", "ref_audio", "ref_text", "x_vector_only_mode"}
                    if set(data) - allowed or data.get("task_type", "Base") != "Base":
                        raise web.HTTPBadRequest(text="本机只支持 Base 合成")
                    if "ref_audio" in data and not re.fullmatch(
                            r"data:audio/[\w.+-]+;base64,[A-Za-z0-9+/=]+", str(data["ref_audio"])):
                        raise web.HTTPBadRequest(text="仅支持内嵌音频样本")
                    return await _send(session, "POST", "/speech", json=data)
                form = None
                if request.method == "DELETE":
                    name = request.match_info["name"]
                else:
                    fields = await request.post()
                    name = fields.get("name")
                    sample = fields.get("audio_sample")
                    consent = fields.get("consent")
                    if not isinstance(sample, web.FileField) or not str(consent).startswith("consent_v1_"):
                        raise web.HTTPBadRequest(text="请核对样音和授权")
                    form = aiohttp.FormData()
                    form.add_field("audio_sample", sample.file, filename="sample.wav", content_type="audio/wav")
                    for key in ("name", "consent", "ref_text", "speaker_description"):
                        value = fields.get(key, "")
                        if not isinstance(value, str):
                            raise web.HTTPBadRequest(text="音色信息无效")
                        form.add_field(key, value)
                if not isinstance(name, str) or not VOICE_NAME.fullmatch(name):
                    raise web.HTTPBadRequest(text="音色名称无效")
                async with write_lock:
                    _, active, _ = await profile(request)
                    await _protect(session, name, active)
                    if live():
                        raise web.HTTPConflict(text="会议中禁止修改音色")
                    if form is None:
                        return await _send(session, "DELETE", "/voices/" + quote(name, safe=""))
                    return await _send(session, "POST", "/voices", data=form)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise web.HTTPBadGateway(text="音色服务未响应")
        except ValueError:
            raise web.HTTPBadRequest(text="请求格式错误")

    app.router.add_get("/api/tts/engine/v1/audio/voices", studio, allow_head=False)
    app.router.add_post("/api/tts/engine/v1/audio/voices", studio)
    app.router.add_delete("/api/tts/engine/v1/audio/voices/{name}", studio)
    app.router.add_post("/api/tts/engine/v1/audio/speech", studio)
