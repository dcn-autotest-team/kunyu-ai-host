"""Viewer-scoped resume: refreshing one page must not freeze the other page.

The program/viewer model shares one avatar + MediaRelay.  A resume is only
"this viewer is back"; it must close that viewer's stale pc, not every pc of
the program.  This test pins the regression that froze a second Index page.
"""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

from server import rtc_manager as rtc_module
from server.session_manager import SessionManager


class RelayAvatar:
    def __init__(self):
        self.quit_event = None
        self.msgqueues = []

    def render(self, quit_event):
        self.quit_event = quit_event
        quit_event.wait()

    def flush_talk(self):
        pass

    def add_msgqueue(self, msgqueue):
        self.msgqueues.append(msgqueue)


class ViewerResumeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sessions = object.__new__(SessionManager)
        self.sessions.__init__()
        self.sessions.init_builder(lambda sid, params: RelayAvatar())
        patcher = patch.object(rtc_module, "session_manager", self.sessions)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.rtc = rtc_module.RTCManager(SimpleNamespace(stun=""))
        active_patcher = patch.object(
            rtc_module.RTCManager, "_meeting_active_session", lambda self: None)
        active_patcher.start()
        self.addCleanup(active_patcher.stop)
        self.addAsyncCleanup(self.rtc.shutdown)
        app = web.Application()
        app.router.add_post("/offer", self.rtc.handle_offer)
        app.router.add_post("/api/rtc/viewer-leave", self.rtc.handle_viewer_leave)
        self.http = TestClient(TestServer(app))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)

    async def _offer(self, viewer_id=None, resume=None, role=None):
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(client.close)
        client.addTransceiver("audio", direction="recvonly")
        client.addTransceiver("video", direction="recvonly")
        await client.setLocalDescription(await client.createOffer())
        body = {"sdp": client.localDescription.sdp, "type": "offer"}
        if viewer_id:
            body["viewer_id"] = viewer_id
        if resume:
            body["resume"] = resume
        if role:
            body["role"] = role
        async with self.http.post("/offer", json=body) as resp:
            answer = await resp.json()
        await client.setRemoteDescription(
            RTCSessionDescription(sdp=answer["sdp"], type="answer")
        )
        return client, answer

    async def _wait_connected(self, client, timeout=5.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if client.connectionState == "connected":
                return True
            await asyncio.sleep(0.02)
        return False

    async def test_resume_closes_only_the_same_viewer(self):
        a, ans_a = await self._offer(viewer_id="viewer-a")
        b, ans_b = await self._offer(viewer_id="viewer-b")
        sid = ans_a["sessionid"]
        self.assertEqual(ans_b["sessionid"], sid)
        self.assertTrue(await self._wait_connected(a))
        self.assertTrue(await self._wait_connected(b))
        self.assertEqual(len(self.rtc.pcs_by_session[sid]), 2)
        pc_b = next(pc for pc in self.rtc.pcs_by_session[sid]
                    if self.rtc._viewer_ids.get(pc) == "viewer-b")

        # A refreshes: same viewer id + resume.  Only A's old pc may be closed.
        a2, ans_a2 = await self._offer(viewer_id="viewer-a", resume=sid)
        self.assertEqual(ans_a2["sessionid"], sid)
        self.assertTrue(await self._wait_connected(a2))
        self.assertEqual(len(self.rtc.pcs_by_session[sid]), 2)
        self.assertIn(pc_b, self.rtc.pcs_by_session[sid])
        self.assertEqual(pc_b.connectionState, "connected")
        self.assertTrue(self.sessions.has_session(sid))
        self.assertEqual(len(self.rtc._programs), 1)
        # 刷新不改变声音优先级：A 仍是 audio_owner，B 不能因为 A 重连而抢走声音。
        owner = self.rtc._audio_owner_pc(sid)
        self.assertEqual(self.rtc._viewer_ids.get(owner), "viewer-a")

        # A's first connection is the one that was replaced.
        await asyncio.sleep(0.2)
        self.assertIn(a.connectionState, ("closed", "failed", "disconnected"))

        # A delayed pagehide beacon from the OLD instance must not detach the
        # freshly resumed connection (same viewer_id, new instance).
        stale_instance = ans_a.get("viewer_instance")
        r = await self.http.post("/api/rtc/viewer-leave", json={
            "sessionid": sid, "viewer_id": "viewer-a", "instance": stale_instance})
        self.assertEqual((await r.json()).get("detached"), 0)
        self.assertEqual(len(self.rtc.pcs_by_session[sid]), 2)
        # The current instance's beacon does detach A2.
        r = await self.http.post("/api/rtc/viewer-leave", json={
            "sessionid": sid, "viewer_id": "viewer-a",
            "instance": ans_a2.get("viewer_instance")})
        self.assertEqual((await r.json()).get("detached"), 1)
        self.assertEqual(len(self.rtc.pcs_by_session[sid]), 1)

    async def test_display_with_colliding_viewer_id_never_evicts_stage(self):
        # Real-browser sessionStorage inheritance: a stage window opened from the
        # console can carry the same kunyu_viewer_id_v1 as the console's preview
        # iframe. A display join must never replace the primary stage peer, or
        # the big screen's RTC media dies silently (frozen picture / no sound).
        stage, ans_stage = await self._offer(viewer_id="shared-viewer", role="stage")
        sid = ans_stage["sessionid"]
        self.assertTrue(ans_stage.get("audio_owner"))
        monitor, ans_monitor = await self._offer(viewer_id="shared-viewer", role="viewer")
        self.assertEqual(ans_monitor["sessionid"], sid)
        self.assertFalse(ans_monitor.get("audio_owner"))
        self.assertTrue(await self._wait_connected(stage))
        self.assertTrue(await self._wait_connected(monitor))
        pcs = self.rtc.pcs_by_session[sid]
        self.assertEqual(len(pcs), 2)
        self.assertEqual({self.rtc._viewer_roles.get(pc) for pc in pcs}, {"stage", "viewer"})
        self.assertNotIn(stage.connectionState, ("closed", "failed", "disconnected"))
        self.assertEqual(self.rtc._viewer_roles.get(self.rtc._audio_owner_pc(sid)), "stage")
        # A display refresh with the same viewer_id replaces the old display
        # peer only; the stage peer still survives.
        monitor2, ans_monitor2 = await self._offer(viewer_id="shared-viewer", role="viewer")
        self.assertEqual(ans_monitor2["sessionid"], sid)
        self.assertTrue(await self._wait_connected(monitor2))
        pcs = self.rtc.pcs_by_session[sid]
        self.assertEqual(len(pcs), 2)
        self.assertEqual({self.rtc._viewer_roles.get(pc) for pc in pcs}, {"stage", "viewer"})
        stage_pc = next(pc for pc in pcs if self.rtc._viewer_roles.get(pc) == "stage")
        self.assertNotIn(stage_pc.connectionState, ("closed", "failed"))
        await asyncio.sleep(0.2)
        self.assertIn(monitor.connectionState, ("closed", "failed", "disconnected"))
        self.assertNotIn(stage.connectionState, ("closed", "failed", "disconnected"))

    async def test_new_stage_takeover_owns_audio_over_standby_stage(self):
        old_stage, ans_old = await self._offer(viewer_id="stage-a", role="stage")
        self.assertTrue(ans_old.get("audio_owner"))
        new_stage, ans_new = await self._offer(viewer_id="stage-b", role="stage")
        self.assertEqual(ans_new.get("sessionid"), ans_old.get("sessionid"))
        self.assertTrue(ans_new.get("audio_owner"))
        sid = ans_old["sessionid"]
        self.assertTrue(await self._wait_connected(old_stage))
        self.assertTrue(await self._wait_connected(new_stage))
        pcs = self.rtc.pcs_by_session[sid]
        self.assertEqual(len(pcs), 2)
        owner = self.rtc._audio_owner_pc(sid)
        self.assertEqual(self.rtc._viewer_ids.get(owner), "stage-b")
        old_pc = next(pc for pc in pcs if self.rtc._viewer_ids.get(pc) == "stage-a")
        self.assertEqual(self.rtc._viewer_roles.get(old_pc), "viewer")
        # The standby page keeps its media connection, just no longer owns sound.
        self.assertEqual(old_stage.connectionState, "connected")

    async def test_viewer_leave_hands_audio_to_remaining_viewer(self):
        a, ans_a = await self._offer(viewer_id="viewer-a")
        b, ans_b = await self._offer(viewer_id="viewer-b")
        sid = ans_a["sessionid"]
        self.assertEqual(ans_a.get("audio_owner"), True)
        self.assertEqual(ans_b.get("audio_owner"), False)
        self.assertTrue(await self._wait_connected(a))
        self.assertTrue(await self._wait_connected(b))
        r = await self.http.post("/api/rtc/viewer-leave",
                                 json={"sessionid": sid, "viewer_id": "viewer-a"})
        body = await r.json()
        self.assertEqual(body.get("code"), 0)
        self.assertEqual(body.get("detached"), 1)
        await asyncio.sleep(0.2)
        pcs = self.rtc.pcs_by_session[sid]
        self.assertEqual(len(pcs), 1)
        self.assertTrue(self.sessions.has_session(sid))
        self.assertEqual(len(self.rtc._programs), 1)
        owner = self.rtc._audio_owner_pc(sid)
        self.assertIsNotNone(owner)
        self.assertEqual(self.rtc._viewer_ids.get(owner), "viewer-b")

    async def test_legacy_resume_without_viewer_id_never_kicks_other_viewer(self):
        a, ans_a = await self._offer(viewer_id="viewer-a")
        b, ans_b = await self._offer(viewer_id="viewer-b")
        sid = ans_a["sessionid"]
        self.assertTrue(await self._wait_connected(b))
        pc_b = next(pc for pc in self.rtc.pcs_by_session[sid]
                    if self.rtc._viewer_ids.get(pc) == "viewer-b")
        a2, ans_a2 = await self._offer(resume=sid)   # old client, no viewer_id
        self.assertEqual(ans_a2["sessionid"], sid)
        self.assertIn(pc_b, self.rtc.pcs_by_session[sid])
        self.assertEqual(pc_b.connectionState, "connected")
        await a2.close()


if __name__ == "__main__":
    unittest.main()
