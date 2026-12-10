"""A bounded control outage is not a stage change, nor a grant for a new receiver."""
import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from server import show_routes
from server.show_routes import StageBridge
from server.show_state import ShowState
from server.stage_media import StageViewer


class ControlGap(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = ShowState(state_path="", audit_path="")
        self.bridge = StageBridge(self.state)
        self.old = SimpleNamespace(closed=False, close=AsyncMock())
        self.new = SimpleNamespace(closed=False, close=AsyncMock())
        await self.bridge.attach(self.old, owner="stage")
        self.original = self.bridge.media_key
        self.viewer = StageViewer()
        self.viewer.control_ws = self.old
        self.viewer.programme_sid = "a-run"
        self.viewer.last_video_send = time.monotonic()
        self.bridge.media_viewer = self.viewer
        lease = await self.state.execute({"actor":"desk","action":"lease_acquire","command_id":"lease"})
        self.lease = lease["lease_id"]
        await self.apply("avatar_start")
        self.state.update_stage_status({"sessionid":"a-run","conn":"connected",
             "video":{"presented":True,"width":160,"height":90}})
        self.addAsyncCleanup(self.clean_up)

    async def clean_up(self):
        await self.bridge._release_media_hold(self.bridge._media_hold)

    async def apply(self, action, **args):
        return await self.state.execute({"actor":"desk","action":action,"command_id":action,
            "lease_id":self.lease,"expected_revision":self.state.snapshot()["revision"], "args":args},
            deliver=self.bridge if self.bridge and not self.bridge.online() else None)

    async def disconnect(self):
        await self.bridge.detach(self.old)
        self.assertFalse(self.bridge.online())
        self.assertEqual(self.bridge.media_key, "")

    async def test_old_document_recovers_old_media_not_old_control_key(self):
        await self.disconnect()
        self.assertFalse(self.viewer.closed.is_set())
        await self.bridge.attach(self.new, owner="stage")
        self.assertNotEqual(self.original,self.bridge.media_key)
        await self.bridge._return_media(self.new,self.original)
        self.assertIs(self.viewer.control_ws,self.new)
        self.assertFalse(self.viewer.closed.is_set())

    async def test_fresh_document_with_copied_session_storage_cannot_continue_old_media(self):
        await self.disconnect()
        await self.bridge.attach(self.new, owner="stage")
        await self.bridge._return_media(self.new, None)
        self.assertTrue(self.viewer.closed.is_set())

    async def test_unrelated_tab_waits_for_current_receiver_then_explicit_stop_allows_replacement(self):
        await self.disconnect()
        self.assertFalse(await self.bridge.attach(self.new, owner="next"))
        self.assertFalse(self.viewer.closed.is_set())
        await self.apply("avatar_stop")
        self.assertTrue(self.viewer.closed.is_set())
        self.assertTrue(await self.bridge.attach(self.new, owner="next"))
        self.assertIs(self.bridge.stage_ws,self.new)

    async def test_no_control_return_expires_once(self):
        with patch.object(show_routes,"MEDIA_CONTROL_GRACE_SEC", .03):
            await self.disconnect()
        await asyncio.wait_for(self.viewer.closed.wait(), .6)
        self.assertIsNone(self.bridge._media_hold)

    async def test_no_recent_real_video_no_grace(self):
        self.viewer.last_video_send -= 60
        await self.disconnect()
        self.assertTrue(self.viewer.closed.is_set())

    async def test_panic_during_outage_closes_without_automatic_resume(self):
        await self.disconnect()
        await self.apply("panic")
        self.assertTrue(self.viewer.closed.is_set())
        self.assertTrue(self.viewer.control_gap_stopped)

    async def test_stop_during_outage_closes_without_automatic_resume(self):
        await self.disconnect()
        await self.apply("avatar_stop")
        self.assertTrue(self.viewer.closed.is_set())
        self.assertTrue(self.viewer.control_gap_stopped)

    async def test_mute_during_outage_closes_without_automatic_resume(self):
        await self.disconnect()
        await self.apply("audio_set", muted=True)
        self.assertTrue(self.viewer.closed.is_set())
        self.assertTrue(self.viewer.control_gap_stopped)

    async def test_finished_meeting_does_not_keep_an_uncontrolled_stream(self):
        await self.disconnect()
        await show_routes._clear_meeting_show(self.state,self.bridge)
        self.assertTrue(self.viewer.closed.is_set())
        self.assertTrue(self.viewer.control_gap_stopped)
