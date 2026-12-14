"""Race the real host/meeting API and ShowState on loopback, without media or microphones."""
import asyncio
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host import runner as runner_module
from server import host_routes, meeting_routes, show_routes
from server.meeting_registry import MeetingRegistry
from server.show_state import ShowState


A, B = "meeting_test_A", "meeting_test_B"


class HostCloseLifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.registry = MeetingRegistry(root=root / "registry")
        self.state = ShowState(str(root / "state"), str(root / "audit"))
        self.state.update_meeting({"instance_id": A, "state": "discussing", "running": True})
        self.events = []
        self.enter, self.release = threading.Event(), threading.Event()
        self.release.set()
        self.runner = SimpleNamespace(brain=self.brain(A, A), started_at=1, start=self.start,
                                      stop=self.stop, status=lambda: {"running": True})
        self.rtc = SimpleNamespace(ensure_program_session=AsyncMock(), close_session=AsyncMock(),
                                   notice_meeting_change=Mock(),
                                   current_program_session=lambda: A, close_program_session=AsyncMock())
        for stub in (patch.object(host_routes, "runner", self.runner),
                     patch.object(runner_module, "runner", self.runner),
                     patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": ""})):
            stub.start()
            self.addCleanup(stub.stop)

        self.arrivals = asyncio.Queue()

        @web.middleware
        async def arriving(request, handler):
            self.arrivals.put_nowait(request.path)
            return await handler(request)

        self.app = web.Application(middlewares=[arriving])
        self.app[show_routes.SHOW_STATE] = self.state
        self.bridge = SimpleNamespace(broadcast_state=AsyncMock())
        self.app[show_routes.SHOW_STAGE] = self.bridge
        self.app["rtc_manager"] = self.rtc
        host_routes.setup_host_routes(self.app)
        meeting_routes.setup_meeting_routes(self.app, self.registry, auto_live=False)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        # 记录在 app 启动之后再建：启动对账会把「启动前遗留的 live」当上一进程孤儿收盘
        # （#261），预置记录会被它正确吃掉，与本用例要测的「运行中关闭」无关。
        self.registry.create(instance_id=A, program_session_id=A)
        self.addAsyncCleanup(self.client.close)
        self.addCleanup(self.release.set)

    @staticmethod
    def brain(sid, iid):
        return SimpleNamespace(state="discussing", sessionid=sid, meeting_id=iid)

    def start(self, sid, _agenda, _mode, _wav, _device, iid, **_kwargs):
        self.events.append("start")
        self.runner.brain = self.brain(sid, iid)
        self.runner.started_at = 2
        return {"sessionid": sid, "meeting_id": iid}

    def stop(self):
        owner = self.runner.brain
        self.events.append("stop:enter")
        self.enter.set()
        if not self.release.wait(5):
            raise TimeoutError("slow close never released")
        owner.state = "closed"
        self.events.append("stop:exit")
        return {"sessionid": owner.sessionid, "meeting_id": owner.meeting_id}

    async def post(self, path, data=None):
        async with self.client.post("/api/" + path, json=data or {}) as response:
            return response.status, await response.text()

    async def queue(self, path, data=None):
        task = asyncio.create_task(self.post(path, data))
        self.assertEqual(await asyncio.wait_for(self.arrivals.get(), 2), "/api/" + path)
        return task

    async def race(self, next_path, duplicate):
        self.release.clear()
        closing = await self.queue("host/close")
        try:
            self.assertTrue(await asyncio.to_thread(self.enter.wait, 2))
            opening = await self.queue(next_path, {"sessionid": B} if next_path == "host/start" else {})
            again = await self.queue(duplicate)
            # A slow closing line may hold up the next meeting, but not the UI/status poll.
            async with self.client.get("/api/host/status", timeout=2) as status:
                self.assertEqual(status.status, 200)
            during = list(self.events)
        finally:
            self.release.set()
        results = await asyncio.wait_for(asyncio.gather(closing, opening, again), 4)
        self.assertEqual(during, ["stop:enter"])
        self.assertEqual([s for s, _ in results], [200, 200, 409], results)
        self.assertEqual(self.events, ["stop:enter", "stop:exit", "start"])
        iid = self.runner.brain.meeting_id
        self.assertNotEqual(iid, A)
        self.assertEqual(self.registry.get(A)["state"], "closed")
        self.assertEqual(self.registry.get(iid)["state"], "live")
        self.assertEqual(self.state.meeting_instance_id(), iid)
        self.assertTrue(self.state.snapshot()["meeting"]["running"])
        return iid

    async def test_duplicate_close_queued_behind_legacy_start_cannot_stop_successor(self):
        await self.race("host/start", "host/close")

    async def test_duplicate_stop_cannot_end_new_instance_reusing_stage_session(self):
        iid = await self.race("meeting/start", "host/stop")
        self.assertEqual(self.runner.brain.sessionid, A)
        self.assertEqual((await self.post("host/close"))[0], 200)
        self.assertEqual(self.registry.get(iid)["state"], "closed")
        self.assertEqual(self.state.meeting_instance_id(), iid)
        self.assertFalse(self.state.snapshot()["meeting"]["running"])
        self.rtc.close_program_session.assert_not_awaited()

    async def test_out_of_band_run_replacement_during_stop_closes_only_old_record(self):
        self.release.clear()
        closing = await self.queue("host/close")
        try:
            self.assertTrue(await asyncio.to_thread(self.enter.wait, 2))
            self.runner.brain = self.brain(B, B)
            self.registry.create(instance_id=B, program_session_id=B)
            self.state.update_meeting({"instance_id": B, "running": True, "state": "discussing"})
        finally:
            self.release.set()
        self.assertEqual((await closing)[0], 409)
        self.assertEqual(self.registry.get(A)["state"], "closed")
        self.assertEqual(self.registry.get(B)["state"], "live")
        self.assertEqual(self.state.meeting_instance_id(), B)
        self.assertTrue(self.state.snapshot()["meeting"]["running"])
        self.rtc.notice_meeting_change.assert_not_called()

    async def test_error_and_unconfirmed_close_allow_manual_retry_without_false_close(self):
        with patch.object(self.runner, "stop", side_effect=RuntimeError("synthetic")):
            self.assertEqual((await self.post("host/close"))[0], 500)
        with patch.object(self.runner, "stop", return_value={"sessionid": A}):
            self.assertEqual((await self.post("host/close"))[0], 409)
        self.assertTrue(self.state.snapshot()["meeting"]["running"])
        self.assertEqual(self.registry.get(A)["state"], "live")
        self.assertEqual((await asyncio.wait_for(self.post("host/stop"), 2))[0], 200)
        self.assertEqual((await self.post("host/close"))[0], 400)
        self.assertEqual(self.registry.get(A)["state"], "closed")
        self.rtc.notice_meeting_change.assert_called_once_with(A, live=False)

    async def test_delayed_explicit_close_after_reopen_is_rejected(self):
        self.assertEqual((await self.post("host/stop"))[0], 200)
        self.assertEqual((await self.post("host/start", {"sessionid": B}))[0], 200)
        self.assertEqual((await self.post("host/close", {"sessionid": A}))[0], 409)
        self.assertEqual((await self.post("host/stop", {"instance_id": A}))[0], 409)
        self.assertEqual(self.events, ["stop:enter", "stop:exit", "start"])
        self.assertEqual(self.registry.get(B)["state"], "live")

    async def test_cancel_prepare_while_media_pending_does_not_block_or_start(self):
        self.assertEqual((await self.post("host/stop"))[0], 200)
        self.registry.prepare(instance_id=B)
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow_media(sid):
            entered.set()
            await asyncio.wait_for(release.wait(), 3)

        self.rtc.ensure_program_session.side_effect = slow_media
        opening = asyncio.create_task(self.post("meeting/start"))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            cancel = await asyncio.wait_for(self.post("meeting/close", {"instance_id": B}), 2)
            self.assertEqual(cancel[0], 200)
        finally:
            release.set()
        self.assertEqual((await opening)[0], 409)
        self.assertEqual(self.registry.get(B)["state"], "closed")
        self.assertEqual(self.events, ["stop:enter", "stop:exit"])

    async def test_setup_order_preserves_app_lock(self):
        app = web.Application()
        meeting_routes.setup_meeting_routes(app, self.registry, auto_live=False)
        lock = app[host_routes._lifecycle_lock]
        host_routes.setup_host_routes(app)
        self.assertIs(app[host_routes._lifecycle_lock], lock)
        self.assertIs(app[meeting_routes.LIFECYCLE_LOCK], lock)
        self.assertIsNot(self.app[host_routes._lifecycle_lock], lock)

    async def test_reopen_on_retained_picture_has_distinct_identity_and_keeps_history(self):
        self.assertEqual((await self.post("host/stop"))[0], 200)
        previous = self.registry.get(A)
        code, raw = await self.post("host/start", {"sessionid": A, "capture": "none"})
        self.assertEqual(code, 200)
        iid = json.loads(raw)["data"]["instance_id"]
        self.assertNotEqual(iid, A)
        self.assertEqual(self.registry.get(iid)["program_session_id"], A)
        self.assertEqual(self.registry.active()["instance_id"], iid)
        self.assertEqual(self.runner.brain.meeting_id, iid)
        self.assertEqual(self.state.meeting_instance_id(), iid)
        self.assertEqual((await self.post("meeting/close", {"instance_id": A}))[0], 409)
        self.assertEqual((await self.post("host/close", {"instance_id": A}))[0], 409)
        self.assertEqual((await self.post("host/stop", {"instance_id": A}))[0], 409)
        self.assertEqual((await self.post("host/stop", {"instance_id": iid}))[0], 200)
        self.assertEqual(self.registry.get(iid)["state"], "closed")
        self.assertEqual(self.registry.get(A), previous)
        self.assertEqual(self.events, ["stop:enter", "stop:exit", "start", "stop:enter", "stop:exit"])

    async def test_late_close_never_overwrites_newer_display(self):
        self.state.update_meeting({"instance_id": B, "state": "starting", "running": False})
        self.assertEqual((await self.post("host/close"))[0], 200)
        self.assertEqual(self.registry.get(A)["state"], "closed")
        self.assertEqual(self.state.meeting_instance_id(), B)
        self.assertEqual(self.state.snapshot()["meeting"]["state"], "starting")

    async def test_canceled_http_waiter_does_not_release_inflight_stop(self):
        self.release.clear()
        request = SimpleNamespace(app=self.app, can_read_body=False)
        closing = asyncio.create_task(host_routes.close_meeting(request))
        try:
            self.assertTrue(await asyncio.to_thread(self.enter.wait, 2))
            closing.cancel()
            opening = await self.queue("host/start", {"sessionid": B})
            self.assertTrue(self.app[host_routes._lifecycle_lock].locked())
            self.assertFalse(opening.done())
        finally:
            self.release.set()
        with self.assertRaises(asyncio.CancelledError):
            await closing
        self.assertEqual((await asyncio.wait_for(opening, 2))[0], 200)
        self.assertEqual(self.events, ["stop:enter", "stop:exit", "start"])
        self.assertEqual(self.registry.active()["instance_id"], B)

    async def test_rebind_after_reopen_never_changes_the_archived_run(self):
        await self.post("host/stop")
        previous = self.registry.get(A)
        await self.post("host/start", {"sessionid": A})
        iid = self.runner.brain.meeting_id

        def rebind(sid):
            self.runner.brain.sessionid = sid
            return {"sessionid": sid, "meeting_id": iid}

        self.runner.rebind = rebind
        with patch.object(self.registry, "find_by_program_session", return_value=previous):
            self.assertEqual((await self.post("host/rebind", {"sessionid": B}))[0], 200)
        self.assertEqual(self.registry.get(A), previous)
        self.assertEqual(self.registry.get(iid)["program_session_id"], B)
        self.assertEqual((await self.post("host/stop", {"instance_id": A}))[0], 409)
        self.assertEqual((await self.post("host/close", {"instance_id": iid}))[0], 200)
        self.assertEqual(self.registry.get(iid)["state"], "closed")

    async def test_slow_viewer_cannot_keep_the_lifecycle_lock_forever(self):
        self.bridge.broadcast_state.side_effect = asyncio.Event().wait
        with patch.object(show_routes, "ACK_TIMEOUT_SEC", .05), self.assertLogs("server.meeting_routes"):
            self.assertEqual((await asyncio.wait_for(self.post("host/close"), 2))[0], 200)
        self.bridge.broadcast_state.side_effect = None
        self.assertEqual((await asyncio.wait_for(self.post("host/start", {"sessionid": B}), 2))[0], 200)
        self.assertEqual(self.state.meeting_instance_id(), B)

    async def test_close_reconciles_orphan_live_record(self):
        """#261：host 已停、登记却还 live 时，close 必须补收盘而不是 400。"""
        self.runner.brain = SimpleNamespace(state="closed", sessionid=A, meeting_id=A)
        res = await self.client.post("/api/host/close", json={"instance_id": A, "sessionid": A})
        self.assertEqual(res.status, 200)
        doc = await res.json()
        self.assertTrue(doc["data"].get("reconciled"), doc)
        self.assertEqual(self.registry.get(A)["state"], "closed")
        self.assertIsNotNone(self.registry.get(A)["ended_at"])
        self.assertIsNone(self.registry.active())

    async def test_prepare_recovers_from_orphan_live_record(self):
        """#261：记录 live 但 runner 已 closed → prepare 先收盘再新建，不再永久 409。"""
        self.runner.brain = SimpleNamespace(state="closed", sessionid=A, meeting_id=A)
        res = await self.client.post("/api/meeting/prepare", json={})
        self.assertEqual(res.status, 200)
        doc = await res.json()
        self.assertEqual(doc["data"]["phase"], "starting")
        self.assertEqual(self.registry.get(A)["state"], "closed")
        self.assertIsNotNone(self.registry.active())

    async def test_close_still_400_when_nothing_to_reconcile(self):
        """没有打开手的记录时，close 保持原来的 400，不假装成功。"""
        self.registry.close(A)
        self.runner.brain = SimpleNamespace(state="closed", sessionid=A, meeting_id=A)
        res = await self.client.post("/api/host/close", json={"instance_id": A, "sessionid": A})
        self.assertEqual(res.status, 400)
        self.assertEqual((await res.json())["message"], "host is not running")
