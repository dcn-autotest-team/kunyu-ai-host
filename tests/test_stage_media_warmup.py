"""Renderer warmup must not close an otherwise healthy HTTPS media socket."""
import asyncio
import io
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import av
import numpy as np
from aiohttp import web, WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from server.show_routes import SHOW_STAGE
from server import stage_media
from server.stage_media import GATE, PROTOCOL, StageMediaGate, media_ws


class StageMediaWarmup(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Longer than the 1.5s normal backlog, shorter than the warmup deadline.
        self.warmup = 3.0
        self.placeholders_only = False
        self.number = self.ticks = 0
        self.began = None
        rtc = AsyncMock()

        async def attach(peer, viewer, sid, strict):
            self.began = time.monotonic()
            peer.tracks = {
                "video": SimpleNamespace(recv=self.video, stop=Mock()),
                "audio": SimpleNamespace(recv=self.audio, stop=Mock()),
            }
            return sid, {"sessionid": sid, "audio_owner": True, "viewer_instance": 1}

        rtc.open_stage_stream.side_effect = attach
        self.gate = StageMediaGate()
        self.owner = SimpleNamespace(closed=False)
        app = web.Application()
        app[SHOW_STAGE] = SimpleNamespace(stage_ws=self.owner, online=lambda: True,
                                          media_key="fixture", media_viewer=None)
        app[GATE] = self.gate
        app["rtc_manager"] = rtc
        app.router.add_get("/media", media_ws)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def video(self):
        n = self.number
        self.number += 1
        await asyncio.sleep(max(0, self.began + n / 30 - time.monotonic()))
        if self.placeholders_only or n / 30 < self.warmup:
            return av.VideoFrame(2, 2, "yuv420p")
        rgb = np.zeros((90, 160, 3), np.uint8)
        rgb[:, :, 1] = 210
        return av.VideoFrame.from_ndarray(rgb, format="rgb24")

    async def audio(self):
        n = self.ticks
        self.ticks += 1
        await asyncio.sleep(max(0, self.began + n / 50 - time.monotonic()))
        samples = np.zeros((1, 320), dtype="int16")
        frame = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
        frame.sample_rate = 16000
        return frame

    async def ws(self):
        origin = str(self.client.make_url("/")).rstrip("/")
        token = self.gate.issue(self.owner, origin, "stage", "same", True)
        ws = await self.client.ws_connect(
            "/media", protocols=[PROTOCOL, token], headers={"Origin": origin})
        self.assertEqual((await ws.receive_json(timeout=3))["session"]["sessionid"], "same")
        return ws

    async def test_placeholder_warmup_past_backlog_limit_keeps_streaming(self):
        ws = await self.ws()
        parts = []
        try:
            while time.monotonic() - self.began < 5.0:
                msg = await ws.receive(timeout=6)
                self.assertEqual(
                    msg.type, WSMsgType.BINARY,
                    "warmup closed the programme stream: %r" % (msg.data,))
                parts.append(msg.data)
        finally:
            await ws.close()

        self.assertGreater(self.ticks, 150, "audio must keep flowing through warmup")
        media = b"".join(parts)
        with av.open(io.BytesIO(media)) as source:
            frames = list(source.decode(video=0))
        self.assertGreater(len(frames), 40, "real pictures must follow the first frame")
        self.assertEqual({(frame.width, frame.height) for frame in frames}, {(160, 90)})

    async def test_placeholder_only_exits_at_the_bounded_warmup_deadline(self):
        self.placeholders_only = True
        with patch.object(stage_media, "_STAGE_WARMUP_VIDEO_WAIT", .6), \
                patch.object(stage_media, "_STAGE_AUDIO_QUEUE_LIMIT", 10):
            with self.assertLogs(stage_media.logger, level="WARNING") as capture:
                ws = await self.ws()
                try:
                    while True:
                        msg = await ws.receive(timeout=3)
                        if msg.type != WSMsgType.BINARY:
                            self.assertEqual((msg.type, msg.data), (WSMsgType.CLOSE, 1011))
                            break
                finally:
                    await ws.close()

        self.assertTrue(any("reason=upstream_video_timeout" in line
                            for line in capture.output))
        self.assertFalse(any("audio_backlog" in line for line in capture.output))
        self.assertGreater(self.ticks, 10, "the bounded queue must have been exercised")
        self.assertLess(self.ticks, 75, "warmup audio must stay bounded, not fail")


if __name__ == "__main__":
    unittest.main()
