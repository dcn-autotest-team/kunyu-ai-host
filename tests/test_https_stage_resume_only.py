"""Strict recovery is an existing-programme attach, not a new browser session."""
import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from server.rtc_manager import RTCManager, session_manager
from server.show_routes import SHOW_STAGE
from server.stage_media import GATE, PROTOCOL, StageMediaGate, StageViewer, media_ticket, media_ws


class StrictStageResume(unittest.IsolatedAsyncioTestCase):
    async def test_expired_or_changed_programme_cannot_create_or_join(self):
        mgr = RTCManager(SimpleNamespace())
        with patch.object(session_manager, "sessions", {"new": object()}), \
             patch.object(mgr, "_browser_session", new_callable=AsyncMock) as generic, \
             patch.object(mgr, "_track_peer") as track:
            for sid in ("old", ""):
                with self.assertRaises(LookupError):
                    await mgr.open_stage_stream(StageViewer(), "viewer", sid, True)
            generic.assert_not_awaited()
            track.assert_not_called()

    async def test_valid_resume_preserves_render_and_does_not_evict_existing_viewer(self):
        mgr = RTCManager(SimpleNamespace())
        avatar = SimpleNamespace(opt=SimpleNamespace(REF_FILE="voice"))
        stage = StageViewer()
        other = StageViewer()
        video, audio = Mock(kind="video"), Mock(kind="audio")
        relay = Mock()
        relay.subscribe.side_effect = lambda track, buffered=False: track
        mgr._programs["same"] = {"avatar": avatar, "player": SimpleNamespace(video=video, audio=audio), "relay": relay}
        mgr.pcs_by_session["same"] = {other}
        with patch.object(session_manager, "sessions", {"same": avatar}), \
             patch.object(mgr, "_browser_session", new_callable=AsyncMock) as generic, \
             patch.object(mgr, "_setup_datachannel"), patch.object(mgr, "_replace_browser_peers", new_callable=AsyncMock) as evict:
            sid, info = await mgr.open_stage_stream(stage, "viewer", "same", True)
            self.assertEqual((sid, info["voice"], info["viewer_count"]), ("same", "voice", 2))
            self.assertEqual(mgr.pcs_by_session["same"], {other, stage})
            self.assertFalse(other.closed.is_set())
            generic.assert_not_awaited()
            evict.assert_not_awaited()
            await stage.close()

    async def asyncSetUp(self):
        app = web.Application()
        self.owner = SimpleNamespace(closed=False)
        self.bridge = SimpleNamespace(stage_ws=self.owner, media_key="fixture-key", online=lambda: True, media_viewer=None)
        app[SHOW_STAGE] = self.bridge
        app[GATE] = self.gate = StageMediaGate()
        app["rtc_manager"] = self.manager = AsyncMock()
        app.router.add_post("/ticket", media_ticket)
        app.router.add_get("/media", media_ws)
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()
        self.origin = str(self.client.make_url("/")).rstrip("/")
        self.headers = {"Origin": self.origin, "X-Kunyu-Stage": "fixture-key", "X-Control-Token": os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or ""}

    async def ticket(self, data):
        return await self.client.post("/ticket", headers=self.headers, json={"viewer_id": "viewer", **data})

    async def test_ticket_keeps_legacy_shape_but_strict_cannot_downgrade(self):
        normal = await (await self.ticket({"resume": ""})).json()
        self.assertEqual(set(normal), {"ticket"})
        self.assertEqual(self.gate.consume(normal["ticket"], self.owner, self.origin), ("viewer", ""))
        strict = await (await self.ticket({"resume": "same", "resume_only": True})).json()
        self.assertIs(strict["resume_only"], True)
        self.assertIsNone(self.gate.consume(strict["ticket"], object(), self.origin))
        self.assertEqual(self.gate.consume(strict["ticket"], self.owner, self.origin), ("viewer", "same", True))
        self.assertIsNone(self.gate.consume(strict["ticket"], self.owner, self.origin))

    async def test_ticket_rejects_missing_sid_and_non_boolean_mode(self):
        for data in ({"resume": "", "resume_only": True}, {"resume": "x", "resume_only": "yes"}):
            self.assertEqual((await self.ticket(data)).status, 400)

    async def test_control_socket_drop_closes_media_as_retryable_not_programme_end(self):
        data = await (await self.ticket({"resume": "same", "resume_only": True})).json()
        self.manager.open_stage_stream.return_value = ("same", {"sessionid": "same"})
        async def detach_control(ws, peer):
            self.bridge.media_key = ""
            await peer.close()
        with patch("server.stage_media._pump", detach_control):
            ws = await self.client.ws_connect("/media", protocols=[PROTOCOL, data["ticket"]], headers={"Origin": self.origin})
            await ws.receive_json(timeout=2)
            msg = await ws.receive(timeout=2)
            self.assertEqual((msg.type, msg.data), (WSMsgType.CLOSE, 1012))
            await ws.close()

    async def test_changed_programme_closes_ws_without_rerouting_or_leaking_gate(self):
        data = await (await self.ticket({"resume": "old", "resume_only": True})).json()
        self.manager.open_stage_stream.side_effect = LookupError("no longer current")
        ws = await self.client.ws_connect("/media", protocols=[PROTOCOL, data["ticket"]], headers={"Origin": self.origin})
        msg = await ws.receive(timeout=2)
        self.assertEqual((msg.type, msg.data), (WSMsgType.CLOSE, 1008))
        await ws.close()
        for _ in range(30):
            if not self.gate.busy:
                break
            await asyncio.sleep(.01)
        self.assertFalse(self.gate.busy)
        self.assertIsNone(self.bridge.media_viewer)
        self.assertEqual(self.manager.open_stage_stream.await_args.args[1:], ("viewer", "old", True))
        self.manager.close_stage_stream.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
