"""ProgramSupervisor + 舞台在线 hold（纯内存，不联网、不 patch host.runner）。"""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from server.program_supervisor import ProgramSupervisor
from server.show_routes import StageBridge, _stage_hold_marker
from server.show_state import ShowState

BASE_MS = 1_800_000_000_000


class _FakePeer:
    def __init__(self, recent=False):
        self._recent = recent

    def recent_video_for(self, sid):
        return bool(self._recent)


class _FakeBridge:
    def __init__(self, *, online=True, peer=None):
        self._online = online
        self.stage_ws = SimpleNamespace(closed=False) if online else None
        self.media_key = "media-key"
        self.stage_owner = "primary"
        self.media_viewer = peer
        self.request_reconnect = AsyncMock(return_value={"acked": True})
        self.push_state = AsyncMock(return_value=True)

    def online(self):
        return self._online


class _FakeState:
    def __init__(self, sid="same", snapshot=None, restore_result=False):
        self._sid = sid
        self._snapshot = snapshot
        self.restore_result = restore_result
        self.restored = []
        if snapshot is not None:
            self.snapshot = lambda: self._snapshot
        if restore_result:
            self.restore_avatar_intent = lambda **kw: (self.restored.append(kw) or True)

    def presented_stage_sid(self):
        return self._sid


class ProgramSupervisorTest(unittest.IsolatedAsyncioTestCase):
    def _supervisor(self, health_probe, *, online=True, peer=None, rtc_manager=None):
        bridge = _FakeBridge(online=online, peer=peer)
        supervisor = ProgramSupervisor(
            bridge, _FakeState(), rtc_manager or SimpleNamespace(),
            "http://127.0.0.1:18830",
            health_probe=health_probe, interval=5.0)
        return supervisor, bridge

    async def test_first_healthy_observation_does_not_reconnect(self):
        async def probe():
            return True

        supervisor, bridge = self._supervisor(probe)
        self.assertTrue(await supervisor.check_once())
        bridge.request_reconnect.assert_not_awaited()
        self.assertTrue(supervisor.healthy)

    async def test_false_to_true_without_peer_requests_reconnect_once(self):
        calls = {"n": 0}

        async def probe():
            calls["n"] += 1
            return calls["n"] >= 2

        supervisor, bridge = self._supervisor(probe)
        self.assertFalse(await supervisor.check_once())
        self.assertTrue(await supervisor.check_once())
        bridge.request_reconnect.assert_awaited_once_with(
            reason="render-recovered", timeout=1.0)

    async def test_false_to_true_with_recent_video_does_not_reconnect(self):
        calls = {"n": 0}

        async def probe():
            calls["n"] += 1
            return calls["n"] >= 2

        supervisor, bridge = self._supervisor(probe, peer=_FakePeer(recent=True))
        self.assertFalse(await supervisor.check_once())
        self.assertTrue(await supervisor.check_once())
        bridge.request_reconnect.assert_not_awaited()

    async def test_false_to_true_with_connected_webrtc_peer_does_not_reconnect(self):
        calls = {"n": 0}

        async def probe():
            calls["n"] += 1
            return calls["n"] >= 2

        connected = SimpleNamespace(connectionState="connected")
        manager = SimpleNamespace(pcs_by_session={"same": [connected]})
        supervisor, bridge = self._supervisor(probe, rtc_manager=manager)
        self.assertFalse(await supervisor.check_once())
        self.assertTrue(await supervisor.check_once())
        bridge.request_reconnect.assert_not_awaited()

    async def test_startup_media_recovery_runs_once_without_media(self):
        import time

        async def probe():
            return True

        supervisor, bridge = self._supervisor(probe)
        supervisor._started_at = time.monotonic() - 10
        await supervisor.check_once()
        bridge.request_reconnect.assert_awaited_once_with(
            reason="stage-media-recover", timeout=1.0)
        await supervisor.check_once()
        self.assertEqual(bridge.request_reconnect.await_count, 1)

    async def test_startup_media_recovery_restores_avatar_intent_first(self):
        import time

        async def probe():
            return True

        disconnected = {"avatar": {"desired": "disconnected", "conn": "idle",
                                   "sessionid": None},
                        "stage": {"online": True}}
        bridge = _FakeBridge()
        state = _FakeState(snapshot=disconnected, restore_result=True)
        supervisor = ProgramSupervisor(
            bridge, state, SimpleNamespace(), "http://127.0.0.1:18830",
            health_probe=probe, interval=5.0)
        supervisor._started_at = time.monotonic() - 10
        await supervisor.check_once()
        self.assertEqual(state.restored, [{"reason": "stage-media-recover"}])
        bridge.push_state.assert_awaited_once()
        bridge.request_reconnect.assert_awaited_once_with(
            reason="stage-media-recover", timeout=1.0)

    async def test_render_recovery_without_media_intent_does_not_connect(self):
        calls = {"n": 0}

        async def probe():
            calls["n"] += 1
            return calls["n"] >= 2

        disconnected = {"avatar": {"desired": "disconnected", "conn": "idle",
                                   "sessionid": None},
                        "stage": {"online": True}}
        bridge = _FakeBridge()
        supervisor = ProgramSupervisor(
            bridge, _FakeState(snapshot=disconnected), SimpleNamespace(),
            "http://127.0.0.1:18830", health_probe=probe, interval=5.0)
        self.assertFalse(await supervisor.check_once())
        self.assertTrue(await supervisor.check_once())
        bridge.request_reconnect.assert_not_awaited()

    async def test_startup_media_recovery_skips_active_transport(self):
        import time

        async def probe():
            return True

        supervisor, bridge = self._supervisor(probe, peer=_FakePeer(recent=True))
        supervisor._started_at = time.monotonic() - 10
        await supervisor.check_once()
        bridge.request_reconnect.assert_not_awaited()
        self.assertTrue(supervisor._startup_media_done)

    async def test_true_to_true_does_not_reconnect(self):
        async def probe():
            return True

        supervisor, bridge = self._supervisor(probe)
        await supervisor.check_once()
        await supervisor.check_once()
        bridge.request_reconnect.assert_not_awaited()

    async def test_health_probe_exception_counts_as_unhealthy(self):
        async def probe():
            raise RuntimeError("render down")

        supervisor, _bridge = self._supervisor(probe)
        self.assertEqual(supervisor.snapshot(), {"healthy": None, "error": ""})
        self.assertFalse(await supervisor.check_once())
        self.assertFalse(supervisor.healthy)
        self.assertIn("render down", supervisor.last_error)
        # #924: preflight/status 在首句播报前就能看到渲染探活失败。
        snap = supervisor.snapshot()
        self.assertIs(snap["healthy"], False)
        self.assertIn("render down", snap["error"])


class StageHoldMarkerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.state = ShowState(state_path="", audit_path="", clock=lambda: BASE_MS)
        self.state.set_stage_online(True)
        self._seq = 0

    async def _cmd(self, action, *, lease=None):
        self._seq += 1
        payload = {"command_id": "c-%d" % self._seq, "action": action,
                   "actor": "director", "args": {}}
        if lease is not None:
            payload["lease_id"] = lease
            payload["expected_revision"] = self.state.snapshot()["revision"]
        return await self.state.execute(payload)

    async def _prime_presented(self, sid="same"):
        """真实命令链拿到播出意图并上报出画；不依赖会议 runner。"""
        lease = (await self._cmd("lease_acquire"))["lease_id"]
        await self._cmd("avatar_start", lease=lease)
        self.state.update_stage_hello({
            "page": "index.html", "sessionid": sid, "conn": "connected",
            "viewport": {"width": 1920, "height": 1080}})
        self.state.update_stage_status({
            "sessionid": sid, "conn": "connected",
            "video": {"presented": True, "width": 160, "height": 160,
                      "last_frame_age_ms": 100}})

    async def test_online_stage_page_holds_without_meeting_runner(self):
        await self._prime_presented()
        self.assertIsNotNone(self.state.held_stage_intent("same"))

        bridge = StageBridge(self.state)
        bridge.stage_ws = SimpleNamespace(closed=False)
        bridge.media_key = "test-media-key"
        bridge.stage_owner = "primary"
        marker = _stage_hold_marker(self.state, bridge, "same")
        self.assertIsNotNone(marker)
        self.assertEqual(marker[1], self.state.held_stage_intent("same"))

        bridge.stage_ws = None
        self.assertFalse(bridge.online())
        self.assertIsNone(_stage_hold_marker(self.state, bridge, "same"))


if __name__ == "__main__":
    unittest.main()
