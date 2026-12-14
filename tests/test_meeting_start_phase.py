"""会议开局准备阶段（starting）：registry + /api/meeting/prepare -> start -> close，
以及 starts_at 到点的自动开局调度器（CAS 领取 + ticker）。

只连 aiohttp TestServer + fake rtc/runner/show_state；share_token 默认用 sys.modules
假模块注入，另有一条用真模块 + 临时 KUNYU_MINUTES_SHARE_KEY 的集成用例。
不连 8010/8001/8002/18830/18010。
"""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import share_token as REAL_SHARE_TOKEN
from server.meeting_registry import (
    ACTIVE_STATES,
    KNOWN_STATES,
    MeetingRegistry,
)
from server.meeting_routes import (
    AUTOSTART_KEY,
    MeetingAutoStarter,
    setup_meeting_routes,
)
from server.show_routes import SHOW_STATE


class FakeShowState:
    """只记录 update_meeting 参数；不依赖 ShowState 白名单是否已含 phase/starts_at。"""

    def __init__(self):
        self.calls = []

    def update_meeting(self, data, now_ms=None):
        self.calls.append(dict(data))


class RegistryStartingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.now = [1_000.0]
        self.registry = MeetingRegistry(root=self.root, clock=lambda: self.now[0])

    def test_starting_state_constants_and_active(self):
        self.assertIn("starting", ACTIVE_STATES)
        self.assertIn("starting", KNOWN_STATES)
        self.assertIsNone(self.registry.active())
        record = self.registry.create(instance_id="prep_0001", state="starting",
                                      title=" 预约会 ", starts_at=1_000_123)
        self.assertEqual(record["state"], "starting")
        self.assertIsNone(record["started_at"])
        self.assertEqual(record["starts_at"], 1_000_123)
        self.assertEqual(record["title"], "预约会")
        self.assertEqual(self.registry.active()["instance_id"], "prep_0001")

    def test_create_starting_is_atomic_and_readable(self):
        record = self.registry.create(instance_id="prep_atomic01", state="starting")
        raw = (self.root / "prep_atomic01.json").read_text(encoding="utf-8")
        self.assertIn('"state": "starting"', raw)
        other = MeetingRegistry(root=self.root)
        self.assertEqual(other.get("prep_atomic01"), record)
        self.assertEqual(other.active()["instance_id"], "prep_atomic01")

    def test_prepare_is_idempotent_and_updates_fields(self):
        first = self.registry.prepare(event_id="EVT1", title="第一版", starts_at=1_000_000)
        second = self.registry.prepare(event_id="EVT2", title="第二版",
                                       starts_at=2_000_000)
        self.assertEqual(first["instance_id"], second["instance_id"])
        self.assertEqual(second["title"], "第二版")
        self.assertEqual(second["event_id"], "EVT2")
        self.assertEqual(second["starts_at"], 2_000_000)
        self.assertEqual(len(self.registry.list(10)), 1)
        cleared = self.registry.prepare()
        self.assertEqual(cleared["instance_id"], second["instance_id"])
        self.assertIsNone(cleared["starts_at"])  # 不传 = 不排期
        self.assertEqual(cleared["title"], "第二版")  # 省略 title 不清旧名

    def test_prepare_conflicts_on_live_and_activate(self):
        live = self.registry.create(instance_id="live_00001")
        with self.assertRaisesRegex(ValueError, "not starting"):
            self.registry.prepare(instance_id="live_00001")
        with self.assertRaisesRegex(ValueError, "not starting"):
            self.registry.activate("live_00001")

    def test_activate_sets_live_only_from_starting(self):
        prepared = self.registry.prepare(event_id="EVT3", title="发布会",
                                         starts_at=123)
        self.now[0] = 5_000.0
        live = self.registry.activate(prepared["instance_id"],
                                      program_session_id="stage_session01")
        self.assertEqual(live["state"], "live")
        self.assertEqual(live["started_at"], 5_000_000)
        self.assertEqual(live["title"], "发布会")
        self.assertEqual(live["event_id"], "EVT3")
        self.assertEqual(live["program_session_id"], "stage_session01")
        self.assertEqual(live["starts_at"], 123)  # 预约时间留作历史

    def test_old_record_without_starts_at_is_tolerated(self):
        # 部署前写下的旧记录没有 starts_at/ended_at/title/host：读取/排序不能崩。
        old = {"instance_id": "oldrecord0", "program_session_id": "oldrecord0",
               "state": "live", "started_at": 1_000_000}
        (self.root / "oldrecord0.json").write_text(json.dumps(old), encoding="utf-8")
        reader = MeetingRegistry(root=self.root, clock=lambda: 2_000.0)
        self.assertEqual(reader.get("oldrecord0"), dict(old, host=None))
        self.assertIsNone(reader.get("oldrecord0")["host"])  # 旧记录不拿 meeting_id 冒充
        self.assertEqual(reader.active()["instance_id"], "oldrecord0")
        self.assertEqual([r["instance_id"] for r in reader.list(5)], ["oldrecord0"])
        self.assertIsNone(reader.list(5)[0]["host"])

    def test_host_persisted_trimmed_truncated_and_old_null(self):
        record = self.registry.create(instance_id="hostrec001", host="  张三  ")
        self.assertEqual(record["host"], "张三")
        self.assertEqual(self.registry.get("hostrec001")["host"], "张三")
        long_host = self.registry.create(instance_id="hostrec002", host="x" * 200)
        self.assertEqual(long_host["host"], "x" * 120)  # 超长按 _text 风格截 120
        self.assertIsNone(self.registry.create(instance_id="hostrec003", host="   ")["host"])
        with self.assertRaisesRegex(ValueError, "host must be a string"):
            self.registry.create(instance_id="hostrec004", host=123)
        old = {"instance_id": "oldhost0001", "program_session_id": "oldhost0001",
               "state": "live", "started_at": 1_000_000}
        (self.root / "oldhost0001.json").write_text(json.dumps(old), encoding="utf-8")
        self.assertIsNone(self.registry.get("oldhost0001")["host"])
        listed = [r for r in self.registry.list(10) if r["instance_id"] == "oldhost0001"][0]
        self.assertIsNone(listed["host"])

    def test_prepare_and_activate_host_lifecycle(self):
        first = self.registry.prepare(host=" 李四 ", starts_at=123)
        self.assertEqual(first["host"], "李四")
        second = self.registry.prepare(instance_id=first["instance_id"])  # 不带 host
        self.assertEqual(second["host"], "李四")  # 保留旧值
        third = self.registry.prepare(instance_id=first["instance_id"], host=" 王五 ")
        self.assertEqual(third["host"], "王五")  # 按 body 覆盖
        cleared = self.registry.prepare(instance_id=first["instance_id"], host="   ")
        self.assertIsNone(cleared["host"])  # 空白 = 清除
        self.registry.prepare(instance_id=first["instance_id"], host="赵六")
        live = self.registry.activate(first["instance_id"])
        self.assertEqual(live["host"], "赵六")  # activate 保留 prepare 的 host
        self.registry.create(instance_id="hostact0001", state="starting", host="孙八")
        overridden = self.registry.activate("hostact0001", host=" 周九 ")
        self.assertEqual(overridden["host"], "周九")  # activate 可按 body 覆盖

    def test_prepare_stores_event_for_autostart(self):
        record = self.registry.prepare(event_id="EVT-E", title="事件包会",
                                       agenda={"title": "议程"}, event={"name": "发布会"})
        self.assertEqual(record["event"], {"name": "发布会"})
        updated = self.registry.prepare(instance_id=record["instance_id"],
                                        event={"name": "发布会 v2"})
        self.assertEqual(updated["event"], {"name": "发布会 v2"})
        self.assertEqual(updated["agenda"], {"title": "议程"})  # 省略不清旧值

    def test_claim_start_is_exclusive_expires_and_releases(self):
        self.registry.create(instance_id="claim_00001", state="starting")
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(
                lambda i: self.registry.claim_start("claim_00001", token="tok-%d" % i,
                                                    ttl_ms=60_000),
                range(8)))
        winners = [index for index, item in enumerate(results) if item is not None]
        self.assertEqual(len(winners), 1)  # 并发 CAS 只有一个领取者
        held = self.registry.get("claim_00001")["start_claim"]
        self.assertEqual(held["token"], "tok-%d" % winners[0])
        # 未过期：换 token 抢不到，人工 manual 也抢不到（同一条 CAS）。
        self.assertIsNone(self.registry.claim_start("claim_00001", token="other",
                                                    ttl_ms=60_000))
        self.assertIsNone(self.registry.claim_start("claim_00001", token="other2",
                                                    ttl_ms=60_000, manual=True))
        self.assertFalse(self.registry.release_start_claim("claim_00001", token="mismatch"))
        self.assertTrue(self.registry.release_start_claim(
            "claim_00001", token="tok-%d" % winners[0]))
        self.assertIsNotNone(self.registry.claim_start("claim_00001", token="retry",
                                                       ttl_ms=60_000))
        # TTL 过期（模拟进程崩溃留下死领取）后可被新开局者抢占。
        self.now[0] += 61
        self.assertIsNotNone(self.registry.claim_start("claim_00001", token="after-crash",
                                                       ttl_ms=60_000))
        with self.assertRaisesRegex(ValueError, "claim lost"):
            self.registry.activate("claim_00001", claim_token="retry")
        live = self.registry.activate("claim_00001", claim_token="after-crash")
        self.assertEqual(live["state"], "live")
        self.assertNotIn("start_claim", live)

    def test_note_start_failure_backoff_pause_and_reschedule(self):
        self.registry.prepare(starts_at=1)
        iid = self.registry.active()["instance_id"]
        self.assertIsNotNone(self.registry.claim_start(iid, token="auto-1"))
        self.assertIsNone(self.registry.note_start_failure(iid, token="other", error="x"))
        record = self.registry.note_start_failure(iid, token="auto-1", error="boom",
                                                  next_at=2_000_000, max_attempts=2)
        self.assertEqual(record["auto_start_attempts"], 1)
        self.assertEqual(record["last_start_error"], "boom")
        self.assertNotIn("start_claim", record)
        self.assertFalse(record.get("auto_start_paused"))
        # 退避中自动开局领不到；人工 manual 忽略退避。
        self.assertIsNone(self.registry.claim_start(iid, token="auto-2"))
        self.assertIsNotNone(self.registry.claim_start(iid, token="manual", manual=True))
        record = self.registry.note_start_failure(iid, token="manual", error="boom2",
                                                  next_at=3_000_000, max_attempts=2)
        self.assertEqual(record["auto_start_attempts"], 2)
        self.assertTrue(record["auto_start_paused"])
        self.assertIsNone(self.registry.claim_start(iid, token="auto-3"))
        # 改期清掉退避/暂停，新预约重新可自动开局。
        record = self.registry.prepare(instance_id=iid, starts_at=9_999)
        self.assertNotIn("auto_start_paused", record)
        self.assertNotIn("auto_start_next_at", record)
        self.assertNotIn("last_start_error", record)

    def test_close_clears_claim_so_inflight_start_loses(self):
        self.registry.prepare(starts_at=1)
        iid = self.registry.active()["instance_id"]
        self.assertIsNotNone(self.registry.claim_start(iid, token="auto-close"))
        self.registry.close(iid)
        self.assertNotIn("start_claim", self.registry.get(iid))
        with self.assertRaisesRegex(ValueError, "not starting"):
            self.registry.activate(iid, claim_token="auto-close")


class MeetingStartPhaseApiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.registry = MeetingRegistry(root=Path(self._tmp.name),
                                        clock=lambda: 1_000.0)
        self.rtc = SimpleNamespace(
            ensure_program_session=AsyncMock(),
            close_program_session=AsyncMock(),
        )
        self.runner = MagicMock()
        self.runner.start.return_value = {"running": True, "sessionid": "x", "brain": {}}
        self.runner.stop.return_value = {"running": False}
        self.runner.status.return_value = {"running": True, "brain": {}}
        self._runner_patch = patch.dict(
            sys.modules, {"host.runner": SimpleNamespace(runner=self.runner)})
        self._runner_patch.start()
        self.addCleanup(self._runner_patch.stop)

        def _mint(meeting_id, *, now=None, ttl_sec=None):
            return "tok-" + meeting_id

        self._share_patch = patch.dict(
            sys.modules, {"server.share_token": SimpleNamespace(
                mint_share_token=_mint,
                public_base_url=REAL_SHARE_TOKEN.public_base_url)})
        self._share_patch.start()
        self.addCleanup(self._share_patch.stop)

        self.show_state = FakeShowState()
        self.app = web.Application()
        self.app["rtc_manager"] = self.rtc
        self.app[SHOW_STATE] = self.show_state
        setup_meeting_routes(self.app, registry=self.registry)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def _post(self, path, payload):
        response = await self.client.post(path, json=payload)
        return response.status, await response.json()

    # ── prepare ────────────────────────────────────────────
    async def test_prepare_without_starts_at(self):
        status, body = await self._post("/api/meeting/prepare", {})
        self.assertEqual(status, 200)
        data = body["data"]
        self.assertEqual(data["phase"], "starting")
        self.assertIsNone(data["starts_at"])
        self.assertRegex(data["instance_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(data["meeting"]["state"], "starting")
        self.assertEqual(self.registry.get(data["instance_id"])["state"], "starting")
        published = self.show_state.calls[-1]
        self.assertFalse(published["running"])
        self.assertEqual(published["state"], "starting")
        self.assertEqual(published["phase"], "starting")
        self.assertEqual(published["instance_id"], data["instance_id"])
        self.assertIsNone(published["starts_at"])
        self.assertIsNone(published["title"])

    async def test_prepare_accepts_iso_and_epoch_ms(self):
        future = (datetime.now(timezone.utc) + timedelta(minutes=10)).replace(microsecond=0)
        expected_ms = int(future.timestamp() * 1000)
        status, body = await self._post("/api/meeting/prepare", {
            "starts_at": future.isoformat(), "title": "产品评审", "event_id": "EVT-P"})
        self.assertEqual(status, 200)
        data = body["data"]
        self.assertEqual(data["starts_at"], expected_ms)
        self.assertEqual(data["title"], "产品评审")
        self.assertEqual(data["meeting"]["event_id"], "EVT-P")
        iid = data["instance_id"]
        published = self.show_state.calls[-1]
        self.assertEqual(published["instance_id"], iid)
        self.assertEqual(published["starts_at"], expected_ms)
        self.assertEqual(published["title"], "产品评审")
        self.assertFalse(published["running"])

        epoch_ms = int((time.time() + 600) * 1000)
        status, body = await self._post("/api/meeting/prepare", {
            "starts_at": epoch_ms, "title": "产品评审（改期）"})
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["instance_id"], iid)
        self.assertEqual(body["data"]["starts_at"], epoch_ms)
        self.assertEqual(body["data"]["title"], "产品评审（改期）")
        self.assertEqual(len(self.registry.list(10)), 1)

        status, body = await self._post("/api/meeting/prepare", {"title": "再次改期"})
        self.assertEqual(status, 200)
        self.assertIsNone(body["data"]["starts_at"])

    async def test_prepare_invalid_starts_at(self):
        naive = datetime.now().replace(microsecond=0).isoformat()
        cases = [
            {"starts_at": naive},                 # 无时区
            {"starts_at": "not-a-time"},
            {"starts_at": 12.5},
            {"starts_at": True},
            {"starts_at": int((time.time() - 120) * 1000)},  # 过去 >60s
        ]
        for payload in cases:
            status, body = await self._post("/api/meeting/prepare", payload)
            self.assertEqual(status, 400, payload)
            self.assertEqual(body["code"], "invalid")
        self.assertIsNone(self.registry.active())

    async def test_prepare_inputs_validation(self):
        status, body = await self._post("/api/meeting/prepare", {"title": "x" * 301})
        self.assertEqual(status, 400)
        status, body = await self._post("/api/meeting/prepare", {"event": "nope"})
        self.assertEqual(status, 400)
        self.assertEqual(body["message"], "event must be an object")
        status, body = await self._post("/api/meeting/prepare", {"event_id": 3})
        self.assertEqual(status, 400)

    async def test_prepare_conflicts_when_live(self):
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 200)
        iid = body["data"]["instance_id"]
        status, body = await self._post("/api/meeting/prepare", {})
        self.assertEqual(status, 409)
        self.assertEqual(body["message"], "meeting already live: " + iid)

    # ── start ──────────────────────────────────────────────
    async def test_start_after_prepare_reuses_instance(self):
        status, body = await self._post("/api/meeting/prepare", {
            "title": "发布会", "event_id": "EVT-9"})
        self.assertEqual(status, 200)
        iid = body["data"]["instance_id"]
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 200)  # 不得 409
        self.assertEqual(body["data"]["instance_id"], iid)
        self.assertEqual(body["data"]["sessionid"], iid)
        record = self.registry.get(iid)
        self.assertEqual(record["state"], "live")
        self.assertIsNotNone(record["started_at"])
        self.assertEqual(record["title"], "发布会")
        self.assertEqual(record["event_id"], "EVT-9")
        self.runner.start.assert_called_once()
        self.assertEqual(self.runner.start.call_args.args[0], iid)
        self.assertEqual(self.runner.start.call_args.args[5], iid)
        published = self.show_state.calls[-1]
        self.assertTrue(published["running"])
        self.assertEqual(published["state"], "discussing")
        self.assertIsNone(published["phase"])
        self.assertEqual(published["instance_id"], iid)

    async def test_start_without_prepare_is_unchanged(self):
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 200)
        iid = body["data"]["instance_id"]
        self.assertRegex(iid, r"^[0-9a-f]{32}$")
        self.assertEqual(self.registry.get(iid)["state"], "live")
        self.assertIsNone(self.registry.get(iid)["starts_at"])
        self.assertIsNone(self.show_state.calls[-1]["phase"])
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 409)

    async def test_start_prepared_with_connected_stage_program(self):
        # 已预约 + 舞台页已连节目：instance 用预约的那条，节目会话沿用舞台那一路。
        self.rtc.current_program_session = MagicMock(return_value="stage_session02")
        status, body = await self._post("/api/meeting/prepare", {"title": "复用舞台"})
        self.assertEqual(status, 200)
        iid = body["data"]["instance_id"]
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 200)  # 复用 starting，不得 409
        self.assertEqual(body["data"]["instance_id"], iid)
        self.assertEqual(body["data"]["sessionid"], "stage_session02")
        record = self.registry.get(iid)
        self.assertEqual(record["state"], "live")
        self.assertEqual(record["program_session_id"], "stage_session02")
        self.assertEqual(record["title"], "复用舞台")
        self.rtc.ensure_program_session.assert_awaited_once_with("stage_session02")
        self.rtc.close_program_session.assert_not_awaited()
        self.assertEqual(self.runner.start.call_args.args[0], "stage_session02")
        self.assertEqual(self.runner.start.call_args.args[5], iid)

    async def test_start_after_prepare_failure_keeps_schedule_and_retry_works(self):
        # runner 起失败：预约记录留在 starting（可重试），只回收本次新建的节目会话。
        status, body = await self._post("/api/meeting/prepare", {"title": "失败重试"})
        iid = body["data"]["instance_id"]
        self.rtc.close_program_session.reset_mock()
        self.runner.start.side_effect = ValueError("runner refused")
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "invalid")
        record = self.registry.get(iid)
        self.assertEqual(record["state"], "starting")
        self.assertIsNone(record["started_at"])
        self.rtc.close_program_session.assert_awaited_once_with(iid)
        self.runner.stop.assert_not_called()
        # 同一预约重试：仍用同一 instance_id，成功后转 live。
        self.runner.start.side_effect = None
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["instance_id"], iid)
        self.assertEqual(self.registry.get(iid)["state"], "live")

    async def test_start_activate_conflict_cleans_up_runner(self):
        # activate 冲突（盘上已不是 starting）：停掉本次刚起的 runner，
        # 只回收本次新建的节目会话，预约记录保留可重试，不牵连别的会议。
        status, body = await self._post("/api/meeting/prepare", {})
        iid = body["data"]["instance_id"]
        self.rtc.close_program_session.reset_mock()
        with patch.object(self.registry, "activate",
                          side_effect=ValueError("meeting instance is not starting")):
            status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 409)
        self.assertEqual(body["message"], "meeting instance is not starting")
        self.runner.stop.assert_called_once_with()
        self.rtc.close_program_session.assert_awaited_once_with(iid)
        self.assertEqual(self.registry.get(iid)["state"], "starting")
        self.assertEqual(len(self.registry.list(10)), 1)
        self.assertEqual(len(self.show_state.calls), 1)  # 只有 prepare 那次发布

    async def test_close_prepare_and_start_conflict_when_closing(self):
        self.registry.create(instance_id="closing_001")
        self.registry.close("closing_001", state="closing")
        status, body = await self._post("/api/meeting/prepare", {})
        self.assertEqual(status, 409)
        self.assertEqual(body["message"], "meeting already live: closing_001")
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 409)
        self.runner.start.assert_not_called()

    async def test_prepare_after_cancel_creates_new_instance(self):
        status, body = await self._post("/api/meeting/prepare", {})
        first = body["data"]["instance_id"]
        status, body = await self._post("/api/meeting/close", {"instance_id": first})
        self.assertEqual(status, 200)
        self.assertEqual(self.registry.get(first)["state"], "closed")
        status, body = await self._post("/api/meeting/prepare", {})
        self.assertEqual(status, 200)
        second = body["data"]["instance_id"]
        self.assertNotEqual(first, second)
        self.assertEqual(self.registry.get(second)["state"], "starting")

    # ── close ──────────────────────────────────────────────
    async def test_close_starting_cancels_without_runner_stop(self):
        status, body = await self._post("/api/meeting/prepare", {"title": "取消我"})
        iid = body["data"]["instance_id"]
        self.runner.stop.reset_mock()
        with patch.dict("os.environ", {"KUNYU_PUBLIC_BASE_URL": "https://ex.test"}):
            status, body = await self._post("/api/meeting/close", {"instance_id": iid})
        self.assertEqual(status, 200)
        self.runner.stop.assert_not_called()
        record = self.registry.get(iid)
        self.assertEqual(record["state"], "closed")
        self.assertEqual(body["data"]["status"], {"running": False})
        self.assertEqual(body["data"]["share_url"], "https://ex.test/after-meeting.html?t=tok-" + iid)
        published = self.show_state.calls[-1]
        self.assertFalse(published["running"])
        self.assertEqual(published["state"], "closed")
        self.assertIsNone(published["phase"])
        self.assertEqual(published["share_url"], body["data"]["share_url"])

    async def test_close_live_returns_share_url_and_clears_phase(self):
        status, body = await self._post("/api/meeting/start", {})
        iid = body["data"]["instance_id"]
        with patch.dict("os.environ", {"KUNYU_PUBLIC_BASE_URL": "https://ex.test"}):
            status, body = await self._post("/api/meeting/close", {"instance_id": iid})
        self.assertEqual(status, 200)
        self.runner.stop.assert_called_once()
        self.assertEqual(body["data"]["share_url"], "https://ex.test/after-meeting.html?t=tok-" + iid)
        self.assertEqual(body["data"]["meeting"]["state"], "closed")
        published = self.show_state.calls[-1]
        self.assertEqual(published["state"], "closed")
        self.assertIsNone(published["phase"])
        self.assertEqual(published["share_url"], body["data"]["share_url"])

    async def test_close_degrades_when_share_module_or_token_missing(self):
        status, body = await self._post("/api/meeting/start", {})
        iid = body["data"]["instance_id"]
        with patch.dict(sys.modules, {"server.share_token": None}):
            status, body = await self._post("/api/meeting/close", {"instance_id": iid})
        self.assertEqual(status, 200)
        self.assertIsNone(body["data"]["share_url"])
        self.assertIsNone(self.show_state.calls[-1]["share_url"])

        status, body = await self._post("/api/meeting/start", {})
        iid = body["data"]["instance_id"]
        fake_none = SimpleNamespace(mint_share_token=lambda _mid: None,
                                    public_base_url=REAL_SHARE_TOKEN.public_base_url)
        with patch.dict(sys.modules, {"server.share_token": fake_none}):
            status, body = await self._post("/api/meeting/close", {"instance_id": iid})
        self.assertEqual(status, 200)
        self.assertIsNone(body["data"]["share_url"])

    async def test_close_with_real_share_token_module(self):
        # 真模块 + 临时密钥：close 返回可解析的单场 token；测完 env 自动还原。
        env = {"KUNYU_MINUTES_SHARE_KEY": "unit-test-share-key",
               "KUNYU_PUBLIC_BASE_URL": "https://ex.test"}
        with patch.dict(sys.modules, {"server.share_token": REAL_SHARE_TOKEN}), \
                patch.dict(os.environ, env):
            status, body = await self._post("/api/meeting/start", {})
            iid = body["data"]["instance_id"]
            status, body = await self._post("/api/meeting/close", {"instance_id": iid})
            share_url = body["data"]["share_url"]
            self.assertRegex(share_url, r"^https://ex\.test/after-meeting\.html\?t=v1\.")
            token = share_url.split("?t=", 1)[1]
            parsed = REAL_SHARE_TOKEN.parse_share_token(token)
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed["meeting_id"], iid)
            published = self.show_state.calls[-1]
        self.assertEqual(status, 200)
        self.assertEqual(published["share_url"], share_url)

    async def test_close_real_share_module_without_key_degrades(self):
        # 真模块但未配 KUNYU_MINUTES_SHARE_KEY：mint 返回 None，close 仍成功。
        env = {"KUNYU_MINUTES_SHARE_KEY": "",
               "KUNYU_PUBLIC_BASE_URL": "https://ex.test"}
        with patch.dict(sys.modules, {"server.share_token": REAL_SHARE_TOKEN}), \
                patch.dict(os.environ, env):
            status, body = await self._post("/api/meeting/start", {})
            iid = body["data"]["instance_id"]
            status, body = await self._post("/api/meeting/close", {"instance_id": iid})
            published = self.show_state.calls[-1]
        self.assertEqual(status, 200)
        self.assertIsNone(body["data"]["share_url"])
        self.assertIsNone(published["share_url"])
        self.assertEqual(body["data"]["meeting"]["state"], "closed")

    async def test_close_without_public_base_url_omits_share_url_with_reason(self):
        # #253：没配 KUNYU_PUBLIC_BASE_URL 就不签发，也绝不回退到请求 Host。
        env = {"KUNYU_MINUTES_SHARE_KEY": "unit-test-share-key",
               "KUNYU_PUBLIC_BASE_URL": ""}
        with patch.dict(sys.modules, {"server.share_token": REAL_SHARE_TOKEN}), \
                patch.dict(os.environ, env), \
                self.assertLogs("server.meeting_routes", level="WARNING") as logs:
            status, body = await self._post("/api/meeting/start", {})
            iid = body["data"]["instance_id"]
            status, body = await self._post("/api/meeting/close", {"instance_id": iid})
            published = self.show_state.calls[-1]
        self.assertEqual(status, 200)
        self.assertIsNone(body["data"]["share_url"])
        self.assertEqual(body["data"]["share_url_omitted"],
                         "KUNYU_PUBLIC_BASE_URL 未配置")
        self.assertIsNone(published["share_url"])
        self.assertTrue(any("KUNYU_PUBLIC_BASE_URL" in line for line in logs.output),
                        logs.output)
        wire = json.dumps(body, ensure_ascii=False)
        self.assertNotIn("127.0.0.1", wire)
        self.assertNotIn("after-meeting.html", wire)

    async def test_close_uses_public_base_url_prefix_including_path(self):
        # 公网入口带路径前缀（反代挂载）时，分享链接必须原样沿用该前缀。
        env = {"KUNYU_MINUTES_SHARE_KEY": "unit-test-share-key",
               "KUNYU_PUBLIC_BASE_URL": "https://kunyu.example.com/kunyu/"}
        with patch.dict(sys.modules, {"server.share_token": REAL_SHARE_TOKEN}), \
                patch.dict(os.environ, env):
            status, body = await self._post("/api/meeting/start", {})
            iid = body["data"]["instance_id"]
            status, body = await self._post("/api/meeting/close", {"instance_id": iid})
            published = self.show_state.calls[-1]
        self.assertEqual(status, 200)
        share_url = body["data"]["share_url"]
        self.assertRegex(share_url,
                         r"^https://kunyu\.example\.com/kunyu/after-meeting\.html\?t=v1\.")
        self.assertNotIn("share_url_omitted", body["data"])
        self.assertEqual(published["share_url"], body["data"]["share_url"])

    async def test_state_and_list_tolerate_old_record_without_starts_at(self):
        old = {"instance_id": "oldrecord1", "program_session_id": "oldrecord1",
               "state": "live", "started_at": 1_000_000, "event_id": None,
               "ended_at": None, "agenda": None, "title": "旧记录"}
        (Path(self._tmp.name) / "oldrecord1.json").write_text(
            json.dumps(old), encoding="utf-8")
        response = await self.client.get("/api/meeting/state",
                                         params={"instance_id": "oldrecord1"})
        self.assertEqual(response.status, 200)
        data = (await response.json())["data"]
        self.assertEqual(data["meeting"], dict(old, host=None))
        self.assertIsNone(data["meeting"]["host"])  # 旧记录主持人未记录，不用 id 冒充
        self.assertNotIn("starts_at", data["meeting"])
        response = await self.client.get("/api/meeting/list")
        self.assertEqual(response.status, 200)
        payload = (await response.json())["data"]
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["meetings"][0]["instance_id"], "oldrecord1")
        self.assertIsNone(payload["meetings"][0]["host"])

    async def test_prepare_and_start_host_lifecycle(self):
        status, body = await self._post("/api/meeting/prepare",
                                        {"host": "  张三  ", "title": "发布会"})
        self.assertEqual(status, 200)
        iid = body["data"]["instance_id"]
        self.assertEqual(body["data"]["host"], "张三")
        self.assertEqual(self.registry.get(iid)["host"], "张三")
        # start 不带 host：保留 prepare 存的值。
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["meeting"]["host"], "张三")
        response = await self.client.get("/api/meeting/state", params={"instance_id": iid})
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["data"]["meeting"]["host"], "张三")
        response = await self.client.get("/api/meeting/list")
        payload = (await response.json())["data"]
        self.assertEqual(payload["meetings"][0]["host"], "张三")

    async def test_start_host_override_and_without_prepare_persists(self):
        status, body = await self._post("/api/meeting/prepare", {"host": "张三", "title": "会"})
        self.assertEqual(status, 200)
        iid = body["data"]["instance_id"]
        # start 带 host：覆盖 prepare 的值。
        status, body = await self._post("/api/meeting/start", {"host": " 王五 "})
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["meeting"]["host"], "王五")
        self.assertEqual(self.registry.get(iid)["host"], "王五")
        # 无 prepare 直接 start 带 host：也持久化。
        status, body = await self._post("/api/meeting/close", {"instance_id": iid})
        self.assertEqual(status, 200)
        status, body = await self._post("/api/meeting/start", {"host": "李四"})
        self.assertEqual(status, 200)
        new_iid = body["data"]["instance_id"]
        self.assertEqual(body["data"]["meeting"]["host"], "李四")
        self.assertEqual(self.registry.get(new_iid)["host"], "李四")

    async def test_host_validation_and_blank(self):
        status, body = await self._post("/api/meeting/prepare", {"host": 123})
        self.assertEqual(status, 400)
        self.assertEqual(body["message"], "host must be a string")
        status, body = await self._post("/api/meeting/prepare", {"host": "   "})
        self.assertEqual(status, 200)
        self.assertIsNone(body["data"]["host"])
        self.assertIsNone(body["data"]["meeting"]["host"])


class AutoLiveSchedulerTest(unittest.IsolatedAsyncioTestCase):
    """starts_at 到点自动开局：fake clock/registry/runner/rtc/show_state，不连真实服务。"""

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.now = [1_000_000.0]
        self.registry = MeetingRegistry(root=self.root, clock=lambda: self.now[0])
        self.rtc = SimpleNamespace(
            ensure_program_session=AsyncMock(),
            close_program_session=AsyncMock(),
        )
        self.runner = MagicMock()
        self.runner.start.return_value = {"running": True, "sessionid": "x", "brain": {}}
        self.runner.stop.return_value = {"running": False}
        self.runner.status.return_value = {"running": False, "brain": {}}
        self._runner_patch = patch.dict(
            sys.modules, {"host.runner": SimpleNamespace(runner=self.runner)})
        self._runner_patch.start()
        self.addCleanup(self._runner_patch.stop)

        self.show_state = FakeShowState()
        self.app = web.Application()
        self.app["rtc_manager"] = self.rtc
        self.app[SHOW_STATE] = self.show_state
        setup_meeting_routes(self.app, registry=self.registry, auto_live=False)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.starter = MeetingAutoStarter(self.app, self.registry,
                                          clock=lambda: self.now[0],
                                          interval=0.2, retry_sec=10, max_attempts=5)

    def _now_ms(self):
        return int(self.now[0] * 1000)

    def _prepare_overdue(self, **overrides):
        payload = {"title": "到期会", "agenda": {"title": "到期会"},
                   "event": {"name": "E"}}
        payload.update(overrides)
        starts_at = payload.pop("starts_at", self._now_ms() - 1_000)
        return self.registry.prepare(starts_at=starts_at, **payload)

    async def _post(self, path, payload):
        response = await self.client.post(path, json=payload)
        return response.status, await response.json()

    async def test_overdue_starts_once_with_playback_only_defaults(self):
        record = self._prepare_overdue()
        iid = record["instance_id"]
        result = await self.starter.tick()
        self.assertEqual(result["action"], "started")
        live = self.registry.get(iid)
        self.assertEqual(live["state"], "live")
        self.assertEqual(live["started_at"], self._now_ms())
        self.assertEqual(live["starts_at"], self._now_ms() - 1_000)  # 预约留档
        self.rtc.ensure_program_session.assert_awaited_once_with(iid)
        self.rtc.close_program_session.assert_not_awaited()
        # 无媒体首帧也开局：仅播放（不听会）= loopback + capture=none。
        self.runner.start.assert_called_once_with(
            iid, {"title": "到期会"}, "loopback", None, None, iid,
            capture="none", event={"name": "E"}, start_at=0)
        published = self.show_state.calls[-1]
        self.assertTrue(published["running"])
        self.assertEqual(published["state"], "discussing")
        self.assertIsNone(published["phase"])
        self.assertEqual(published["instance_id"], iid)
        self.assertEqual(published["title"], "到期会")
        # 再 tick：已 live，不再启动。
        self.assertEqual((await self.starter.tick())["action"], "idle")
        self.assertEqual(self.runner.start.call_count, 1)

    async def test_future_starts_at_waits_until_due(self):
        record = self._prepare_overdue(starts_at=self._now_ms() + 5_000)
        result = await self.starter.tick()
        self.assertEqual(result["action"], "waiting")
        self.rtc.ensure_program_session.assert_not_awaited()
        self.runner.start.assert_not_called()
        self.now[0] += 6
        self.assertEqual((await self.starter.tick())["action"], "started")
        self.assertEqual(self.registry.get(record["instance_id"])["state"], "live")
        self.assertEqual(self.runner.start.call_count, 1)

    async def test_without_starts_at_never_auto_starts(self):
        self.registry.prepare(title="手动会")
        self.assertEqual((await self.starter.tick())["action"], "idle")
        self.rtc.ensure_program_session.assert_not_awaited()
        self.runner.start.assert_not_called()

    async def test_manual_start_first_scheduler_skips(self):
        self._prepare_overdue()
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 200)
        self.assertEqual(self.registry.active()["state"], "live")
        self.runner.start.assert_called_once()  # 人工那一次
        self.assertEqual((await self.starter.tick())["action"], "idle")
        self.assertEqual(self.runner.start.call_count, 1)

    async def test_scheduler_first_manual_start_does_not_double_start(self):
        record = self._prepare_overdue()
        iid = record["instance_id"]
        self.assertEqual((await self.starter.tick())["action"], "started")
        self.runner.start.assert_called_once()
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 409)
        self.assertEqual(body["message"], "meeting already live: " + iid)
        self.assertEqual(self.runner.start.call_count, 1)

    async def test_active_claim_blocks_manual_start_until_released(self):
        record = self._prepare_overdue()
        iid = record["instance_id"]
        self.assertIsNotNone(self.registry.claim_start(iid, token="scheduler-inflight",
                                                       ttl_ms=60_000))
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 409)
        self.assertEqual(body["message"], "meeting start already in progress: " + iid)
        self.runner.start.assert_not_called()
        self.assertEqual((await self.starter.tick())["action"], "skipped")
        self.assertTrue(self.registry.release_start_claim(iid, token="scheduler-inflight"))
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 200)
        self.assertEqual(self.registry.get(iid)["state"], "live")
        self.assertEqual(self.runner.start.call_count, 1)

    async def test_close_cancels_scheduled_start_forever(self):
        record = self._prepare_overdue()
        iid = record["instance_id"]
        status, body = await self._post("/api/meeting/close", {"instance_id": iid})
        self.assertEqual(status, 200)
        self.assertEqual(self.registry.get(iid)["state"], "closed")
        self.assertEqual((await self.starter.tick())["action"], "idle")
        self.rtc.ensure_program_session.assert_not_awaited()
        self.runner.start.assert_not_called()

    async def test_restart_overdue_record_starts_immediately_once(self):
        record = self._prepare_overdue(starts_at=self._now_ms() - 2 * 3600 * 1000)
        iid = record["instance_id"]
        # 模拟进程重启：同一 registry 目录，新 MeetingRegistry / 新 app / 新 ticker。
        restarted_registry = MeetingRegistry(root=self.root, clock=lambda: self.now[0])
        restarted_app = web.Application()
        restarted_app["rtc_manager"] = self.rtc
        restarted_app[SHOW_STATE] = self.show_state
        setup_meeting_routes(restarted_app, registry=restarted_registry, auto_live=False)
        restarted = MeetingAutoStarter(restarted_app, restarted_registry,
                                       clock=lambda: self.now[0], interval=0.2,
                                       retry_sec=10, max_attempts=5)
        results = await asyncio.gather(restarted.tick(), self.starter.tick())
        self.assertEqual(sum(1 for item in results if item["action"] == "started"), 1)
        live = restarted_registry.get(iid)
        self.assertEqual(live["state"], "live")
        self.assertEqual(self.runner.start.call_count, 1)

    async def test_runner_failure_keeps_reservation_then_retries(self):
        record = self._prepare_overdue()
        iid = record["instance_id"]
        self.runner.start.side_effect = ValueError("runner refused")
        result = await self.starter.tick()
        self.assertEqual(result["action"], "failed")
        self.assertEqual(result["attempt"], 1)
        self.assertEqual(self.runner.start.call_count, 1)
        self.rtc.close_program_session.assert_awaited_once_with(iid)
        self.runner.stop.assert_not_called()  # runner.start 自己回滚，不误杀
        stored = self.registry.get(iid)
        self.assertEqual(stored["state"], "starting")  # 预约保留可重试
        self.assertIsNone(stored["started_at"])
        self.assertNotIn("start_claim", stored)
        self.assertEqual(stored["last_start_error"], "runner refused")
        self.assertEqual((await self.starter.tick())["action"], "skipped")  # 退避中
        self.assertEqual(self.runner.start.call_count, 1)
        self.now[0] += 11
        self.runner.start.side_effect = None
        self.assertEqual((await self.starter.tick())["action"], "started")
        self.assertEqual(self.registry.get(iid)["state"], "live")
        self.assertEqual(self.runner.start.call_count, 2)  # 每次 tick 最多一次

    async def test_failures_pause_autostart_but_manual_start_still_works(self):
        starter = MeetingAutoStarter(self.app, self.registry, clock=lambda: self.now[0],
                                     interval=0.2, retry_sec=1, max_attempts=2)
        record = self._prepare_overdue()
        iid = record["instance_id"]
        self.runner.start.side_effect = RuntimeError("boom-1")
        self.assertEqual((await starter.tick())["action"], "failed")
        self.now[0] += 2
        self.assertEqual((await starter.tick())["action"], "failed")
        paused = self.registry.get(iid)
        self.assertTrue(paused["auto_start_paused"])
        self.assertEqual(paused["state"], "starting")
        self.assertEqual((await starter.tick())["action"], "skipped")
        self.assertEqual(self.runner.start.call_count, 2)
        self.runner.start.side_effect = None
        status, body = await self._post("/api/meeting/start", {})
        self.assertEqual(status, 200)  # 人工无视暂停，仍可开局
        self.assertEqual(self.registry.get(iid)["state"], "live")
        self.assertEqual(self.runner.start.call_count, 3)

    async def test_concurrent_ticks_start_only_once(self):
        record = self._prepare_overdue()
        iid = record["instance_id"]
        ensured = []

        async def _ensure(sid):
            ensured.append(sid)
            await asyncio.sleep(0)  # 让另一个 tick 抢在同一窗口里

        self.rtc.ensure_program_session = _ensure
        results = await asyncio.gather(self.starter.tick(), self.starter.tick())
        self.assertEqual(sum(1 for item in results if item["action"] == "started"), 1)
        self.assertEqual(ensured, [iid])
        self.runner.start.assert_called_once()
        self.assertEqual(self.registry.get(iid)["state"], "live")

    async def test_setup_respects_env_disable(self):
        app = web.Application()
        with patch.dict(os.environ, {"KUNYU_MEETING_AUTOSTART": "0"}):
            setup_meeting_routes(app, registry=self.registry)
        self.assertNotIn(AUTOSTART_KEY, app)


class AutoLiveLifecycleTest(unittest.IsolatedAsyncioTestCase):
    """setup_meeting_routes 注册的 app startup/cleanup ticker（真时钟、短间隔）。"""

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.registry = MeetingRegistry(root=Path(self._tmp.name))
        self.rtc = SimpleNamespace(ensure_program_session=AsyncMock(),
                                   close_program_session=AsyncMock())
        self.runner = MagicMock()
        self.runner.start.return_value = {"running": True}
        self.runner.stop.return_value = {"running": False}
        self._runner_patch = patch.dict(
            sys.modules, {"host.runner": SimpleNamespace(runner=self.runner)})
        self._runner_patch.start()
        self.addCleanup(self._runner_patch.stop)

        self.app = web.Application()
        self.app["rtc_manager"] = self.rtc
        self.app[SHOW_STATE] = FakeShowState()
        setup_meeting_routes(self.app, registry=self.registry, auto_live=True,
                             auto_live_interval=0.2)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_startup_ticker_starts_overdue_and_cleanup_cancels(self):
        record = self.registry.prepare(title="到点会",
                                       starts_at=int(time.time() * 1000) - 1_000)
        iid = record["instance_id"]
        deadline = time.time() + 3.0
        while time.time() < deadline and self.registry.get(iid)["state"] != "live":
            await asyncio.sleep(0.05)
        self.assertEqual(self.registry.get(iid)["state"], "live")
        self.runner.start.assert_called_once()
        starter = self.app[AUTOSTART_KEY]
        self.assertIsNotNone(starter._task)
        await self.client.close()
        self.assertIsNone(starter._task)  # cleanup 取消 ticker


if __name__ == "__main__":
    unittest.main()
