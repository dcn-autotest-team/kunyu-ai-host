"""Loopback-only checks for abandoned vs slow, still-wanted speech streams."""
import asyncio
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from deploy.tts import voice_proxy


class VoiceProxyCancel(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.abandoned = asyncio.Event()
        self.seen = []

        async def upstream(req):
            if req.method != "POST":
                return web.Response(body=await req.read(), status=202)
            body = await req.json()
            self.seen.append(body)
            name = body["input"]
            if name == "reject":
                return web.Response(status=429, body=b"busy")
            if name == "other":
                return web.Response(body=b"other")
            out = web.StreamResponse(headers={"Content-Type": "audio/wav"})
            if name == "chunk":
                await out.prepare(req)
                await out.write(b"first")
            self.started.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.abandoned.set()
                raise
            if name == "chunk":
                await out.write(b"last")
                return out
            return web.Response(body=b"complete")

        service = web.Application()
        service.router.add_route("*", "/{path:.*}", upstream)
        engine = TestServer(service)
        await engine.start_server()
        self.addAsyncCleanup(engine.close)
        # Only the synthetic provider releases its slot on HTTP disconnect.
        engine.runner.server.handler_cancellation = True
        base = patch.object(voice_proxy, "UPSTREAM", str(engine.make_url("/")).rstrip("/"))
        base.start()
        self.addCleanup(base.stop)
        self.proxy = TestServer(voice_proxy.build_app())
        await self.proxy.start_server()
        self.addAsyncCleanup(self.proxy.close)
        self.proxy.runner.server.handler_cancellation = False  # web.run_app default
        self.client = ClientSession()
        self.addAsyncCleanup(self.client.close)
        self.addCleanup(self.release.set)

    async def speech(self, name, stream=True):
        return await self.client.post(self.proxy.make_url("/v1/audio/speech"), json={
            "input": name, "voice": "zh_meet_m01", "response_format": "wav", "stream": stream})

    async def test_disconnect_before_headers_drops_only_that_request(self):
        first = asyncio.create_task(self.speech("wait"))
        await asyncio.wait_for(self.started.wait(), 2)
        async with await self.speech("other") as other:
            self.assertEqual(await other.read(), b"other")
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        await asyncio.wait_for(self.abandoned.wait(), 2)
        async with await self.speech("other") as other:
            self.assertEqual(await other.read(), b"other")
        self.assertEqual([x["input"] for x in self.seen], ["wait", "other", "other"])

    async def test_disconnect_after_first_chunk_closes_stalled_upstream(self):
        async with await self.speech("chunk") as response:
            self.assertEqual(await response.content.readexactly(5), b"first")
        await asyncio.wait_for(self.abandoned.wait(), 2)
        self.assertEqual(len(self.seen), 1)

    async def test_waiting_is_not_a_timeout(self):
        first = asyncio.create_task(self.speech("wait"))
        await asyncio.wait_for(self.started.wait(), 2)
        await asyncio.sleep(.35)
        self.assertFalse(first.done())
        self.assertFalse(self.abandoned.is_set())
        self.release.set()
        async with await first as response:
            self.assertEqual(await response.read(), b"complete")
        self.release.clear()
        async with await self.speech("chunk") as response:
            self.assertEqual(await response.content.readexactly(5), b"first")
            await asyncio.sleep(.35)
            self.release.set()
            self.assertEqual(await response.read(), b"last")

    async def test_non_streaming_health_and_other_methods_are_unchanged(self):
        self.release.set()
        async with await self.speech("normal", stream=False) as response:
            self.assertEqual(await response.read(), b"complete")
        async with await self.speech("reject") as response:
            self.assertEqual((response.status, await response.read()), (429, b"busy"))
        async with self.client.patch(self.proxy.make_url("/fixture"), data=b"test") as response:
            self.assertEqual((response.status, await response.read()), (202, b"test"))
        async with self.client.get(self.proxy.make_url("/health")) as response:
            self.assertEqual((await response.json())["upstream_status"], 202)

    async def test_speech_access_log_records_completed_and_cancelled(self):
        logs = []
        self.release.set()
        with patch.object(voice_proxy, "_log", side_effect=logs.append):
            async with await self.speech("other", stream=False) as response:
                self.assertEqual(await response.read(), b"other")
            self.release.clear()
            async with await self.speech("chunk", stream=True) as response:
                self.assertEqual(await response.content.readexactly(5), b"first")
            await asyncio.wait_for(self.abandoned.wait(), 2)
        self.assertEqual(len(logs), 2)
        self.assertIn("voice=zh_meet_m01", logs[0])
        self.assertIn("conc=1", logs[0])
        self.assertIn("status=200", logs[0])
        self.assertIn("cancelled=false", logs[0])
        self.assertIn("text='other'", logs[0])
        self.assertIn("cancelled=true", logs[1])
        self.assertIn("text='chunk'", logs[1])
