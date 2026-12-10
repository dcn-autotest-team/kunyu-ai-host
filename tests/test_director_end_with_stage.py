"""Only a confirmed director end controls the stage, never watcher/transport loss."""
import asyncio
import os
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from server import host_routes, show_routes
from server.show_state import ShowState


class DirectorEndTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.state = ShowState(str(root/"state"), str(root/"audit"))
        self.dispatched = []
        self.online = True
        self.bridge = SimpleNamespace(online=lambda: self.online,
                                      push_state=lambda s: True, send_command=self.dispatch)
        self.brain = SimpleNamespace(state="discussing")
        self.enter, self.resume = threading.Event(), threading.Event()
        self.resume.set()
        self.calls = 0
        self.runner = SimpleNamespace(brain=self.brain, started_at=100.25, stop=self.stop)
        p = patch.object(host_routes, "runner", self.runner)
        p.start(); self.addCleanup(p.stop)
        p = patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "fake-local-test"})
        p.start(); self.addCleanup(p.stop)
        app = web.Application()
        app[show_routes.SHOW_STAGE] = self.bridge
        app[show_routes.SHOW_STATE] = self.state
        host_routes.setup_host_routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.lease = (await self.act("lease_acquire"))["lease_id"]
        await self.act("avatar_start")

    def dispatch(self, action, _args, _revision):
        self.dispatched.append((action, self.brain.state))
        return {"acked": True, "stage_online": True, "delivered": True}

    def stop(self):
        self.calls += 1
        self.enter.set()
        if not self.resume.wait(3):
            raise TimeoutError("test did not release closing speech")
        self.brain.state = "closed"
        self.runner.started_at = None
        return {"sessionid": "test-stage"}

    async def act(self, action, **args):
        return await self.state.execute({"action": action, "actor": "director",
            "command_id": uuid.uuid4().hex, "lease_id": getattr(self, "lease", None),
            "expected_revision": self.state.snapshot()["revision"], "args": args},
            deliver=self.bridge)

    def payload(self):
        return {"lease_id": self.lease, "expected_revision": self.state.snapshot()["revision"],
                "expected_started_at": self.runner.started_at}

    async def post(self, body, token="fake-local-test"):
        async with self.client.post("/api/host/end-with-stage", json=body,
                                    headers={"X-Control-Token": token}) as r:
            return r.status, await r.json()

    async def start_slow_close(self):
        self.resume.clear()
        self.addCleanup(self.resume.set)
        closing = asyncio.create_task(self.post(self.payload()))
        self.assertTrue(await asyncio.to_thread(self.enter.wait, 2))
        return closing

    def desired(self):
        return self.state.snapshot()["avatar"]["desired"]

    async def test_only_explicit_end_releases_the_current_lease(self):
        old = self.lease
        await self.act("avatar_stop")
        self.assertEqual(self.state.active_lease()["id"], old)
        await self.act("avatar_start")
        status, data = await self.post(self.payload())
        self.assertEqual(status, 200, data)
        self.assertIsNone(self.state.active_lease())
        new = (await self.state.execute({"action":"lease_acquire", "actor":"next",
                   "command_id":uuid.uuid4().hex}))["lease_id"]
        self.assertNotEqual(new, old)
        self.assertEqual(self.desired(), "disconnected")

    async def test_new_lease_during_stop_ack_is_not_released_by_old_end(self):
        entered, go = asyncio.Event(), asyncio.Event()
        async def ack(action, args, revision):
            if action == "avatar_stop":
                entered.set()
                await go.wait()
            return self.dispatch(action, args, revision)
        self.bridge.send_command = ack
        finishing = asyncio.create_task(self.post(self.payload()))
        await asyncio.wait_for(entered.wait(), 2)
        successor = (await self.act("lease_takeover", expected_lease_id=self.lease))["lease_id"]
        go.set()
        await finishing
        self.assertEqual(self.state.active_lease()["id"], successor)

    async def test_closing_speech_finishes_before_stage_stop_even_if_programme_changes(self):
        closing = await self.start_slow_close()
        self.assertEqual("connected", self.desired())
        await self.act("captions_set", visible=False)
        self.resume.set()
        status, data = await closing
        self.assertEqual(200, status)
        self.assertTrue(data["data"]["host_ended"])
        self.assertFalse(data["data"]["stage"]["degraded"])
        self.assertEqual(("avatar_stop","closed"), self.dispatched[-1])
        self.assertEqual("disconnected", self.desired())

    async def test_no_token_bad_lease_revision_and_stale_run_have_no_effect(self):
        orig = self.payload()
        for payload, token, expected in [
                (orig, "invalid", 401), ({**orig, "lease_id": "no"}, "fake-local-test", 403),
                ({**orig, "expected_revision": -1}, "fake-local-test", 409),
                ({**orig, "expected_started_at": 12}, "fake-local-test", 409),
                ({**orig, "expected_started_at": None}, "fake-local-test", 409),
                ({**orig, "expected_started_at": True}, "fake-local-test", 400),
                ({k:v for k,v in orig.items() if k!="expected_started_at"}, "fake-local-test", 400)]:
            with self.subTest(payload=payload, code=expected):
                self.assertEqual(expected, (await self.post(payload, token))[0])
        self.assertEqual(0, self.calls)
        self.assertEqual("connected", self.desired())

    async def test_stage_only_offline_cancels_intent_without_claiming_delivery(self):
        self.runner.brain = self.runner.started_at = None
        self.online = False
        status, data = await self.post(self.payload())
        self.assertEqual(200, status)
        self.assertFalse(data["data"]["host_ended"])
        self.assertTrue(data["data"]["stage"]["degraded"])
        self.assertFalse(data["data"]["stage"]["ack"]["acked"])
        self.assertEqual(0, self.calls)
        self.assertEqual("disconnected", self.desired())

    async def test_newer_media_intent_during_close_wins(self):
        closing = await self.start_slow_close()
        await self.act("avatar_reconnect")
        self.resume.set()
        status, data = await closing
        self.assertEqual(409, status)
        self.assertTrue(data["data"]["host_ended"])
        self.assertEqual("connected", self.desired())
        self.assertNotIn("avatar_stop", [x for x, _ in self.dispatched])

    async def test_lease_transfer_while_closing_cannot_stop_new_owners_stage(self):
        closing = await self.start_slow_close()
        await self.act("lease_takeover", expected_lease_id=self.lease)
        self.resume.set()
        status, data = await closing
        self.assertEqual(403, status)
        self.assertTrue(data["data"]["host_ended"])
        self.assertEqual("connected", self.desired())

    async def test_watcher_manual_host_only_close_and_release_never_stop_media(self):
        self.assertEqual("connected", self.desired())
        async with self.client.post("/api/host/close", json={}) as r:
            self.assertEqual(200, r.status)
        watcher = show_routes.MeetingEndWatcher(("discussing",))
        historical = SimpleNamespace(state="discussing")
        watcher.observe(historical)
        historical.state = "closed"
        self.assertTrue(watcher.observe(historical))
        await show_routes._clear_meeting_show(self.state, self.bridge)
        await self.act("lease_release")
        self.assertEqual("connected", self.desired())

    async def test_old_stop_must_not_reach_new_media_while_state_is_pushed(self):
        entered, resume = asyncio.Event(), asyncio.Event()
        async def push(snapshot):
            if snapshot["avatar"]["desired"] == "disconnected":
                entered.set()
                await resume.wait()
            return True
        self.bridge.push_state = push
        stopping = asyncio.create_task(self.post(self.payload()))
        await asyncio.wait_for(entered.wait(), 2)
        await self.act("avatar_start")
        resume.set()
        status, data = await stopping
        self.assertEqual(409, status)
        self.assertTrue(data["data"]["host_ended"])
        self.assertNotIn("avatar_stop", [x for x, _ in self.dispatched])
        self.assertEqual("connected", self.desired())
