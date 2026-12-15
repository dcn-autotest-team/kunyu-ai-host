"""Generate an audition only. Registration still goes through clone quality checks."""
import asyncio
import json
import os
import io
import wave
from pathlib import Path

from aiohttp import web

WORKER = Path(__file__).resolve().parents[1] / "scripts" / "voice_design.py"
LANGUAGES = {"Chinese", "English", "Japanese", "Korean", "German", "French",
             "Russian", "Portuguese", "Spanish", "Italian"}


class DesignWorker:
    """One lazy CPU model per app. The request lock serializes pipe ownership."""
    proc = None

    async def close(self, app=None):
        proc, self.proc = self.proc, None
        if proc is not None:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            # Drain pending WAV bytes, otherwise a paused stdout pipe can block wait().
            await proc.communicate()

    async def generate(self, recipe, python, model):
        if self.proc is None or self.proc.returncode is not None:
            self.proc = await asyncio.create_subprocess_exec(
                python, "-I", str(WORKER), model,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                env={**os.environ, "HF_HUB_OFFLINE": "1", "TORCH_DEVICE_BACKEND_AUTOLOAD": "0"},
            )
        proc = self.proc
        proc.stdin.write(json.dumps(recipe).encode() + b"\n")
        await proc.stdin.drain()
        size = int.from_bytes(await proc.stdout.readexactly(4), "big")
        if not 44 < size <= 2_000_000:
            raise ValueError("invalid WAV length")
        data = await proc.stdout.readexactly(size)
        with wave.open(io.BytesIO(data)) as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 24000):
                raise ValueError("unexpected worker audio format")
            if not 1 <= audio.getnframes() / audio.getframerate() <= 10:
                raise web.HTTPUnprocessableEntity(text="样音应为 1–10 秒，请调整试读文字长度")
        return data


def setup_voice_design(app, authorized, meeting_live):
    lock = asyncio.Lock()
    worker = DesignWorker()
    app.on_cleanup.append(worker.close)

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
                wav = await asyncio.wait_for(worker.generate(recipe, python, model), 240)
            except asyncio.CancelledError:
                await worker.close()
                raise
            except asyncio.TimeoutError:
                await worker.close()
                raise web.HTTPGatewayTimeout(text="生成超时，请缩短试读文字")
            except (OSError, ValueError, EOFError, wave.Error):
                await worker.close()
                raise web.HTTPBadGateway(text="设计引擎未生成有效样音，请查看服务日志")
        return web.Response(body=wav, content_type="audio/wav", headers={"Cache-Control": "no-store"})

    app.router.add_post("/api/tts/design", design)
