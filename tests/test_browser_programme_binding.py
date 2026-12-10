"""An ordinary returning browser tab must not switch the meeting's programme."""
import asyncio
import math
import sys
import unittest
from array import array
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from aiortc import (AudioStreamTrack, RTCConfiguration, RTCPeerConnection,
                    RTCSessionDescription, VideoStreamTrack)
from aiortc.contrib.media import MediaRelay
from av import VideoFrame

from server import rtc_manager as rtc


class Tone(AudioStreamTrack):
    def __init__(self, freq):
        super().__init__()
        self.freq = freq

    async def recv(self):
        frame = await super().recv()
        samples = array("h", (round(9000 * math.sin(2 * math.pi * self.freq
                              * (frame.pts + i) / frame.sample_rate))
                              for i in range(frame.samples)))
        frame.planes[0].update(samples.tobytes())
        return frame


class Colour(VideoStreamTrack):
    def __init__(self, luma):
        super().__init__()
        self.luma = luma

    async def recv(self):
        pts, time_base = await self.next_timestamp()
        frame = VideoFrame(64, 48, format="yuv420p")
        for plane, level in zip(frame.planes, (self.luma, 128, 128)):
            plane.update(bytes([level]) * plane.buffer_size)
        frame.pts, frame.time_base = pts, time_base
        return frame


class FixturePlayer:
    def __init__(self, freq, marker):
        self.audio = Tone(freq)
        self.video = Colour(marker)

    async def close(self):
        self.audio.stop()
        self.video.stop()


class BrowserProgrammeBinding(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _p = patch("aioice.ice.get_host_addresses", return_value=["127.0.0.1"])
        _p.start()
        self.addCleanup(_p.stop)
        self.manager = rtc.RTCManager(SimpleNamespace(stun="", REF_FILE="voice"))
        self.brain = SimpleNamespace(state="discussing", sessionid="on-air")
        self.brain.set_sessionid = Mock(side_effect=lambda sid: setattr(self.brain, "sessionid", sid))
        _p = patch.dict(sys.modules, {"host.runner": SimpleNamespace(
            runner=SimpleNamespace(brain=self.brain))})
        _p.start()
        self.addCleanup(_p.stop)
        avatars = {}
        for sid, marker, freq in [("old", 38, 310), ("on-air", 192, 750)]:
            av = SimpleNamespace(opt=SimpleNamespace(REF_FILE="voice", programme_voice="voice"))
            avatars[sid] = av
            player = FixturePlayer(freq, marker)
            self.manager._programs[sid] = {"avatar": av, "player": player, "relay": MediaRelay()}
        _p = patch.object(rtc.session_manager, "sessions", avatars)
        _p.start()
        self.addCleanup(_p.stop)
        _p = patch.object(self.manager, "_programme_voice_now", return_value="voice")
        _p.start()
        self.addCleanup(_p.stop)
        self.addAsyncCleanup(self.manager.shutdown)
        app = web.Application()
        app.router.add_post("/offer", self.manager.handle_offer)
        self.http = TestClient(TestServer(app))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)

    async def offer(self, role, resume=None):
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(pc.close)
        for kind in ("audio", "video"):
            pc.addTransceiver(kind, direction="recvonly")
        await pc.setLocalDescription(await pc.createOffer())
        data = {"type": "offer", "sdp": pc.localDescription.sdp,
                "role": role, "viewer_id": role + "-tab"}
        if resume:
            data["resume"] = resume
        async with self.http.post("/offer", json=data) as resp:
            self.assertEqual(resp.status, 200)
            answer = await resp.json()
        await pc.setRemoteDescription(RTCSessionDescription(answer["sdp"], answer["type"]))
        return pc, answer["sessionid"]

    async def markers(self, pc):
        tracks = {r.track.kind: r.track for r in pc.getReceivers()}
        async def audio_marker():
            # Decode real Opus. Ignore codec priming; estimate tone frequency
            # from zero crossings on one output channel (not a loudspeaker test).
            buf = []
            rate = 0
            for _ in range(5):
                frame = await tracks["audio"].recv()
                rate = frame.sample_rate
                buf.extend(array("h", bytes(frame.planes[0]))[:frame.samples*2:2])
            buf = buf[rate//50:]
            crossings = sum(a <= 0 < b for a, b in zip(buf, buf[1:]))
            return round(crossings * rate / len(buf))
        async def video_marker():
            frame = await tracks["video"].recv()
            return bytes(frame.planes[0])[0], (frame.width, frame.height)
        return await asyncio.wait_for(asyncio.gather(audio_marker(), video_marker()), 12)

    async def check_returning(self, first, returning):
        peer1, sid1 = await self.offer(first)
        peer2, sid2 = await self.offer(returning, resume="old")
        marks = await asyncio.gather(self.markers(peer1), self.markers(peer2))
        # Confirm actual PCM and pixels on both receivers, not just SDP/HTTP 200.
        for hz, (y, size) in marks:
            self.assertTrue(abs(hz - 750) < 55 and abs(y - 192) < 8 and size == (64, 48),
                            f"received different programme: {marks}; sessions={sid1}, {sid2}")
        self.assertEqual((sid1, sid2, self.brain.sessionid), ("on-air",) * 3)
        self.brain.set_sessionid.assert_not_called()

    async def test_host_refresh_cannot_redirect_running_stage(self):
        await self.check_returning("stage", "host")

    async def test_stage_refresh_follows_current_host(self):
        await self.check_returning("host", "stage")

    async def test_resume_without_a_live_meeting_keeps_its_session(self):
        self.brain.state = "closed"
        target = await self.manager._browser_session({}, resume="old", viewer_id="host-tab")
        self.assertEqual(target, ("old", False))
        self.brain.set_sessionid.assert_not_called()

    async def test_same_session_refresh_still_replaces_only_own_peer(self):
        _p = patch.object(self.manager, "_replace_browser_peers", new_callable=AsyncMock)
        replace = _p.start()
        self.addCleanup(_p.stop)
        target = await self.manager._browser_session({}, resume="on-air", viewer_id="stage-tab")
        self.assertEqual(target, ("on-air", False))
        replace.assert_awaited_once_with("on-air", "stage-tab")

    async def test_returning_old_tab_does_not_apply_pending_voice_to_active_meeting(self):
        with patch.object(self.manager, "_programme_voice_now", return_value="pending") as voice, \
                patch.object(self.manager, "close_session", new_callable=AsyncMock) as close, \
                patch.object(rtc.session_manager, "create_session", AsyncMock(return_value="new")) as create:
            sid, created = await self.manager._browser_session({}, resume="old", viewer_id="host-tab")
            self.assertEqual((sid, created), ("on-air", False))
            voice.assert_not_called()
            close.assert_not_awaited()
            create.assert_not_awaited()
            self.brain.set_sessionid.assert_not_called()

    async def test_explicit_new_programme_still_rebinds(self):
        with patch.object(rtc.session_manager, "create_session", AsyncMock(return_value="new")) as create:
            sid, created = await self.manager._browser_session({"new_session": True}, resume="old")
            self.assertEqual((sid, created), ("new", True))
            create.assert_awaited_once()
            self.brain.set_sessionid.assert_called_once_with("new")
