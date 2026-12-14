import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from server.voice_design import setup_voice_design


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

        async def slow(recipe, python, model):
            self.assertEqual(set(recipe), {"description", "text", "language"})
            started.set()
            await finish.wait()
            return b"mock audio"

        with patch.dict(os.environ, KUNYU_VOICE_DESIGN_MODEL=str(Path.cwd()),
                        KUNYU_VOICE_DESIGN_PYTHON=sys.executable), patch("server.voice_design.generate", slow):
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
                with patch("server.voice_design.generate", AsyncMock(side_effect=failure)):
                    self.assertEqual((await self.post()).status, status)
