import asyncio
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from server.voice_design import DesignWorker, setup_voice_design


class DesignTest(AioHTTPTestCase):
    async def get_application(self):
        app = web.Application()
        self.live = False
        setup_voice_design(app, lambda req: req.headers.get("X-Control-Token") == "test",
                           lambda: self.live)
        return app

    def post(self, **fields):
        recipe = dict(description="温暖的中年女声", text="欢迎大家。", language="Chinese")
        recipe.update(fields)
        return self.client.post("/api/tts/design", json=recipe, headers={"X-Control-Token": "test"})

    async def test_guard_and_model_unavailable(self):
        self.assertEqual((await self.client.post("/api/tts/design")).status, 403)
        for data in (dict(text=" "), dict(description="a"*81), dict(language="unsupported"), dict(text=[])):
            self.assertEqual((await self.post(**data)).status, 400)
        self.live = True
        self.assertEqual((await self.post()).status, 409)
        self.live = False
        with patch.dict(os.environ, KUNYU_VOICE_DESIGN_MODEL=""):
            self.assertEqual((await self.post()).status, 503)

    async def test_single_flight_and_no_default_speaker(self):
        started, finish = asyncio.Event(), asyncio.Event()

        async def slow(worker, recipe, python, model):
            self.assertEqual(set(recipe), {"description", "text", "language"})
            started.set()
            await finish.wait()
            return b"mock audio"

        with patch.dict(os.environ, KUNYU_VOICE_DESIGN_MODEL=str(Path.cwd()),
                        KUNYU_VOICE_DESIGN_PYTHON=sys.executable), patch("server.voice_design.DesignWorker.generate", slow):
            task = asyncio.ensure_future(self.post(voice="not-a-speaker", model="other"))
            try:
                await asyncio.wait_for(started.wait(), 3)
                self.assertEqual((await self.post()).status, 409)
            finally:
                finish.set()
            response = await task
            self.assertEqual(response.content_type, "audio/wav")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(await response.read(), b"mock audio")

    async def test_failed_worker_does_not_return_fake_audio(self):
        with patch.dict(os.environ, KUNYU_VOICE_DESIGN_MODEL=str(Path.cwd()),
                        KUNYU_VOICE_DESIGN_PYTHON=sys.executable):
            for failure, status in [(asyncio.TimeoutError(), 504), (ValueError(), 502)]:
                with patch("server.voice_design.DesignWorker.generate", AsyncMock(side_effect=failure)):
                    self.assertEqual((await self.post()).status, status)

    async def test_real_pipe_reuse_and_shutdown(self):
        worker = DesignWorker()
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "stub.py"
            script.write_text("""import io, sys, wave
for line in sys.stdin.buffer:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", ""))
        wav.writeframes(bytes(96000))
    data = out.getvalue()
    sys.stdout.buffer.write(len(data).to_bytes(4, "big") + data)
    sys.stdout.buffer.flush()
""", encoding="utf-8")
            with patch("server.voice_design.WORKER", script):
                try:
                    first = await worker.generate({}, sys.executable, folder)
                    proc = worker.proc
                    self.assertEqual(first[:4], b"RIFF")
                    self.assertEqual(await worker.generate({}, sys.executable, folder), first)
                    self.assertIs(proc, worker.proc)
                finally:
                    await asyncio.wait_for(worker.close(), 3)
                self.assertIsNotNone(proc.returncode)
                self.assertIsNone(worker.proc)
