"""舞台页在场状态清理 + PR60 hold 复核上限（纯内存，不联网）。

产品契约（2026-12-10 协调确认）：
- 舞台控制面断开（热回滚）不等于媒体已停：``set_stage_online(False)`` 只撤
  hold 证明，``avatar.conn`` / ``sessionid`` / ``viewport`` 原样保留，等页面
  重连后重新 hello 声明；
- 新 hello 不带 viewport 时按“未知”处理，不能继承上一个页面的视口；
- 媒体接收端断开（presented=false / conn=idle）时保留 PR60 的 hold 证明，
  让页面快速接回；僵尸会话由 rtc_manager 的复核次数/总时长上限兜底回收。
"""
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from server.rtc_manager import (
    RTCManager,
    STAGE_HOLD_MAX_RECHECKS,
    STAGE_HOLD_MAX_SEC,
)
from server.session_manager import session_manager
from server.show_routes import StageBridge, _stage_hold_marker
from server.show_state import ShowState

BASE_MS = 1_800_000_000_000


class StagePresenceCleanupTest(unittest.IsolatedAsyncioTestCase):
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

    async def _prime_presented(self, sid="same", frame_age_ms=100):
        """走真实命令链路拿到 desired=connected + intent revision，再上报出画。"""
        lease = (await self._cmd("lease_acquire"))["lease_id"]
        await self._cmd("avatar_start", lease=lease)
        self.state.update_stage_hello({"page": "index.html", "sessionid": sid,
                                       "conn": "connected",
                                       "viewport": {"width": 1920, "height": 1080}})
        self.state.update_stage_status({
            "sessionid": sid, "conn": "connected",
            "video": {"presented": True, "width": 160, "height": 160,
                      "last_frame_age_ms": frame_age_ms},
        })
        self.assertIsNotNone(self.state.held_stage_intent(sid))
        return lease

    def _bridge(self):
        bridge = StageBridge(self.state)
        bridge.stage_ws = SimpleNamespace(closed=False)
        bridge.media_key = "test-media-key"
        bridge.stage_owner = "primary"
        return bridge

    def _patch_runner(self, sid="same"):
        runner = SimpleNamespace(
            brain=SimpleNamespace(state="discussing", sessionid=sid),
            started_at=10,
        )
        runner_patch = patch.dict(sys.modules, {"host.runner": SimpleNamespace(
            runner=runner, LIVE_STATES=("discussing", "closing"))})
        runner_patch.start()
        self.addCleanup(runner_patch.stop)
        return runner

    # ─── 离线清理边界 ────────────────────────────────────────────────
    async def test_stage_offline_keeps_media_state_but_revokes_hold_proof(self):
        await self._prime_presented()
        snap = self.state.snapshot()
        self.assertTrue(snap["stage"]["online"])
        self.assertIsNotNone(snap["stage"]["viewport"])
        self.assertEqual(snap["avatar"]["conn"], "connected")
        self.assertEqual(snap["avatar"]["sessionid"], "same")
        self.assertTrue(snap["avatar"]["video"]["presented"])

        self.state.set_stage_online(False)

        snap = self.state.snapshot()
        self.assertFalse(snap["stage"]["online"])
        self.assertFalse(snap["stage"]["connected"])
        # 控制面断开（热回滚）不改变已连接的媒体状态：等页面重新 hello 声明。
        self.assertEqual(snap["avatar"]["conn"], "connected")
        self.assertEqual(snap["avatar"]["sessionid"], "same")
        self.assertIsNotNone(snap["stage"]["viewport"])
        self.assertFalse(snap["avatar"]["video"]["presented"])
        # hold 证明作废；bridge 离线时 marker 本来也不会给 hold。
        self.assertIsNone(self.state.held_stage_intent("same"))

    async def test_new_hello_without_viewport_does_not_inherit_old_viewport(self):
        self.state.update_stage_hello({
            "page": "index.html", "sessionid": "old", "conn": "connected",
            "viewport": {"width": 1920, "height": 1080, "visible": False},
        })
        self.assertEqual(self.state.snapshot()["stage"]["viewport"]["width"], 1920)
        self.assertTrue(self.state.stage_viewport_hidden())

        # 新 hello 不带 viewport：按“未知”处理，不能沿用旧值。
        self.state.update_stage_hello({"page": "index.html", "sessionid": "new"})
        self.assertIsNone(self.state.snapshot()["stage"]["viewport"])
        self.assertFalse(self.state.stage_viewport_zero())
        self.assertFalse(self.state.stage_viewport_hidden())

        # 新 hello 带了新 viewport：以新页面为准。
        self.state.update_stage_hello({
            "page": "index.html", "sessionid": "new", "conn": "connected",
            "viewport": {"width": 1280, "height": 720, "visible": True},
        })
        self.assertEqual(self.state.snapshot()["stage"]["viewport"]["width"], 1280)

    # ─── PR60 既有契约：接收端断开时保留 proof ─────────────────────
    async def test_presented_false_keeps_prior_proof_for_stage_reconnect(self):
        await self._prime_presented()
        self.assertIsNotNone(self.state.held_stage_intent("same"))

        # 媒体接收端断开后舞台页仍在线：保留证明，让页面刷新/重连快速接回；
        # 无限续命的风险由 rtc_manager 的复核上限兜底。
        self.state.update_stage_status({
            "sessionid": "same", "conn": "idle",
            "video": {"presented": False, "width": 160, "height": 160,
                      "last_frame_age_ms": 50},
        })
        self.assertIsNotNone(self.state.held_stage_intent("same"))
        self.assertFalse(self.state.snapshot()["avatar"]["video"]["presented"])

        # 页面离线（控制面不在）后 proof 才作废。
        self.state.set_stage_online(False)
        self.assertIsNone(self.state.held_stage_intent("same"))

    # ─── hold 复核上限 ──────────────────────────────────────────────
    async def _manager_with_hold(self):
        await self._prime_presented()
        bridge = self._bridge()
        self._patch_runner()
        mgr = RTCManager(SimpleNamespace(stun=""))
        mgr.close_session = AsyncMock()
        mgr.stage_hold_marker = lambda sid: _stage_hold_marker(self.state, bridge, sid)
        sessions_patch = patch.object(session_manager, "sessions", {"same": object()})
        sessions_patch.start()
        self.addCleanup(sessions_patch.stop)
        hold = mgr._read_stage_hold("same")
        self.assertIsNotNone(hold)
        return mgr, hold

    async def test_hold_recheck_count_limit_releases_session(self):
        mgr, hold = await self._manager_with_hold()
        mgr._hold_rechecks["same"] = {
            "started": time.monotonic(),
            "count": STAGE_HOLD_MAX_RECHECKS - 1,
        }
        await mgr._release_if_idle("same", hold=hold)
        mgr.close_session.assert_awaited_once_with("same")
        self.assertNotIn("same", mgr._hold_rechecks)

    async def test_hold_recheck_total_time_limit_releases_session(self):
        mgr, hold = await self._manager_with_hold()
        mgr._hold_rechecks["same"] = {
            "started": time.monotonic() - STAGE_HOLD_MAX_SEC - 1,
            "count": 1,
        }
        await mgr._release_if_idle("same", hold=hold)
        mgr.close_session.assert_awaited_once_with("same")
        self.assertNotIn("same", mgr._hold_rechecks)


if __name__ == "__main__":
    unittest.main()
