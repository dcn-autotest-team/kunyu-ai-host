"""Generate an audition only. Registration still goes through clone quality checks."""
import asyncio
import json
import os
import tempfile
import wave
from pathlib import Path

from aiohttp import web

WORKER = Path(__file__).resolve().parents[1] / "scripts" / "voice_design.py"
LANGUAGES = {"Chinese", "English", "Japanese", "Korean", "German", "French",
             "Russian", "Portuguese", "Spanish", "Italian"}


async def generate(recipe, python, model):
    with tempfile.TemporaryDirectory(prefix="kunyu-design-") as tmp:
        output = Path(tmp) / "sample.wav"
        proc = await asyncio.create_subprocess_exec(
            python, "-I", str(WORKER), model, str(output),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
            env={**os.environ, "HF_HUB_OFFLINE": "1", "TORCH_DEVICE_BACKEND_AUTOLOAD": "0"},
        )
        try:
            await asyncio.wait_for(proc.communicate(json.dumps(recipe).encode()), 240)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode or not output.exists() or output.stat().st_size > 2_000_000:
            raise ValueError("invalid output")
        with wave.open(str(output)) as audio:
            if not 1 <= audio.getnframes() / audio.getframerate() <= 10:
                raise web.HTTPUnprocessableEntity(text="样音应为 1–10 秒，请调整试读文字长度")
        return output.read_bytes()


def setup_voice_design(app, authorized, meeting_live):
    lock = asyncio.Lock()

    async def design(request):
        if not authorized(request):
            raise web.HTTPForbidden(text="请先登录播控端")
        if request.content_type != "application/json" or not request.content_length or request.content_length > 4096:
            raise web.HTTPBadRequest(text="请提交简短的声音描述和试读文字")
        try:
            data = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text="无效的设计配方")
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text="无效的设计配方")
        recipe = {}
        for key, limit in (("description", 80), ("text", 140), ("language", 16)):
            value = data.get(key)
            if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
                raise web.HTTPBadRequest(text="请检查声音描述、语言和试读文字长度")
            recipe[key] = value.strip()
        if recipe["language"] not in LANGUAGES:
            raise web.HTTPBadRequest(text="不支持此试读语言")
        if meeting_live() or lock.locked():
            raise web.HTTPConflict(text="会议或声音设计正在进行，请稍后再试")
        python = os.getenv("KUNYU_VOICE_DESIGN_PYTHON")
        model = os.getenv("KUNYU_VOICE_DESIGN_MODEL")
        if not python or not model or not Path(python).is_file() or not Path(model).is_dir():
            raise web.HTTPServiceUnavailable(text="未安装独立 VoiceDesign 引擎，请按部署文档配置模型")
        async with lock:
            try:
                wav = await generate(recipe, python, model)
            except asyncio.TimeoutError:
                raise web.HTTPGatewayTimeout(text="生成超时，请缩短试读文字")
            except (OSError, ValueError, EOFError, wave.Error):
                raise web.HTTPBadGateway(text="设计引擎未生成有效样音，请查看服务日志")
        return web.Response(body=wav, content_type="audio/wav", headers={"Cache-Control": "no-store"})

    app.router.add_post("/api/tts/design", design)
