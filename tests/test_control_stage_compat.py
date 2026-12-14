"""Read-only stage presence compatibility, with both real WS handlers on loopback."""
import asyncio
import os
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.control_routes import CONTROL_HUB, setup_control_routes
from server.show_routes import SHOW_STAGE, setup_show_routes
from server.show_state import ShowState, STAGE_STALE_SEC


class ControlStageCompat(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.auth = {"X-Control-Token": "fixture-control"}
        for mocked in (
            patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "fixture-control"}),
            patch("server.control_routes._host_snapshot", return_value=None),
        ):
            mocked.start()
            self.addCleanup(mocked.stop)
        self.now = 10_000_000
        self.app = web.Application()
        setup_control_routes(self.app)
        self.state = ShowState(state_path="", audit_path="", clock=lambda: self.now)
        setup_show_routes(self.app, state=self.state)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def socket(self, path):
        ws = await self.client.ws_connect(path, headers=self.auth)
        self.addAsyncCleanup(ws.close)
        hello = await ws.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        return ws

    async def stage(self, path="/api/control/state"):
        async with self.client.get(path, headers=self.auth) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            return (await response.json())["data"]["stage"]

    async def test_primary_viewer_and_disconnect(self):
        viewer = await self.socket("/api/show/ws?role=display")
        self.assertFalse((await self.stage())["online"])
        primary = await self.socket("/api/show/ws?role=operator&page=index&owner=primary")
        self.assertTrue((await self.stage("/api/show/state"))["online"])
        for _ in range(3):
            stage = await self.stage()
            self.assertTrue(stage["online"])
            self.assertEqual(stage["source"], "show")
            self.assertEqual(stage["status"], "online")
            self.assertFalse(stage["legacy_online"])
            self.assertTrue(stage["deprecated"])
            self.assertEqual(stage["replacement"], "/api/show/state")
            self.now += 1000
        await primary.close()
        self.assertFalse(viewer.closed)
        self.assertFalse((await self.stage("/api/show/state"))["online"])
        self.assertFalse((await self.stage())["online"])

    async def test_freshness_not_just_socket_or_rounded_age(self):
        await self.socket("/api/show/ws?role=stage&page=index")
        self.now += int(STAGE_STALE_SEC * 1000)
        self.assertTrue((await self.stage())["online"])
        self.now += 1
        self.assertTrue((await self.stage("/api/show/state"))["connected"])
        stale = await self.stage()
        self.assertFalse(stale["online"])
        self.assertEqual(stale["status"], "stale")
        self.assertTrue(stale["connected"])
        self.assertTrue(stale["stale"])
        self.state.update_stage_status({"page": "index.html"})
        self.assertTrue((await self.stage())["online"])
        self.now -= 1  # negative age: clock has moved backwards
        unknown = await self.stage()
        self.assertFalse(unknown["online"])
        self.assertEqual(unknown["status"], "unknown")
        self.assertFalse(unknown["stale"])
        self.assertIsNone(unknown["age_sec"])
        self.state.set_stage_online(False)  # primary send error before WS cleanup
        self.assertFalse((await self.stage())["online"])

    async def test_old_channel_fallback_and_coexistence(self):
        legacy = await self.socket("/api/control/ws?role=stage")
        await legacy.send_json({"type": "hello", "data": {"page": "old-index"}})
        self.assertEqual((await legacy.receive_json(timeout=2))["type"], "registered")
        old = await self.stage()
        self.assertEqual(old["source"], "control")
        self.assertTrue(old["online"])
        self.assertTrue(old["legacy_online"])
        self.assertEqual(old["state"]["page"], "old-index")
        primary = await self.socket("/api/show/ws?role=operator&page=index")
        self.now += 15_000
        mixed = await self.stage()
        self.assertEqual(mixed["source"], "show")
        self.assertEqual(mixed["age_sec"], 15)
        self.assertFalse(mixed["online"])  # a fresh old channel cannot mask a stale primary
        self.assertTrue(mixed["legacy_online"])
        self.assertEqual(mixed["state"], {})
        await primary.close()
        self.assertEqual((await self.stage())["source"], "control")
        self.assertTrue((await self.stage())["online"])

    async def test_detached_legacy_details_do_not_follow_show_channel(self):
        legacy = await self.socket("/api/control/ws?role=stage")
        await legacy.send_json({"type": "hello", "data": {"page": "old-index"}})
        self.assertEqual((await legacy.receive_json(timeout=2))["type"], "registered")
        hub = self.app[CONTROL_HUB]
        hub.frame_bytes = b"old-frame"
        hub.frame_size = (192, 108)
        hub.captions.append({"text": "legacy-only"})
        hub.commands.append({"action": "ping"})
        prior = await self.stage()
        self.assertTrue(prior["frame"]["available"])
        self.assertTrue(prior["captions"] and prior["commands"])
        await legacy.close()
        for connected in (False, True):
            if connected:
                await self.socket("/api/show/ws?role=operator&page=index.html")
            async with self.client.get("/api/control/state", headers=self.auth) as response:
                data = (await response.json())["data"]
            self.assertIsNone(data["media"])
            stage = data["stage"]
            self.assertEqual(stage["source"], "show")
            self.assertEqual(stage["online"], connected)
            self.assertFalse(stage["legacy_online"])
            self.assertFalse(stage["frame"]["available"])
            self.assertEqual(stage["state"], {})
            self.assertEqual(stage["captions"], [])
            self.assertEqual(stage["commands"], [])

    async def test_new_primary_must_identify_as_stage(self):
        known = await self.socket("/api/show/ws?role=operator&page=index")
        self.assertTrue((await self.stage())["online"])
        await known.close()
        self.assertEqual((await self.stage("/api/show/state"))["page"], "index")
        unknown = await self.socket("/api/show/ws?role=operator")
        for expected_page in (None, "host.html", "index.html"):
            if expected_page:
                await unknown.send_json({"type": "hello", "data": {"page": expected_page}})
                for _ in range(20):
                    if (await self.stage("/api/show/state"))["page"] == expected_page:
                        break
                    await asyncio.sleep(0.01)
            self.assertEqual((await self.stage("/api/show/state"))["page"], expected_page)
            fresh = expected_page == "index.html"
            stage = await self.stage()
            self.assertEqual(stage["online"], fresh)
            self.assertEqual(stage["status"], "online" if fresh else "unknown")

    async def test_read_only_no_credentials_media_or_command_bridge(self):
        await self.socket("/api/show/ws?role=operator&page=index")
        self.state.update_stage_hello({"sessionid": "fixture-show-only"})
        self.state.add_caption({"text": "fixture-show-caption"})
        response = await self.client.get("/api/control/state")
        self.assertEqual(response.status, 401)
        self.assertNotIn("data", await response.json())
        with patch.object(self.state, "snapshot", side_effect=AssertionError("full show read")):
            stage = await self.stage()
        self.assertTrue(stage["online"])
        self.assertEqual(stage["state"], {})
        self.assertEqual(stage["captions"], [])
        self.assertEqual(stage["commands"], [])
        self.assertFalse(stage["frame"]["available"])
        self.assertIsNone(self.app[CONTROL_HUB].stage_ws)
        self.assertEqual(self.app[CONTROL_HUB].stage, {})
        response = await self.client.post("/api/control/command", headers=self.auth, json={"action": "ping"})
        self.assertEqual(response.status, 409)
        self.assertFalse(self.app[SHOW_STAGE].pending)
