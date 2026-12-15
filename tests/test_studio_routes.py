import asyncio
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestServer

from server.studio_routes import setup_studio, PREFIX

HEADERS = {"X-Kunyu-Studio": "1"}


class StudioTest(AioHTTPTestCase):
    async def get_application(self):
        self.live = False
        self.calls = []

        async def engine(req):
            if req.method == "GET":
                return web.json_response({"voices": ["seed", "preset"], "uploaded_voices": [
                    {"name": "seed", "consent": "consent_seed_1"},
                    {"name": "clone", "consent": "consent_v1_01"}]})
            if req.path.endswith("/speech"):
                self.calls.append(await req.json())
                return web.Response(body=b"audio", content_type="audio/wav")
            if req.method == "POST":
                form = await req.post()
                self.calls.append(form["audio_sample"].file.read())
            else:
                self.calls.append(req.path)
            return web.json_response({"ok": True})

        mock = web.Application()
        mock.router.add_route("*", "/{tail:.*}", engine)
        upstream = TestServer(mock)
        await upstream.start_server()
        self.addAsyncCleanup(upstream.close)
        base = patch("server.studio_routes.BASE", str(upstream.make_url("/v1/audio")))
        base.start()
        self.addCleanup(base.stop)
        app = web.Application()
        setup_studio(app, lambda: self.live, AsyncMock(return_value=("", "active", 0)), asyncio.Lock())
        return app

    async def test_speech_and_meeting_guard(self):
        self.assertEqual((await self.client.get(PREFIX + "/voices")).status, 200)
        url = PREFIX + "/speech"
        body = {"input": "试听", "task_type": "Base", "ref_audio": "data:audio/wav;base64,UklGRg=="}
        self.assertEqual((await self.client.post(url, json=body)).status, 403)
        self.live = True
        self.assertEqual((await self.client.post(url, json=body, headers=HEADERS)).status, 409)
        self.live = False
        for bad in ({"ref_audio": "https://example.org"}, {"task_type": "VoiceDesign"}, {"url": "file"}):
            response = await self.client.post(url, json={**body, **bad}, headers=HEADERS)
            self.assertEqual(response.status, 400)
        response = await self.client.post(url, json=body, headers=HEADERS)
        self.assertEqual(await response.read(), b"audio")
        self.assertEqual(self.calls, [body])

    async def test_library_protection(self):
        url = PREFIX + "/voices"
        for name in ("seed", "preset", "active"):
            response = await self.client.delete(url + "/" + name, headers=HEADERS)
            self.assertEqual(response.status, 409)
        form = aiohttp.FormData()
        form.add_field("name", "测试")
        form.add_field("consent", "consent_v1_123")
        form.add_field("audio_sample", b"sound", filename="design.wav")
        self.assertEqual((await self.client.post(url, data=form, headers=HEADERS)).status, 200)
        self.assertEqual((await self.client.delete(url + "/clone", headers=HEADERS)).status, 200)
        self.assertEqual(self.calls, [b"sound", "/v1/audio/voices/clone"])
