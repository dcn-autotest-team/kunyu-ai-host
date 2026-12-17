"""Home voice follow-up audio through the real /kunyu relay and preview route."""
import asyncio
import base64
import os
import unittest
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer

from server.programme_routes import setup_programme_routes

if __package__:
    from .test_home_voice_opening import relay, stream, wav
else:
    from test_home_voice_opening import relay, stream, wav


TEXT = "苏轼来到黄州以后，常常沿着江岸散步，望着远处的青山和江水。他和朋友泛舟赤壁，把月光、清风和江水都写进了文章里。"
PCM = {"text": TEXT, "home_audio": "pcm-v1"}
needs_av = unittest.skipIf(find_spec("av") is None, "PCM streaming requires PyAV")


class PreviewStream(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.source = wav()
        self.stream_status = 200
        self.release = asyncio.Event()
        self.release.set()

        async def voices(request):
            return web.json_response({"voices": ["zh_meet_f01", "zh_meet_m01"]})

        async def speech(request):
            payload = await request.json()
            self.requests.append(payload)
            if not payload.get("stream"):
                return web.Response(body=self.source, content_type="audio/wav")
            if self.stream_status != 200:
                return web.Response(status=self.stream_status, text="fixture provider failure")
            response = web.StreamResponse(headers={"Content-Type": "audio/wav"})
            await response.prepare(request)
            await response.write(self.source[:20000])
            await self.release.wait()
            await response.write(self.source[20000:])
            return response

        provider = web.Application()
        provider.router.add_get("/v1/audio/voices", voices)
        provider.router.add_post("/v1/audio/speech", speech)
        tts = TestServer(provider)
        await tts.start_server()
        self.addAsyncCleanup(tts.close)
        self.opt = SimpleNamespace(tts="omnitts", TTS_SERVER=str(tts.make_url("/")),
                                   REF_FILE="zh_meet_m01")

        def configure(app, *args):
            app["opt"] = self.opt
            setup_programme_routes(app)

        # Reuse the authenticated loopback relay, with only the preview routes.
        with patch.object(relay, "setup_home_voice_chat", configure):
            await relay.VoiceRelay.asyncSetUp(self)
        self.addAsyncCleanup(relay.VoiceRelay.asyncTearDown, self)
        self.addCleanup(self.release.set)
        self.path = self.base + "/api/tts/preview"
        self.headers = {**relay.CREDS, **relay.H, "Origin": relay.ORIGIN, "Accept": "text/event-stream"}
        env = patch.dict(os.environ, KUNYU_HOME_CHAT_STREAM_AUDIO="1")
        env.start()
        self.addCleanup(env.stop)
        saved = patch("server.programme_state.load", return_value={"voice": "zh_meet_f01"})
        self.saved = saved.start()
        self.addCleanup(saved.stop)

    def preview(self, body):
        return self.session.post(self.path, headers=self.headers, json=body, timeout=5)

    @needs_av
    async def test_first_pcm_crosses_relay_before_tts_eof(self):
        self.release.clear()
        async with self.preview({**PCM, "voice": "zh_meet_m01"}) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, "text/event-stream")
            self.assertEqual(await stream.event(response),
                             ("opening", {"text": TEXT, "channels": 1, "seconds": 1}))
            # The initial write is smaller than the relay's 64 KiB read buffer.
            kind, data = await stream.event(response)
            self.assertEqual(kind, "audio")
            samples = base64.b64decode(data["samples"], validate=True)
            self.assertTrue(samples)
            self.release.set()
            while (frame := await stream.event(response))[0] == "audio":
                samples += base64.b64decode(frame[1]["samples"], validate=True)
            self.assertEqual(len(samples), 32000)
            self.assertEqual(frame[0], "audio-end")
            self.assertIsInstance(frame[1]["synthesis_ms"], int)
            self.assertGreaterEqual(frame[1]["synthesis_ms"], 0)
            self.assertEqual(await stream.event(response), ("done", {}))
        self.assertEqual(self.requests, [{"input": TEXT, "voice": "zh_meet_f01", "stream": True,
                                         "stream_format": "audio", "response_format": "wav"}])
        self.assertEqual(self.grants, [""])

    @needs_av
    async def test_partial_wav_after_opening_only_emits_voice_error(self):
        self.source = self.source[:-10]
        async with self.preview(PCM) as response:
            self.assertEqual(response.content_type, "text/event-stream")
            self.assertEqual((await stream.event(response))[0], "opening")
            self.assertEqual((await stream.event(response))[0], "audio")
            while (frame := await stream.event(response))[0] == "audio":
                pass
            self.assertEqual(frame[0], "error")
            self.assertEqual(frame[1]["stage"], "voice")
            self.assertEqual(await response.content.read(), b"")
        self.assertEqual(len(self.requests), 1)

    @needs_av
    async def test_only_unsupported_stream_retries_as_wav_before_opening(self):
        self.stream_status = 422
        async with self.preview(PCM) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, "audio/wav")
            self.assertEqual(await response.read(), self.source)
        self.assertEqual([p.get("stream", False) for p in self.requests], [True, False])
        self.assertEqual([p["voice"] for p in self.requests], ["zh_meet_f01"] * 2)
        self.requests.clear()
        self.stream_status = 500
        async with self.preview(PCM) as response:
            self.assertEqual(response.status, 502)
        self.assertEqual([p.get("stream") for p in self.requests], [True])

    async def test_legacy_unknown_or_unavailable_stream_preserves_wav(self):
        for engine, body in (("omnitts", {"text": TEXT}), ("omnitts", {**PCM, "home_audio": "v0"}),
                             ("other", PCM)):
            self.opt.tts = engine
            async with self.preview(body) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.content_type, "audio/wav")
                self.assertEqual(await response.read(), self.source)
        self.assertEqual(self.requests, [{"input": TEXT, "voice": "zh_meet_f01", "response_format": "wav"}] * 3)

    async def test_stream_flag_cannot_bypass_relay_or_rehearsal_auth(self):
        async with self.session.post(self.path, json=PCM) as response:
            self.assertEqual(response.status, 401)
        async with self.preview({**PCM, "rehearsal": {"rundown_id": "test", "version": 1}}) as response:
            self.assertEqual(response.status, 403)
        self.assertFalse(self.requests)

    async def test_unregistered_server_voice_never_reaches_synthesis(self):
        self.saved.return_value = {"voice": "removed_voice"}
        async with self.preview({**PCM, "voice": "zh_meet_m01"}) as response:
            self.assertEqual(response.status, 400)
            self.assertEqual((await response.json())["code"], "unknown_voice")
        self.assertFalse(self.requests)
