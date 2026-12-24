"""Exercise capacity, cancellation and signaling through the aiohttp routes."""
import asyncio
import threading
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch


@asynccontextmanager
async def _timeout(seconds):
    """Python 3.10 lacks _timeout(); behaviour-compatible subset."""
    task = asyncio.current_task()
    handle = asyncio.get_running_loop().call_later(seconds, task.cancel)
    try:
        yield
    except asyncio.CancelledError:
        raise TimeoutError
    finally:
        handle.cancel()

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

from server import rtc_manager as rtc_module
from server.session_manager import MaxSessionError, SessionManager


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


class SlowRecordingAvatar(RelayAvatar):
    """close_recording 卡在 ffmpeg 收尾，用来观察 close 的并发/取消行为。"""

    def __init__(self):
        super().__init__()
        self.record_started = threading.Event()
        self.record_release = threading.Event()
        self.record_calls = 0

    def close_recording(self):
        self.record_calls += 1
        self.record_started.set()
        self.record_release.wait(5)


class CleanupTrackingAvatar(RelayAvatar):
    """取消构建后应被销毁的孤儿头像：记录 flush/quit_event/close_recording。"""

    def __init__(self):
        super().__init__()
        self.quit_event = threading.Event()
        self.flushed = 0
        self.record_closed = 0

    def flush_talk(self):
        self.flushed += 1

    def close_recording(self):
        self.record_closed += 1


class FakePeerConnection:
    """只实现 RTCManager 生命周期用到的接口，不建 ICE/DTLS。"""

    def __init__(self, state="new"):
        self.connectionState = state
        self.handlers = {}
        self.close_calls = 0

    def on(self, event, handler=None):
        if handler is None:
            def decorator(fn):
                self.handlers[event] = fn
                return fn
            return decorator
        self.handlers[event] = handler
        return handler

    async def close(self):
        self.close_calls += 1
        self.connectionState = "closed"


class FakeDataChannel:
    def __init__(self, send_error=None):
        self.label = "chat"
        self.readyState = "open"
        self.handlers = {}
        self.sent = []
        self.send_error = send_error

    def on(self, event, handler=None):
        if handler is None:
            def decorator(fn):
                self.handlers[event] = fn
                return fn
            return decorator
        self.handlers[event] = handler
        return handler

    def send(self, message):
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(message)


class RTCLifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sessions = object.__new__(SessionManager)
        self.sessions.__init__()
        self.sessions.init_builder(lambda sid, params: RelayAvatar())
        patcher = patch.object(rtc_module, "session_manager", self.sessions)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.rtc = rtc_module.RTCManager(SimpleNamespace(stun=""))
        # 单会话闸门默认无会议；需要时用 patch 注入“会议绑定某个 sid”
        active_patcher = patch.object(
            rtc_module.RTCManager, "_meeting_active_session", lambda self: None)
        active_patcher.start()
        self.addCleanup(active_patcher.stop)
        self.addAsyncCleanup(self.rtc.shutdown)
        app = web.Application()
        app.router.add_post("/offer", self.rtc.handle_offer)
        app.router.add_post("/whep", self.rtc.handle_whep)
        self.http = TestClient(TestServer(app))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)

    async def test_cancelled_build_keeps_reservation_until_worker_exits(self):
        started, release = threading.Event(), threading.Event()

        def build(sessionid, params):
            started.set()
            release.wait(3)
            return RelayAvatar()

        self.sessions.init_builder(build)
        task = asyncio.create_task(self.sessions.create_session({}, "building"))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            with self.assertRaises(MaxSessionError):
                await self.sessions.create_session({}, "other")
        finally:
            release.set()
        async with _timeout(3):
            while self.sessions.sessions:
                await asyncio.sleep(0.01)

    async def test_cancelled_build_disposes_orphan_avatar(self):
        started, release = threading.Event(), threading.Event()
        avatar = CleanupTrackingAvatar()

        def build(sessionid, params):
            started.set()
            release.wait(3)
            return avatar

        self.sessions.init_builder(build)
        task = asyncio.create_task(self.sessions.create_session({}, "orphan"))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            release.set()
        async with _timeout(3):
            while self.sessions.sessions:
                await asyncio.sleep(0.01)
        self.assertEqual(avatar.flushed, 1)
        self.assertTrue(avatar.quit_event.is_set())
        self.assertEqual(avatar.record_closed, 1)
        self.assertFalse(self.sessions.has_session("orphan"))

    async def test_remove_session_on_building_placeholder_prevents_zombie_revival(self):
        started, release = threading.Event(), threading.Event()
        avatar = CleanupTrackingAvatar()

        def build(sessionid, params):
            started.set()
            release.wait(3)
            return avatar

        self.sessions.init_builder(build)
        task = asyncio.create_task(self.sessions.create_session({}, "zombie"))
        self.assertTrue(await asyncio.to_thread(started.wait, 2))
        # close_session 在构建占位（None）期间回收：不能跳过占位，否则构建完成后
        # create_session 会把已关闭的会话重新写回 sessions，永久占满 max_session。
        await self.rtc.close_session("zombie")
        release.set()
        with self.assertRaises(RuntimeError):
            await asyncio.wait_for(task, 3)
        self.assertNotIn("zombie", self.sessions.sessions)
        self.assertEqual(avatar.flushed, 1)
        self.assertTrue(avatar.quit_event.is_set())
        self.assertEqual(avatar.record_closed, 1)
        # 名额已归还，后续会话可正常建立。
        self.sessions.init_builder(lambda sid, params: RelayAvatar())
        await self.sessions.create_session({}, "after-zombie")
        self.assertTrue(self.sessions.has_session("after-zombie"))
        await self.rtc.close_session("after-zombie")

    async def test_invalid_signaling_and_builder_failure_release_capacity(self):
        response = await self.http.post("/offer", json=[])
        self.assertEqual(response.status, 400)
        response = await self.http.post("/offer", json={"sdp": "bad", "type": "offer"})
        self.assertEqual(response.status, 400)
        self.assertFalse(self.sessions.sessions)
        self.assertFalse(self.rtc.pcs)

        def broken_builder(sessionid, params):
            raise RuntimeError("builder failed")

        self.sessions.init_builder(broken_builder)
        with self.assertRaisesRegex(RuntimeError, "builder failed"):
            await self.sessions.create_session({})
        self.assertFalse(self.sessions.sessions)

    async def test_whep_duplicate_then_same_id_can_reconnect_after_close(self):
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(client.close)
        client.addTransceiver("audio", direction="recvonly")
        client.addTransceiver("video", direction="recvonly")
        await client.setLocalDescription(await client.createOffer())
        offer = client.localDescription.sdp

        path = "/whep?sessionid=meeting"
        response = await self.http.post(path, data=offer)
        self.assertEqual(response.status, 201, await response.text())
        await client.setRemoteDescription(
            RTCSessionDescription(sdp=await response.text(), type="answer")
        )
        async with _timeout(5):
            while client.connectionState != "connected":
                await asyncio.sleep(0.02)

        duplicate = await self.http.post(path, data=offer)
        self.assertEqual(duplicate.status, 409)
        await self.rtc.close_session("meeting")
        self.assertFalse(self.sessions.has_session("meeting"))
        replacement = await self.http.post(path, data=offer)
        self.assertEqual(replacement.status, 201, await replacement.text())
        self.assertTrue(self.sessions.has_session("meeting"))

    async def test_close_stops_player_render_thread(self):
        avatar = RelayAvatar()
        self.sessions.init_builder(lambda sid, params: avatar)
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(client.close)
        client.addTransceiver("audio", direction="recvonly")
        client.addTransceiver("video", direction="recvonly")
        await client.setLocalDescription(await client.createOffer())

        response = await self.http.post("/whep?sessionid=thread", data=client.localDescription.sdp)
        self.assertEqual(response.status, 201, await response.text())
        await client.setRemoteDescription(
            RTCSessionDescription(sdp=await response.text(), type="answer")
        )
        async with _timeout(5):
            while client.connectionState != "connected":
                await asyncio.sleep(0.02)
            while avatar.quit_event is None:   # HumanPlayer 的渲染线程已启动
                await asyncio.sleep(0.02)

        await self.rtc.close_session("thread")
        self.assertTrue(avatar.quit_event.is_set())
        self.assertFalse(self.sessions.has_session("thread"))

    async def test_failed_negotiation_releases_id_for_retry(self):
        """同一 WHEP sessionid 上一次协商失败后必须能立即重试，名额不得泄漏。"""
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(client.close)
        client.addTransceiver("audio", direction="recvonly")
        client.addTransceiver("video", direction="recvonly")
        await client.setLocalDescription(await client.createOffer())

        path = "/whep?sessionid=retry"
        broken = await self.http.post(path, data="not an sdp offer")
        self.assertEqual(broken.status, 400, await broken.text())
        self.assertFalse(self.sessions.has_session("retry"))
        self.assertFalse(self.rtc.pcs)

        good = await self.http.post(path, data=client.localDescription.sdp)
        self.assertEqual(good.status, 201, await good.text())
        self.assertTrue(self.sessions.has_session("retry"))
        await self.rtc.close_session("retry")

    async def test_unconnected_peer_is_reaped_and_capacity_released(self):
        self.rtc.unconnected_timeout = 0.2
        self.sessions.init_builder(lambda sid, params: RelayAvatar())
        await self.sessions.create_session({}, "idle")
        pc = FakePeerConnection()
        self.rtc._track_peer("idle", pc)

        async with _timeout(3):
            while self.sessions.has_session("idle"):
                await asyncio.sleep(0.02)
        self.assertEqual(pc.close_calls, 1)
        self.assertFalse(self.rtc.pcs)
        self.assertFalse(self.rtc._pending_connections)
        self.assertFalse(self.rtc.pcs_by_session)
        # 名额已归还：同一时刻可以再建一个新会话
        await self.sessions.create_session({}, "next")

    async def test_connected_peer_is_not_reaped_by_watchdog(self):
        self.rtc.unconnected_timeout = 0.2
        self.sessions.init_builder(lambda sid, params: RelayAvatar())
        await self.sessions.create_session({}, "live")
        pc = FakePeerConnection(state="connected")
        self.rtc._track_peer("live", pc)

        # 状态仍为 connected（即使 connected 回调被事件循环推迟），宽限期到点也不能误杀
        await asyncio.sleep(0.35)
        self.assertTrue(self.sessions.has_session("live"))
        self.assertEqual(pc.close_calls, 0)
        await self.rtc.close_session("live")

    async def test_stale_expiry_of_old_peer_cannot_close_reused_session_id(self):
        self.rtc.unconnected_timeout = 0.2
        self.sessions.init_builder(lambda sid, params: RelayAvatar())
        await self.sessions.create_session({}, "reuse")
        old_pc = FakePeerConnection()
        self.rtc._track_peer("reuse", old_pc)
        await self.rtc.close_session("reuse")

        await self.sessions.create_session({}, "reuse")
        new_pc = FakePeerConnection(state="connected")
        self.rtc._track_peer("reuse", new_pc)
        # 旧 pc 的 30s 看门狗即使已经排队，也不能按 sessionid 杀掉新会话
        await asyncio.sleep(0.35)
        self.assertTrue(self.sessions.has_session("reuse"))
        self.assertEqual(new_pc.close_calls, 0)
        await self.rtc.close_session("reuse")

    async def test_concurrent_close_awaits_one_cleanup(self):
        avatar = SlowRecordingAvatar()
        self.sessions.init_builder(lambda sid, params: avatar)
        await self.sessions.create_session({}, "shared")
        pc = FakePeerConnection()
        self.rtc._track_peer("shared", pc)

        first = asyncio.create_task(self.rtc.close_session("shared"))
        self.assertTrue(await asyncio.to_thread(avatar.record_started.wait, 2))
        second = asyncio.create_task(self.rtc.close_session("shared"))
        try:
            await asyncio.sleep(0.05)
            # 第二次 close 必须等第一次真正回收完毕，不能提前返回
            self.assertFalse(second.done())
            self.assertTrue(self.sessions.has_session("shared"))
        finally:
            avatar.record_release.set()

        await asyncio.wait_for(second, 5)
        await asyncio.wait_for(first, 5)
        self.assertFalse(self.sessions.has_session("shared"))
        self.assertEqual(avatar.record_calls, 1)
        self.assertEqual(pc.close_calls, 1)
        self.assertFalse(self.rtc._closing_sessions)

    async def test_cancelled_caller_does_not_abandon_cleanup(self):
        avatar = SlowRecordingAvatar()
        self.sessions.init_builder(lambda sid, params: avatar)
        await self.sessions.create_session({}, "cancelme")
        pc = FakePeerConnection()
        self.rtc._track_peer("cancelme", pc)

        closer = asyncio.create_task(self.rtc.close_session("cancelme"))
        try:
            self.assertTrue(await asyncio.to_thread(avatar.record_started.wait, 2))
            closer.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await closer
            # 取消调用方不能把回收半途丢掉：会话仍在关闭中，名额也不提前释放
            self.assertTrue(self.sessions.has_session("cancelme"))
        finally:
            avatar.record_release.set()

        async with _timeout(5):
            while self.sessions.has_session("cancelme") or self.rtc._closing_sessions:
                await asyncio.sleep(0.01)
        self.assertEqual(pc.close_calls, 1)
        self.assertFalse(self.rtc._closing_sessions)

    async def test_datachannel_send_failure_detaches_subtitle_queue(self):
        avatar = RelayAvatar()
        pc = FakePeerConnection()
        self.rtc._setup_datachannel(pc, avatar)
        channel = FakeDataChannel(send_error=RuntimeError("channel is closed"))
        await pc.handlers["datachannel"](channel)
        self.assertEqual(len(avatar.msgqueues), 1)
        avatar.msgqueues[0].put("subtitle")

        async with _timeout(2):
            while avatar.msgqueues:
                await asyncio.sleep(0.01)
        self.assertFalse(self.rtc._datachannel_queues.get(pc))
        self.assertFalse(self.rtc._datachannel_tasks.get(pc))

    async def _make_whep_offer(self):
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(client.close)
        client.addTransceiver("audio", direction="recvonly")
        client.addTransceiver("video", direction="recvonly")
        await client.setLocalDescription(await client.createOffer())
        return client.localDescription.sdp

    async def test_new_connection_closes_idle_previous_session(self):
        """服务端单会话：新连接建立时回收旧的空闲会话（双标签页不再抢 GPU）。"""
        sdp_a = await self._make_whep_offer()
        first = await self.http.post("/whep?sessionid=idle-old", data=sdp_a)
        self.assertEqual(first.status, 201, await first.text())
        self.assertTrue(self.sessions.has_session("idle-old"))

        sdp_b = await self._make_whep_offer()
        second = await self.http.post("/whep?sessionid=new-active", data=sdp_b)
        self.assertEqual(second.status, 201, await second.text())
        self.assertFalse(self.sessions.has_session("idle-old"))
        self.assertTrue(self.sessions.has_session("new-active"))

    async def test_whep_rejects_when_stage_peer_is_attached_without_meeting(self):
        """非会议态下 /whep 不得关掉仍挂着舞台 pc 的预览/彩排会话。"""
        self.sessions.init_builder(lambda sid, params: RelayAvatar())
        await self.sessions.create_session({}, "stage-preview")
        peer = FakePeerConnection(state="connected")
        self.rtc._track_peer("stage-preview", peer, viewer_id="stage-1", role="stage")
        sdp = await self._make_whep_offer()

        response = await self.http.post("/whep?sessionid=external", data=sdp)

        self.assertEqual(response.status, 409, await response.text())
        self.assertTrue(self.sessions.has_session("stage-preview"))
        self.assertIn(peer, self.rtc.pcs_by_session.get("stage-preview", set()))
        self.assertFalse(self.sessions.has_session("external"))

    async def test_whep_enforces_single_session_under_program_lock(self):
        """WHEP 的回收旧会话 + 建新会话必须在 _program_lock 内完成，避免并发竞态。"""
        self.sessions.init_builder(lambda sid, params: RelayAvatar())
        seen = []
        original_enforce = self.rtc._enforce_single_active_session

        async def observed_enforce(incoming_sid=None):
            seen.append(("enforce", self.rtc._program_lock.locked()))
            return await original_enforce(incoming_sid)

        real_create = self.sessions.create_session

        async def observed_create(params, sessionid=None):
            seen.append(("create", self.rtc._program_lock.locked()))
            return await real_create(params, sessionid)

        self.rtc._enforce_single_active_session = observed_enforce
        self.sessions.create_session = observed_create
        sdp = await self._make_whep_offer()
        response = await self.http.post("/whep?sessionid=locked", data=sdp)
        self.assertEqual(response.status, 201, await response.text())
        self.assertEqual(seen, [("enforce", True), ("create", True)])
        await self.rtc.close_session("locked")

    async def test_offer_joins_meeting_bound_session_as_viewer(self):
        """会议进行中第二个浏览器页面成为观众，共享同一节目，不再重复渲染。"""
        sdp_a = await self._make_whep_offer()
        first = await self.http.post("/whep?sessionid=meeting-live", data=sdp_a)
        self.assertEqual(first.status, 201, await first.text())

        with patch.object(rtc_module.RTCManager, "_meeting_active_session",
                          lambda self: "meeting-live"):
            client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            self.addAsyncCleanup(client.close)
            client.addTransceiver("audio", direction="recvonly")
            client.addTransceiver("video", direction="recvonly")
            await client.setLocalDescription(await client.createOffer())
            joined = await self.http.post(
                "/offer",
                json={"sdp": client.localDescription.sdp, "type": "offer"},
            )
            body = await joined.json()
        self.assertIn("sessionid", body)
        self.assertEqual(body.get("sessionid"), "meeting-live")
        self.assertEqual(len(self.sessions.sessions), 1)
        self.assertTrue(self.sessions.has_session("meeting-live"))
        self.assertEqual(len(self.rtc.pcs_by_session["meeting-live"]), 2)

    async def test_offer_accepted_when_bound_session_gone(self):
        """刷新场景：旧会话已随页面卸载回收，brain 还指向旧 sid 时不能误拒新连接。"""
        sdp_a = await self._make_whep_offer()
        first = await self.http.post("/whep?sessionid=stale-old", data=sdp_a)
        self.assertEqual(first.status, 201, await first.text())

        with patch.object(rtc_module.RTCManager, "_meeting_active_session",
                          lambda self: "already-gone"):
            sdp_b = await self._make_whep_offer()
            second = await self.http.post("/whep?sessionid=fresh", data=sdp_b)
        self.assertEqual(second.status, 201, await second.text())
        self.assertFalse(self.sessions.has_session("stale-old"))
        self.assertTrue(self.sessions.has_session("fresh"))

    async def test_two_browser_pages_share_one_program(self):
        """两个都不是 WHEP 的浏览器页面共用一个节目/渲染，不建第二套会话。"""
        builds = []

        def build(sid, params):
            builds.append(sid)
            return RelayAvatar()

        self.sessions.init_builder(build)

        async def offer():
            client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            self.addAsyncCleanup(client.close)
            client.addTransceiver("audio", direction="recvonly")
            client.addTransceiver("video", direction="recvonly")
            await client.setLocalDescription(await client.createOffer())
            resp = await self.http.post(
                "/offer",
                json={"sdp": client.localDescription.sdp, "type": "offer"},
            )
            return client, await resp.json()

        _, a = await offer()
        _, b = await offer()
        self.assertIn("sessionid", a)
        self.assertIn("sessionid", b)
        self.assertEqual(a.get("sessionid"), b.get("sessionid"))
        self.assertEqual(len(builds), 1)
        self.assertEqual(len(self.sessions.sessions), 1)
        sid = a["sessionid"]
        self.assertEqual(len(self.rtc.pcs_by_session[sid]), 2)
        self.assertEqual(len(self.rtc._programs), 1)


    @patch("aioice.ice.get_host_addresses", new=lambda **kwargs: ["127.0.0.1"])
    async def test_cancelled_offer_preserves_other_viewers_first_decoded_frame(self):
        # Two viewers join one program. A drops during SDP; B already got a valid
        # answer. B must still decode its first video frame on the receiver without retrying.
        import numpy as np

        class FrameAvatar(RelayAvatar):
            def __init__(self):
                super().__init__()
                self.output = SimpleNamespace(_player=None)

            def render(self, quit_event):
                pixels = np.full((48, 64, 3), 80, dtype=np.uint8)
                while not quit_event.is_set():
                    self.output._player.push_video(pixels)
                    quit_event.wait(0.04)

        self.sessions.init_builder(lambda sid, params: FrameAvatar())
        other_offer = RTCSessionDescription(sdp=await self._make_whep_offer(), type="offer")
        viewer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(viewer.close)
        viewer.addTransceiver("audio", direction="recvonly")
        viewer.addTransceiver("video", direction="recvonly")
        await viewer.setLocalDescription(await viewer.createOffer())
        entered = asyncio.Event()
        original = RTCPeerConnection.setRemoteDescription

        async def hold_one(pc, desc):
            if self.rtc._viewer_ids.get(pc) == "leaving":
                entered.set()
                await asyncio.Event().wait()
            return await original(pc, desc)

        with patch.object(RTCPeerConnection, "setRemoteDescription", hold_one):
            leaving = asyncio.create_task(self.rtc._negotiate(
                {"viewer_id": "leaving"}, other_offer, browser=True))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                response = await self.http.post("/offer", json={
                    "viewer_id": "staying", "sdp": viewer.localDescription.sdp, "type": "offer"})
                self.assertEqual(response.status, 200, await response.text())
                answer = await response.json()
            finally:
                leaving.cancel()
                await asyncio.gather(leaving, return_exceptions=True)

        self.assertTrue(leaving.cancelled())
        sid = answer["sessionid"]
        self.assertEqual({self.rtc._viewer_ids[p] for p in self.rtc.pcs_by_session.get(sid, ())},
                         {"staying"})
        await viewer.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type="answer"))
        track = next(r.track for r in viewer.getReceivers() if r.track and r.track.kind == "video")
        frame = await asyncio.wait_for(track.recv(), 5)
        self.assertEqual((frame.width, frame.height), (64, 48))

    async def test_resume_reuses_program_without_rebuild(self):
        """刷新/切页: 带 resume 的 offer 复用同一会话，旧连接让位，不重建 avatar。"""
        builds = []

        def build(sid, params):
            builds.append(sid)
            return RelayAvatar()

        self.sessions.init_builder(build)

        async def offer(extra=None):
            client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            self.addAsyncCleanup(client.close)
            client.addTransceiver("audio", direction="recvonly")
            client.addTransceiver("video", direction="recvonly")
            await client.setLocalDescription(await client.createOffer())
            body = {"sdp": client.localDescription.sdp, "type": "offer"}
            body.update(extra or {})
            resp = await self.http.post("/offer", json=body)
            return client, await resp.json()

        _, first = await offer({"viewer_id": "tab-a"})
        sid = first["sessionid"]
        _, resumed = await offer({"resume": sid, "viewer_id": "tab-a"})
        self.assertIn("sessionid", resumed)
        self.assertEqual(resumed.get("sessionid"), sid)
        self.assertEqual(len(builds), 1)
        self.assertEqual(len(self.sessions.sessions), 1)
        self.assertEqual(len(self.rtc.pcs_by_session[sid]), 1)
        self.assertTrue(self.sessions.has_session(sid))

    async def test_resume_only_replaces_the_same_tab(self):
        """一个标签页刷新只替换它自己的连接，另一个屏幕继续播放。"""
        self.sessions.init_builder(lambda sid, params: RelayAvatar())

        async def offer(viewer_id, resume=None):
            client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            self.addAsyncCleanup(client.close)
            client.addTransceiver("audio", direction="recvonly")
            client.addTransceiver("video", direction="recvonly")
            await client.setLocalDescription(await client.createOffer())
            body = {"sdp": client.localDescription.sdp, "type": "offer",
                    "viewer_id": viewer_id}
            if resume:
                body["resume"] = resume
            resp = await self.http.post("/offer", json=body)
            return client, await resp.json()

        _, first = await offer("tab-a")
        _, second = await offer("tab-b")
        sid = first["sessionid"]
        self.assertEqual(second.get("sessionid"), sid)
        pcs = self.rtc.pcs_by_session[sid]
        self.assertEqual(len(pcs), 2)
        old_a = next(pc for pc in pcs if self.rtc._viewer_ids.get(pc) == "tab-a")

        _, resumed = await offer("tab-a", resume=sid)
        self.assertEqual(resumed.get("sessionid"), sid)
        pcs = self.rtc.pcs_by_session[sid]
        self.assertEqual(len(pcs), 2)
        self.assertEqual(sorted(self.rtc._viewer_ids[pc] for pc in pcs),
                         ["tab-a", "tab-b"])
        new_a = next(pc for pc in pcs if self.rtc._viewer_ids.get(pc) == "tab-a")
        self.assertIsNot(new_a, old_a)

    async def test_last_viewer_gets_grace_before_program_release(self):
        """最后一路观众离开后保留宽限，刷新页能在宽限内接回；超时才释放。"""
        avatar = RelayAvatar()
        self.sessions.init_builder(lambda sid, params: avatar)
        self.rtc.detach_grace = 0.25
        client, answer = await self._open_offer()
        sid = answer["sessionid"]
        pc = next(iter(self.rtc.pcs_by_session[sid]))
        await self.rtc._detach_peer(sid, pc)
        self.assertTrue(self.sessions.has_session(sid))
        async with _timeout(3):
            while self.sessions.has_session(sid):
                await asyncio.sleep(0.02)
        self.assertFalse(self.sessions.has_session(sid))
        self.assertFalse(self.rtc._programs.get(sid))

    async def _open_offer(self):
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(client.close)
        client.addTransceiver("audio", direction="recvonly")
        client.addTransceiver("video", direction="recvonly")
        await client.setLocalDescription(await client.createOffer())
        resp = await self.http.post(
            "/offer",
            json={"sdp": client.localDescription.sdp, "type": "offer"},
        )
        return client, await resp.json()

    async def test_close_detaches_subtitle_queue_without_close_event(self):
        avatar = RelayAvatar()
        self.sessions.init_builder(lambda sid, params: avatar)
        await self.sessions.create_session({}, "dc")
        pc = FakePeerConnection()
        self.rtc._track_peer("dc", pc)
        self.rtc._setup_datachannel(pc, avatar)
        await pc.handlers["datachannel"](FakeDataChannel())
        self.assertEqual(len(avatar.msgqueues), 1)

        # 模拟 pc.close() 没有触发 DataChannel close 事件（事件回调被丢弃）
        await self.rtc.close_session("dc")
        self.assertEqual(avatar.msgqueues, [])
        self.assertFalse(self.rtc._datachannel_queues.get(pc))
        self.assertFalse(self.rtc._datachannel_tasks.get(pc))
        self.assertFalse(self.sessions.has_session("dc"))
