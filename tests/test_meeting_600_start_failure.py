"""#600：开局失败必须收尾会议行，接口失败返回结构化 JSON + 单行日志，close 能收残留行。

只起 aiohttp TestServer + 临时 meetings.db；runner 用同序假实现（真实
MinutesStore 落行），不连 8010/8001/8002/18830/18010，也不碰生产库。
"""
import asyncio
import logging
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.minutes.store import MinutesStore, meeting_db_path
from server.meeting_registry import MeetingRegistry
from server.meeting_routes import setup_meeting_routes


FAIL_MESSAGE = "服务端没有音频设备（soundcard 不可用），请改用浏览器收音"


class FakeRunner:
    """Same call shape as HostRunner.start; registers a real minutes row first."""

    def __init__(self, minutes_root):
        self.minutes_root = minutes_root
        self.calls = []
        self.fail_mode = None

    def start(self, sessionid, agenda=None, mode="loopback", wav_path=None,
              device=None, meeting_id=None, *, capture="server", event=None,
              start_at=0):
        self.calls.append({"sessionid": sessionid, "meeting_id": meeting_id,
                           "capture": capture})
        store = MinutesStore(self.minutes_root, meeting_id=meeting_id)
        store.touch_meeting(agenda)
        if self.fail_mode is not None:
            raise self.fail_mode
        return {"running": True, "sessionid": sessionid, "meeting_id": meeting_id}

    def stop(self):
        return {"running": False}

    def status(self):
        return {"running": False}

    brain = None


class MeetingStartFailureTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.minutes_root = root / "minutes"
        self.env = patch.dict(os.environ, {
            "HOST_MINUTES_DIR": str(self.minutes_root),
            "MEETING_DB": str(self.minutes_root / "meetings.db"),
            "KUNYU_CONTROL_TOKEN": "",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

        self.registry = MeetingRegistry(root=root / "registry")
        self.runner = FakeRunner(self.minutes_root)
        self.runner_patch = patch.dict(
            sys.modules, {"host.runner": SimpleNamespace(
                runner=self.runner, LIVE_STATES=("discussing", "closing"))})
        self.runner_patch.start()
        self.addCleanup(self.runner_patch.stop)

        self.logs = []
        self.handler = logging.Handler()
        self.handler.emit = self.logs.append
        self.logger = logging.getLogger("server.meeting_routes")
        self.logger.addHandler(self.handler)
        self.addCleanup(self.logger.removeHandler, self.handler)

        self.rtc = SimpleNamespace(
            ensure_program_session=AsyncMock(),
            close_program_session=AsyncMock(),
            current_program_session=lambda: None)
        self.app = web.Application()
        self.app["rtc_manager"] = self.rtc
        setup_meeting_routes(self.app, registry=self.registry, auto_live=False)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def _post(self, path, payload):
        response = await self.client.post(path, json=payload)
        return response.status, await response.json()

    def _rows(self):
        con = sqlite3.connect("file:%s?mode=ro" % meeting_db_path().as_posix(),
                              uri=True)
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT meeting_key, meeting_id, status, ended_at, meta_json "
            "FROM meetings ORDER BY created_at").fetchall()
        con.close()
        return rows

    def _assert_no_traceback(self):
        for record in self.logs:
            self.assertIsNone(record.exc_info,
                              "异常日志不得带 traceback：%s" % record.getMessage())

    async def test_failed_start_closes_row_and_returns_structured_json(self):
        self.runner.fail_mode = RuntimeError(FAIL_MESSAGE)
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 500)
        self.assertEqual(body["code"], "internal")
        self.assertEqual(body["error"], "internal")
        self.assertIn("soundcard", body["detail"])
        self.assertIn("field", body)
        self.assertIsNone(body["field"])

        rows = self._rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["status"], "closed")
        self.assertIsNotNone(row["ended_at"])
        self.assertIn("start_failed", row["meta_json"])
        self.assertIn("soundcard", row["meta_json"])
        self.assertEqual(self.registry.list(50), [])
        self._assert_no_traceback()

    async def test_asr_unavailable_start_is_classified_and_closes_row(self):
        from host.asr_errors import ASR_UNAVAILABLE_MESSAGE, ASRUnavailableError
        detail = "local ASR unreachable: [Errno 111] Connection refused"
        self.runner.fail_mode = ASRUnavailableError(detail)
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 502)
        self.assertEqual(body["code"], "asr_unavailable")
        self.assertEqual(body["error"], "asr_unavailable")
        self.assertEqual(body["message"], ASR_UNAVAILABLE_MESSAGE)
        self.assertIn("local ASR unreachable", body["detail"])
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "closed")
        self.assertIsNotNone(rows[0]["ended_at"])
        self.assertIn("start_failed", rows[0]["meta_json"])
        self.assertIn("local ASR unreachable", rows[0]["meta_json"])
        self.assertEqual(self.registry.list(50), [])
        self._assert_no_traceback()

    async def test_start_timeout_closes_row_and_returns_504(self):
        self.runner.fail_mode = asyncio.TimeoutError("start took too long")
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 504)
        self.assertEqual(body["error"], "unavailable")
        self.assertEqual(body["detail"], "start took too long")
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "closed")
        self.assertIn("start_failed", rows[0]["meta_json"])
        self._assert_no_traceback()

    async def test_duplicate_start_is_rejected_without_a_second_row(self):
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 200)
        iid = body["data"]["instance_id"]
        self.assertEqual([row["status"] for row in self._rows()], ["live"])

        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 409)
        self.assertEqual(body["message"], "meeting already live: " + iid)
        self.assertEqual(body["error"], "invalid")
        self.assertEqual(len(self._rows()), 1)  # 不产生第二条“进行中”
        self.assertEqual(len(self.runner.calls), 1)

    async def test_close_residual_live_row_by_meeting_id(self):
        # 失败开局只留下会议行、没有注册表记录（#600 真实现场）。
        store = MinutesStore(self.minutes_root, meeting_id="cafebabe00000001")
        store.touch_meeting([])
        self.assertIsNone(self.registry.get(store.meeting_id))

        status, body = await self._post(
            "/api/meeting/close", {"instance_id": store.meeting_id})
        self.assertEqual(status, 200)
        self.assertTrue(body["data"]["residual_row"])
        self.assertFalse(body["data"]["already_closed"])
        row = self._rows()[0]
        self.assertEqual(row["status"], "closed")
        self.assertIn("manual_close_residual", row["meta_json"])

        status, body = await self._post(
            "/api/meeting/close", {"meeting_key": store.meeting_key})
        self.assertEqual(status, 200)
        self.assertTrue(body["data"]["already_closed"])

    async def test_close_residual_live_row_by_meeting_key(self):
        store = MinutesStore(self.minutes_root, meeting_id="cafebabe00000002")
        store.touch_meeting([])
        status, body = await self._post(
            "/api/meeting/close", {"meeting_key": store.meeting_key})
        self.assertEqual(status, 200)
        self.assertTrue(body["data"]["residual_row"])
        self.assertFalse(body["data"]["already_closed"])
        self.assertEqual(self._rows()[0]["status"], "closed")

    async def test_close_unknown_id_is_404_not_400(self):
        status, body = await self._post(
            "/api/meeting/close", {"instance_id": "missing00001"})
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "not_found")
        self.assertEqual(body["field"], "instance_id")

    async def test_close_ambiguous_meeting_id_lists_candidates(self):
        first = MinutesStore(self.minutes_root, meeting_id="cafebabe00000003")
        first.touch_meeting([], started_at=1_000)
        second = MinutesStore(self.minutes_root, meeting_id="cafebabe00000003")
        second.touch_meeting([], started_at=2_000)
        self.assertEqual(len(self._rows()), 2)

        status, body = await self._post(
            "/api/meeting/close", {"instance_id": "cafebabe00000003"})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "conflict")
        self.assertIn(first.meeting_key, body["detail"])
        self.assertIn(second.meeting_key, body["detail"])
        self.assertEqual([row["status"] for row in self._rows()], ["live", "live"])


class RunnerFailureCloseTest(unittest.IsolatedAsyncioTestCase):
    async def test_runner_helper_closes_registered_row(self):
        from host.runner import close_failed_start_minutes

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict(os.environ, {"HOST_MINUTES_DIR": str(root),
                                         "MEETING_DB": str(root / "meetings.db")}):
                store = MinutesStore(root, meeting_id="deadbeef00000001")
                store.touch_meeting([])
                brain = SimpleNamespace(minutes_engine=SimpleNamespace(store=store))
                key = close_failed_start_minutes(brain, RuntimeError("capture failed"))
                self.assertEqual(key, store.meeting_key)
                con = sqlite3.connect(meeting_db_path())
                con.row_factory = sqlite3.Row
                row = con.execute("SELECT status, ended_at, meta_json FROM meetings "
                                  "WHERE meeting_key=?", (key,)).fetchone()
                con.close()
                self.assertEqual(row["status"], "closed")
                self.assertIsNotNone(row["ended_at"])
                self.assertIn("start_failed: capture failed", row["meta_json"])

    def test_runner_helper_without_minutes_row_is_a_noop(self):
        from host.runner import close_failed_start_minutes
        self.assertIsNone(close_failed_start_minutes(
            SimpleNamespace(minutes_engine=None), RuntimeError("x")))


if __name__ == "__main__":
    unittest.main()
