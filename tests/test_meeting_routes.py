"""会议实例 API：aiohttp TestServer + fake rtc/runner，不连真实服务。"""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.meeting_registry import MeetingRegistry
from server.meeting_routes import REGISTRY_KEY, setup_meeting_routes


class MeetingRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.registry = MeetingRegistry(root=Path(self._tmp.name))
        self.rtc = SimpleNamespace(
            ensure_program_session=AsyncMock(),
            close_program_session=AsyncMock(),
        )
        self.calls = []
        self.rtc.ensure_program_session.side_effect = (
            lambda iid: self.calls.append(("ensure", iid)))
        self.rtc.close_program_session.side_effect = (
            lambda iid: self.calls.append(("rtc.close", iid)))

        self.runner = MagicMock()
        self.runner.start.return_value = {"running": True, "sessionid": "x", "brain": {}}
        self.runner.stop.side_effect = lambda: self.calls.append(("runner.stop", None))
        self.runner.stop.return_value = {"running": False}
        self.runner.status.return_value = {
            "running": True,
            "brain": {"state": "discussing", "sessionid": "abc", "meeting_id": "abc"},
        }
        self._runner_patch = patch.dict(
            sys.modules, {"host.runner": SimpleNamespace(runner=self.runner)})
        self._runner_patch.start()
        self.addCleanup(self._runner_patch.stop)

        self.app = web.Application()
        self.app["rtc_manager"] = self.rtc
        setup_meeting_routes(self.app, registry=self.registry)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def _post(self, path, payload):
        response = await self.client.post(path, json=payload)
        return response.status, await response.json()

    async def test_start_new_instance(self):
        status, body = await self._post("/api/meeting/start", {"agenda": {"title": "验收"}})
        self.assertEqual(status, 200)
        data = body["data"]
        iid = data["instance_id"]
        self.assertRegex(iid, r"^[0-9a-f]{32}$")
        self.assertEqual(data["sessionid"], iid)
        self.assertEqual(data["meeting"]["state"], "live")
        self.assertEqual(data["meeting"]["title"], "验收")
        self.assertEqual(data["meeting"]["program_session_id"], iid)
        self.assertEqual(data["status"], self.runner.start.return_value)
        self.rtc.ensure_program_session.assert_awaited_once_with(iid)
        self.runner.start.assert_called_once_with(
            iid, {"title": "验收"}, "loopback", None, None, iid,
            capture="server", event={}, start_at=0)

    async def test_start_adopts_current_stage_program_with_new_instance(self):
        # 舞台页已经连着节目：会议换新 instance，但复用同一路节目会话。
        self.rtc.current_program_session = MagicMock(return_value="stage-session01")
        status, body = await self._post("/api/meeting/start", {"event_id": "EVT2"})
        self.assertEqual(status, 200)
        data = body["data"]
        iid = data["instance_id"]
        self.assertRegex(iid, r"^[0-9a-f]{32}$")
        self.assertNotEqual(iid, "stage-session01")
        self.assertEqual(data["sessionid"], "stage-session01")
        self.assertEqual(data["meeting"]["program_session_id"], "stage-session01")
        self.rtc.ensure_program_session.assert_awaited_once_with("stage-session01")
        self.runner.start.assert_called_once_with(
            "stage-session01", None, "loopback", None, None, iid,
            capture="server", event={}, start_at=0)

    async def test_start_legacy_sessionid_reuses_live_record(self):
        sid = "legacy_session01"
        status, body = await self._post("/api/meeting/start", {
            "sessionid": sid, "event_id": "EVT", "event": {"name": "联调"}})
        self.assertEqual(status, 200)
        first = body["data"]["meeting"]
        self.assertEqual(first["instance_id"], sid)
        self.assertEqual(first["event_id"], "EVT")
        self.runner.start.assert_called_once_with(
            sid, None, "loopback", None, None, sid,
            capture="server", event={"name": "联调"}, start_at=0)
        status, body = await self._post("/api/meeting/start", {"sessionid": sid})
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["meeting"], first)  # 复用，不重复建记录
        self.assertEqual(len(self.registry.list(50)), 1)

    async def test_start_legacy_sessionid_invalid(self):
        status, body = await self._post("/api/meeting/start", {"sessionid": "short"})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "invalid")
        self.runner.start.assert_not_called()

    async def test_start_closed_instance_conflict(self):
        sid = "closed_session1"
        status, _ = await self._post("/api/meeting/start", {"sessionid": sid})
        self.assertEqual(status, 200)
        self.registry.close(sid)
        status, body = await self._post("/api/meeting/start", {"sessionid": sid})
        self.assertEqual(status, 409)
        self.assertEqual(body["message"], "meeting instance is not live")
        self.runner.start.assert_called_once()  # 第二次没有起 runner

    async def test_start_rtc_missing_503(self):
        self.app["rtc_manager"] = None
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 503)
        self.assertEqual(body["code"], "unavailable")
        self.assertEqual(body["message"], "programme session support missing")
        self.runner.start.assert_not_called()
        self.assertEqual(self.registry.list(50), [])

    async def test_start_rtc_support_missing_503(self):
        self.app["rtc_manager"] = SimpleNamespace()
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 503)
        self.assertEqual(body["code"], "unavailable")

    async def test_start_runner_failure_cleans_up(self):
        self.runner.start.side_effect = ValueError("sessionid not found")
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "invalid")
        self.rtc.close_program_session.assert_awaited_once()
        self.assertEqual(self.registry.list(50), [])  # 不留 live 假记录

    async def test_start_invalid_payloads(self):
        status, body = await self._post("/api/meeting/start", {"event": "not-a-dict"})
        self.assertEqual(status, 400)
        self.assertEqual(body["message"], "event must be an object")
        status, body = await self._post("/api/meeting/start", {"agenda": 3})
        self.assertEqual(status, 400)

    async def test_close_order_and_idempotency(self):
        status, body = await self._post("/api/meeting/start", {})
        iid = body["data"]["instance_id"]
        self.calls.clear()
        status, body = await self._post("/api/meeting/close", {"instance_id": iid})
        self.assertEqual(status, 200)
        self.assertEqual([name for name, _ in self.calls], ["runner.stop"])
        # 会议结束保留节目会话给舞台页 idle/预览；下一场换新 instance 复用同一路。
        record = body["data"]["meeting"]
        self.assertEqual(record["state"], "closed")
        self.assertIsNotNone(record["ended_at"])
        self.assertEqual(self.registry.get(iid)["state"], "closed")
        status, body = await self._post("/api/meeting/close", {"instance_id": iid})
        self.assertEqual(status, 409)
        status, body = await self._post("/api/meeting/close", {"instance_id": "missing01"})
        self.assertEqual(status, 404)  # 注册表与会议库都没有这一场，#600
        self.assertEqual(body["error"], "not_found")
        status, body = await self._post("/api/meeting/close", {"instance_id": "bad id"})
        self.assertEqual(status, 400)

    async def test_close_records_sli_without_waiting_for_sampling_poll(self):
        """#870：收尾路由立即按 trace 权威起止落 meeting_sli，不等 60s 采样。"""
        from server import metrics_store
        from utils import trace

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old_db = metrics_store._DB_PATH
        self.addCleanup(setattr, metrics_store, "_DB_PATH", old_db)
        self.addCleanup(metrics_store._LAST_LIVE.clear)
        self.addCleanup(metrics_store._FINALIZED.clear)
        self.addCleanup(metrics_store._LAST_LIVE_SAMPLE.clear)
        metrics_store.init_db(str(Path(tmp.name) / "metrics.db"))
        metrics_store._LAST_LIVE.clear()

        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 200)
        iid = body["data"]["instance_id"]
        run_id = f"{iid}:1000"
        trace.begin_meeting(run_id, meeting_id=iid, started_at=1000.25)
        trace.event("asr_final", turn_id=1, t=1001.0)
        trace.end_meeting(run_id, t=1042.75)

        status, body = await self._post("/api/meeting/close", {"instance_id": iid})
        self.assertEqual(status, 200)
        rows = [row for row in metrics_store.history()["meetings"]
                if row["run_id"] == run_id]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["duration_sec"], 42.5)
        self.assertEqual(rows[0]["ended_at"], 1042.75)
        self.assertEqual(rows[0]["started_at"], 1000.25)

    async def test_state_and_list(self):
        status, body = await self._post("/api/meeting/start", {})
        iid = body["data"]["instance_id"]
        response = await self.client.get("/api/meeting/state", params={"instance_id": iid})
        self.assertEqual(response.status, 200)
        data = (await response.json())["data"]
        self.assertEqual(data["meeting"]["instance_id"], iid)
        self.assertEqual(data["runner"], {"running": True, "brain_state": "discussing",
                                          "sessionid": "abc", "meeting_id": "abc"})
        response = await self.client.get("/api/meeting/state", params={"instance_id": "nope1234"})
        self.assertEqual(response.status, 400)
        response = await self.client.get("/api/meeting/list")
        self.assertEqual(response.status, 200)
        payload = (await response.json())["data"]
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["meetings"][0]["instance_id"], iid)

    async def test_instance_errors_are_chinese(self):
        # 缺参：格式提示；格式合法但不存在：实例不存在。错误码/状态码不变。
        response = await self.client.get("/api/meeting/state")
        self.assertEqual(response.status, 400)
        body = await response.json()
        self.assertEqual(body["code"], "invalid")
        self.assertIn("instance_id", body["message"])
        self.assertIn("格式不正确", body["message"])
        response = await self.client.get("/api/meeting/state",
                                         params={"instance_id": "badbadbad"})
        self.assertEqual(response.status, 400)
        body = await response.json()
        self.assertEqual(body["code"], "invalid")
        self.assertEqual(body["message"], "会议实例不存在")
        # POST /api/meeting/close：没有注册表记录也没有会议行 → 404 结构化错误；
        # 只有会议行（失败开局）时按行收尾，见 tests/test_meeting_600_start_failure.py。
        status, body = await self._post("/api/meeting/close",
                                        {"instance_id": "missing01"})
        self.assertEqual(status, 404)
        self.assertEqual(body["message"], "会议实例不存在")
        self.assertEqual(body["error"], "not_found")


if __name__ == "__main__":
    unittest.main()
