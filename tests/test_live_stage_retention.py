"""Active host lifetime vs temporary loss of its last primary-stage media receiver."""
import asyncio
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from server.rtc_manager import RTCManager
from server.session_manager import session_manager
from server.show_routes import SHOW_STAGE, setup_show_routes
from server.show_state import ShowCommandError, ShowState


class LiveStageRetention(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mgr = RTCManager(SimpleNamespace(stun=""))
        self.mgr.detach_grace = self.mgr.meeting_grace = .02
        self.mgr.close_session = AsyncMock()
        self.state = ShowState(state_path="", audit_path="")
        app = web.Application()
        app["rtc_manager"] = self.mgr
        setup_show_routes(app, state=self.state)
        self.bridge = app[SHOW_STAGE]
        self.bridge.stage_ws = SimpleNamespace(closed=False)
        self.bridge.media_key, self.bridge.stage_owner = "test-only", "primary"
        self.state.set_stage_online(True)
        self.seq = 0
        self.runner = SimpleNamespace(brain=SimpleNamespace(state="discussing", sessionid="same"), started_at=10)
        # Python 3.10 没有 TestCase.enterContext（3.11 才有）；这里手动 start/stop。
        runner_patch = patch.dict(sys.modules, {"host.runner": SimpleNamespace(
            runner=self.runner, LIVE_STATES=("discussing", "closing"))})
        runner_patch.start()
        self.addCleanup(runner_patch.stop)
        sessions_patch = patch.object(session_manager, "sessions",
                                      {"same": object(), "other": object()})
        sessions_patch.start()
        self.addCleanup(sessions_patch.stop)
        self.lease = (await self.cmd("lease_acquire"))["lease_id"]
        await self.cmd("avatar_start")
        self.present()

    async def cmd(self, action):
        self.seq += 1
        payload = {"command_id": str(self.seq), "action": action, "actor":"director", "args":{}}
        if action != "lease_acquire":
            payload.update(lease_id=self.lease, expected_revision=self.state.snapshot()["revision"])
        return await self.state.execute(payload)

    def present(self, sid="same", width=160):
        self.state.update_stage_status({"sessionid": sid, "conn":"connected",
            "video":{"presented":True, "width":width, "height":width}})

    async def detach(self, sid="same", role="stage", connected=True, viewer="browser"):
        peer = Mock(close=AsyncMock())
        self.mgr.pcs.add(peer)
        self.mgr.pcs_by_session[sid] = {peer}
        self.mgr._viewer_ids[peer] = viewer
        self.mgr._viewer_roles[peer] = role
        self.mgr._peer_connected[peer] = connected
        self.addCleanup(self.mgr._cancel_release, sid)
        await self.mgr._detach_peer(sid, peer)

    async def expire(self):
        await asyncio.sleep(.07)

    async def test_last_stage_receiver_retained_for_same_running_host(self):
        self.state.update_stage_status({"sessionid":None,"conn":"idle"})
        await self.detach()
        await self.expire()
        self.mgr.close_session.assert_not_awaited()
        timer = self.mgr._release_timers["same"]
        self.assertTrue(59 < timer.when() - asyncio.get_running_loop().time() <= 60)

    async def test_director_lease_release_does_not_end_media_or_keep_control(self):
        await self.detach()
        await self.cmd("lease_release")
        self.assertIsNone(self.state.active_lease())
        with self.assertRaises(ShowCommandError):
            await self.cmd("avatar_stop")
        await self.expire()
        self.mgr.close_session.assert_not_awaited()

    async def test_end_during_hold_releases_and_cancels_recheck(self):
        await self.detach()
        await self.expire()
        self.mgr.close_session.assert_not_awaited()
        self.runner.brain.state = "closed"
        await self.cmd("avatar_stop")
        self.mgr.notice_meeting_change("same", live=False)
        await self.expire()
        self.mgr.close_session.assert_awaited_once_with("same")
        self.assertNotIn("same", self.mgr._release_timers)

    async def test_new_intent_reusing_sid_does_not_inherit(self):
        old = self.mgr.stage_hold_marker("same")
        self.assertIsNotNone(old)
        await self.detach()
        self.runner.brain = SimpleNamespace(state="discussing", sessionid="same")
        # A new start on the same socket and SID cannot inherit a prior hold.
        await self.cmd("avatar_stop")
        await self.cmd("avatar_start")
        self.present()
        new = self.mgr.stage_hold_marker("same")
        self.assertIsNotNone(new)
        self.assertNotEqual(new, old)
        await self.expire()
        self.mgr.close_session.assert_awaited_once_with("same")
        self.assertNotIn("same", self.mgr._release_timers)

    async def test_no_hold_after_explicit_stop_even_if_host_is_running(self):
        await self.detach()
        await self.cmd("avatar_stop")
        await self.expire()
        self.mgr.close_session.assert_awaited_once_with("same")

    async def test_stage_permission_loss_releases(self):
        await self.detach()
        self.bridge.media_key = ""
        await self.expire()
        self.mgr.close_session.assert_awaited_once_with("same")

    async def test_stage_holds_only_its_presented_sid_independently_of_host_identity(self):
        # A live stage can precede the meeting. Only the presented stage SID
        # qualifies; a host change neither extends the cap nor grants a new SID.
        for host_sid in (None, "other", "same"):
            with self.subTest(host_sid=host_sid):
                self.runner.brain = (SimpleNamespace(state="discussing", sessionid=host_sid)
                                     if host_sid else None)
                await self.detach()
                await self.expire()
                self.mgr.close_session.assert_not_awaited()
                self.assertIsNone(self.mgr.stage_hold_marker("other"))
                self.assertEqual(set(self.mgr._release_timers), {"same"})
                self.assertEqual(self.mgr._hold_rechecks["same"]["count"], 1)
                self.mgr._cancel_release("same")

    async def test_unconfirmed_or_other_primary_never_qualifies(self):
        for setup in (lambda: self.present(width=2),lambda: self.present(sid="other")):
            self.state.set_stage_online(True)
            setup()
            await self.detach()
            await self.expire()
            self.mgr.close_session.assert_awaited_once_with("same")
            self.mgr.close_session.reset_mock()
        self.present()
        await self.detach()
        # Even two equal-looking wrappers are different primary connections.
        self.bridge.stage_ws = SimpleNamespace(closed=False)
        await self.expire()
        self.mgr.close_session.assert_awaited_once_with("same")

    async def test_preview_unconnected_and_nonbrowser_untouched(self):
        for role, connected, viewer in (("viewer",True,"a"),("stage",False,"a"),("stage",True,"")):
            await self.detach(role=role, connected=connected, viewer=viewer)
            await self.expire()
            self.mgr.close_session.assert_awaited_once_with("same")
            self.mgr.close_session.reset_mock()
