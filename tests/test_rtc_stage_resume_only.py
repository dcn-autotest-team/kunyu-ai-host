"""RTC strict recovery: a lost receiver is not permission to build another programme."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from server import rtc_manager as rtc
from server.session_manager import session_manager


class StageRTCResumeOnly(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mgr = rtc.RTCManager(SimpleNamespace(stun=""))
        self.avatar = SimpleNamespace(opt=SimpleNamespace(REF_FILE="original"))
        sessions = patch.object(session_manager, "sessions", {"same": self.avatar})
        sessions.start()
        self.addCleanup(sessions.stop)
        active = patch.object(self.mgr, "_meeting_active_session", return_value="same")
        active.start()
        self.addCleanup(active.stop)

    async def request(self, **overrides):
        body = {"type": "offer", "sdp": "v=0", "role": "stage", "resume": "same", "viewer_id": "test"}
        req = Mock(json=AsyncMock(return_value=dict(body, **overrides)))
        return await self.mgr.handle_stage_resume(req)

    async def test_rejected_sid_and_ended_programme_never_allocate_or_attach(self):
        with patch.object(self.mgr, "_browser_session", new_callable=AsyncMock) as generic, \
                patch.object(self.mgr, "_create_pc_and_answer", new_callable=AsyncMock) as attach:
            for body, status in [({"resume":"other"},409), ({"resume":""},400), ({"new_session":True},400),
                                 ({"refaudio":"new"},400), ({"role":"host"},400)]:
                self.assertEqual((await self.request(**body)).status,status)
            self.mgr._closing_sessions["same"] = object()
            self.assertEqual((await self.request()).status,409)
            generic.assert_not_awaited()
            attach.assert_not_awaited()

    async def test_valid_sid_attaches_only_to_old_avatar_even_with_pending_settings(self):
        pc = Mock(localDescription=SimpleNamespace(sdp="answer",type="answer"))
        with patch.object(self.mgr, "_browser_session", new_callable=AsyncMock) as generic, \
                patch.object(self.mgr, "_replace_browser_peers", new_callable=AsyncMock) as evict, \
                patch.object(self.mgr, "_programme_voice_now", return_value="pending") as voice, \
                patch.object(self.mgr, "_create_pc_and_answer", AsyncMock(return_value=pc)) as attach:
            response = await self.request()
            self.assertEqual(response.status,200)
            data = json.loads(response.text)
            self.assertEqual((data["sessionid"],data["voice"]),("same","original"))
            self.assertIs(attach.await_args.args[0],self.avatar)
            self.assertEqual(attach.await_args.args[1],"same")
            generic.assert_not_awaited()
            evict.assert_not_awaited()
            voice.assert_not_called()
