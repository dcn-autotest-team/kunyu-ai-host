"""Loopback production WebSocket/mux: a short missing-picture interval must not cut the audience's audio."""
import asyncio
import io
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import av
import numpy as np
from aiohttp import web, WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from server.show_routes import SHOW_STAGE
from server import stage_media
from server.stage_media import GATE, PROTOCOL, StageMediaGate, media_ws


class StageAVJitter(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.delay = .9
        self.number = self.ticks = 0
        self.began = None
        rtc = AsyncMock()
        self.manager = rtc
        async def attach(peer, viewer, sid, strict):
            self.began = time.monotonic()
            peer.tracks = {"video": SimpleNamespace(recv=self.video,stop=Mock()),
                           "audio": SimpleNamespace(recv=self.audio,stop=Mock())}
            return sid, {"sessionid":sid,"audio_owner":True,"viewer_instance":1}
        rtc.open_stage_stream.side_effect = attach
        self.gate = StageMediaGate()
        self.owner = SimpleNamespace(closed=False)
        app = web.Application()
        app[SHOW_STAGE] = SimpleNamespace(stage_ws=self.owner,online=lambda:True,media_key="fixture",media_viewer=None)
        app[GATE] = self.gate
        app["rtc_manager"] = rtc
        app.router.add_get("/media",media_ws)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def video(self):
        # First 12 normal frames, a real gap, then a distinctly different picture.
        n = self.number
        self.number += 1
        await asyncio.sleep(max(0,self.began + n/25 + (self.delay if n>=12 else 0) - time.monotonic()))
        rgb = np.zeros((90,160,3),np.uint8)
        rgb[:,:,0 if n<12 else 1] = 210
        return av.VideoFrame.from_ndarray(rgb,format="rgb24")

    async def audio(self):
        n = self.ticks
        self.ticks += 1
        await asyncio.sleep(max(0,self.began + n/50 - time.monotonic()))
        # The tone exists only inside the missing-video interval. A silence
        # substitution or discarded queue cannot masquerade as recovered speech.
        samples = (np.sin(2*np.pi*700*np.arange(320)/16000) * (9000 if .58<n/50<1.18 else 0)).astype("int16")[None,:]
        frame = av.AudioFrame.from_ndarray(samples,format="s16",layout="mono")
        frame.sample_rate=16000
        return frame

    async def ws(self):
        origin=str(self.client.make_url("/")).rstrip("/")
        token=self.gate.issue(self.owner,origin,"stage","same",True)
        ws=await self.client.ws_connect("/media",protocols=[PROTOCOL,token],headers={"Origin":origin})
        self.assertEqual((await ws.receive_json(timeout=3))["session"]["sessionid"],"same")
        return ws

    async def test_900ms_picture_gap_preserves_tone_and_later_video_on_one_socket(self):
        ws = await self.ws()
        parts=[]
        try:
            while time.monotonic() - self.began < 2.25:
                msg=await ws.receive(timeout=3)
                self.assertEqual(msg.type,WSMsgType.BINARY, "programme unexpectedly closed: "+str(msg.data))
                parts.append(msg.data)
        finally:
            await ws.close()
        self.manager.open_stage_stream.assert_awaited_once()
        media=b"".join(parts)
        with av.open(io.BytesIO(media)) as source:
            frames=list(source.decode(video=0))
        self.assertGreater(frames[0].to_ndarray(format="rgb24")[:,:,0].mean(),160)
        self.assertGreater(frames[-1].to_ndarray(format="rgb24")[:,:,1].mean(),160)
        with av.open(io.BytesIO(media)) as source:
            audio=list(source.decode(audio=0))
        self.assertGreater(max(float(np.abs(f.to_ndarray()).max()) for f in audio if .70<f.time<1.09),.1)
        self.assertLess(abs(frames[-1].time-audio[-1].time),.16)

    async def test_sustained_stall_still_closes_with_bounded_backlog(self):
        self.delay=5
        with self.assertLogs(stage_media.logger,level="WARNING") as capture:
            await self.check_timeout_close()
        self.assertTrue(any("reason=audio_backlog" in s for s in capture.output))

    async def check_timeout_close(self):
        ws=await self.ws()
        try:
            while True:
                msg=await ws.receive(timeout=3)
                if msg.type!=WSMsgType.BINARY:
                    self.assertEqual((msg.type,msg.data),(WSMsgType.CLOSE,1011))
                    break
            self.assertLess(self.ticks,135)
        finally:
            await ws.close()

    async def test_phase_diagnostics_keep_only_a_fixed_cause_and_preserve_timeout(self):
        for label, cause in [("stage video wait expired","upstream_video_timeout"),
                             ("stage socket write expired","send_timeout")]:
            with self.assertRaises(asyncio.TimeoutError) as caught:
                await stage_media._timed_io(asyncio.sleep(1), .005, label)
            self.assertEqual(stage_media._END_CAUSES.get(str(caught.exception)),cause)
