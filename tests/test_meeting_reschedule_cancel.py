"""#342 会议改期/取消：HTTP 契约、倒计时/自动开局联动、幂等与 asyncio 任务泄漏。

只连 aiohttp TestServer + fake rtc/runner/show_state；不连 8010/8001/8002/18830/18010。
自动开局用 fake clock 手动 tick，不依赖真实等待；另一类用真时钟 + 短间隔 ticker
检查 reschedule/cancel 前后没有新增/遗留后台任务。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.meeting_registry import MeetingRegistry
from server.meeting_routes import AUTOSTART_KEY, MeetingAutoStarter, setup_meeting_routes
from server.show_routes import SHOW_STATE


class FakeShowState:
    def __init__(self):
        self.calls = []
        self.events = []

    def update_meeting(self, data, now_ms=None):
        self.calls.append(dict(data))

    def record_event(self, action, *, actor=None, code="ok", **detail):
        self.events.append({"action": action, "actor": actor, "code": code, **detail})


def _iso_in(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def _pending_business_tasks():
    """挂起的会议/测试任务；aiohttp 的 accept/RequestHandler 属于测试服务器，不算泄漏。"""
    found = []
    for task in asyncio.all_tasks():
        if task is asyncio.current_task() or task.done():
            continue
        code = getattr(task.get_coro(), "cr_code", None)
        filename = str(getattr(code, "co_filename", ""))
        if "meeting_routes" in filename or "test_meeting_reschedule_cancel" in filename:
            found.append(task)
    return found


class RegistryCancelRescheduleTest(unittest.TestCase):
    """注册表层语义：状态迁移、字段、幂等、在途 claim 清理。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.now = [time.time()]
        self.registry = MeetingRegistry(root=self.root, clock=lambda: self.now[0])

    def _now_ms(self):
        return int(self.now[0] * 1000)

    def _prepared(self, starts_at=None, **extra):
        return self.registry.prepare(
            title="改期会", starts_at=self._now_ms() + 2_000 if starts_at is None else starts_at,
            **extra)

    def test_reschedule_keeps_same_record_and_clears_backoff(self):
        record = self._prepared()
        iid = record["instance_id"]
        self.registry.claim_start(iid, token="auto-test", ttl_ms=60_000)
        self.registry.note_start_failure(iid, token="auto-test", error="boom",
                                        next_at=self._now_ms() + 9_000, max_attempts=5)
        stored = self.registry.get(iid)
        self.assertEqual(stored["auto_start_next_at"], self._now_ms() + 9_000)
        self.assertEqual(self.registry.list(50)[0]["state"], "starting")
        count_before = len(self.registry.list(50))

        updated = self.registry.reschedule(iid, starts_at=self._now_ms() + 60_000,
                                            actor="ops-a", reason="客户改期")
        self.assertEqual(updated["instance_id"], iid)
        self.assertEqual(updated["state"], "starting")
        self.assertEqual(updated["starts_at"], self._now_ms() + 60_000)
        self.assertEqual(updated["rescheduled_by"], "ops-a")
        self.assertEqual(updated["rescheduled_reason"], "客户改期")
        self.assertIsNotNone(updated["rescheduled_at"])
        for key in ("auto_start_attempts", "auto_start_next_at",
                    "auto_start_paused", "last_start_error"):
            self.assertNotIn(key, updated)
        self.assertEqual(len(self.registry.list(50)), count_before)  # 不新建记录

        again = self.registry.reschedule(iid, starts_at=self._now_ms() + 60_000)
        self.assertEqual(again["rescheduled_at"], updated["rescheduled_at"])  # 幂等
        self.assertEqual(again["starts_at"], updated["starts_at"])

    def test_cancel_is_idempotent_and_releases_claim(self):
        record = self._prepared()
        iid = record["instance_id"]
        self.registry.claim_start(iid, token="auto-inflight", ttl_ms=60_000)
        self.assertIn("start_claim", self.registry.get(iid))

        cancelled = self.registry.cancel(iid, actor="ops-b", reason="客户取消")
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(cancelled["cancelled_by"], "ops-b")
        self.assertEqual(cancelled["cancelled_reason"], "客户取消")
        self.assertIsNotNone(cancelled["cancelled_at"])
        self.assertNotIn("start_claim", cancelled)
        self.assertIsNone(self.registry.claim_start(iid, token="late", ttl_ms=60_000))
        self.assertIsNone(self.registry.active())

        again = self.registry.cancel(iid, actor="ops-b", reason="重复调用")
        self.assertEqual(again["cancelled_at"], cancelled["cancelled_at"])
        self.assertEqual(again["cancelled_reason"], "客户取消")  # 不改首次原因
        self.assertEqual(len(self.registry.list(50)), 1)
        # 列表仍能看到这一场（不会凭空消失）。
        self.assertEqual(self.registry.list(50)[0]["state"], "cancelled")

    def test_cancelled_can_be_rescheduled_back_to_planned(self):
        record = self._prepared()
        iid = record["instance_id"]
        self.registry.cancel(iid, reason="先取消")
        revived = self.registry.reschedule(iid, starts_at=self._now_ms() + 30_000)
        self.assertEqual(revived["state"], "starting")
        self.assertEqual(revived["starts_at"], self._now_ms() + 30_000)
        self.assertEqual(revived["cancelled_reason"], "先取消")  # 历史保留
        self.assertEqual(self.registry.active()["instance_id"], iid)

    def test_live_and_closed_reject_mutations(self):
        live = self.registry.create(state="live")
        with self.assertRaisesRegex(ValueError, "not cancellable"):
            self.registry.cancel(live["instance_id"])
        with self.assertRaisesRegex(ValueError, "not reschedulable"):
            self.registry.reschedule(live["instance_id"], starts_at=self._now_ms() + 1_000)
        closed = self.registry.create(state="live")
        self.registry.close(closed["instance_id"])
        with self.assertRaisesRegex(ValueError, "not cancellable"):
            self.registry.cancel(closed["instance_id"])

    def test_missing_instance_and_invalid_reason(self):
        with self.assertRaisesRegex(ValueError, "会议实例不存在"):
            self.registry.cancel("missing01")
        with self.assertRaisesRegex(ValueError, "会议实例不存在"):
            self.registry.reschedule("missing01", starts_at=self._now_ms() + 1_000)
        with self.assertRaisesRegex(ValueError, "reason must be a string"):
            self.registry.cancel(self._prepared()["instance_id"], reason=123)


class _MeetingHttpBase(unittest.IsolatedAsyncioTestCase):
    """共享 app/client/runner 替身；fake clock 锚在真实时间，HTTP 解析也能用。"""

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.registry = MeetingRegistry(root=Path(self._tmp.name), clock=lambda: self.now[0])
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

    def setUp(self):
        self.now = [time.time()]

    def now_ms(self):
        return int(self.now[0] * 1000)

    async def post(self, path, payload):
        response = await self.client.post(path, json=payload)
        return response.status, await response.json()

    async def prepare(self, starts_at=None, **extra):
        payload = {"title": "改期会", "host": "ops", **extra}
        if starts_at is not None:
            payload["starts_at"] = starts_at
        status, body = await self.post("/api/meeting/prepare", payload)
        self.assertEqual(status, 200, body)
        return body["data"]["instance_id"]


class MeetingRescheduleCancelApiTest(_MeetingHttpBase):
    async def test_reschedule_http_contract_and_publish(self):
        iid = await self.prepare(starts_at=_iso_in(3600))
        response = await self.client.get("/api/meeting/state", params={"instance_id": iid})
        before = (await response.json())["data"]["meeting"]
        self.assertEqual(before["state"], "starting")

        status, body = await self.post("/api/meeting/reschedule", {
            "instance_id": iid, "starts_at": _iso_in(7200),
            "actor": "ops-a", "reason": "客户改期",
        })
        self.assertEqual(status, 200)
        data = body["data"]
        self.assertEqual(data["instance_id"], iid)
        self.assertEqual(data["state"], "starting")
        self.assertEqual(data["previous_starts_at"], before_ts := before["starts_at"])
        self.assertNotEqual(data["starts_at"], before_ts)
        self.assertEqual(data["meeting"]["rescheduled_by"], "ops-a")
        self.assertEqual(data["meeting"]["rescheduled_reason"], "客户改期")
        # 观众屏/大屏拿到的仍是同一条记录的新时间（倒计时重算）。
        published = self.show_state.calls[-1]
        self.assertEqual(published["state"], "starting")
        self.assertEqual(published["phase"], "starting")
        self.assertEqual(published["starts_at"], data["starts_at"])
        # 审计：actor + 原因 + 新旧时间。
        event = self.show_state.events[-1]
        self.assertEqual(event["action"], "meeting_rescheduled")
        self.assertEqual(event["actor"], "ops-a")
        self.assertEqual(event["args"]["reason"], "客户改期")
        self.assertEqual(event["args"]["previous_starts_at"], before_ts)
        # 同一张记录，列表不新增。
        response = await self.client.get("/api/meeting/list")
        self.assertEqual(response.status, 200)
        payload = (await response.json())["data"]
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["meetings"][0]["instance_id"], iid)

    async def test_cancel_http_contract_state_list_and_start_block(self):
        iid = await self.prepare(starts_at=self.now_ms() + 5_000)
        status, body = await self.post("/api/meeting/cancel", {
            "instance_id": iid, "actor": "ops-b", "reason": "客户取消",
        })
        self.assertEqual(status, 200)
        data = body["data"]
        self.assertEqual(data["state"], "cancelled")
        self.assertEqual(data["meeting"]["cancelled_by"], "ops-b")
        self.assertEqual(data["meeting"]["cancelled_reason"], "客户取消")
        published = self.show_state.calls[-1]
        self.assertEqual(published["state"], "cancelled")
        self.assertIsNone(published["phase"])
        self.assertFalse(published["running"])
        self.assertEqual(self.show_state.events[-1]["action"], "meeting_cancelled")

        response = await self.client.get("/api/meeting/state", params={"instance_id": iid})
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["data"]["meeting"]["state"], "cancelled")
        response = await self.client.get("/api/meeting/list")
        payload = (await response.json())["data"]
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["meetings"][0]["state"], "cancelled")

        status, body = await self.post("/api/meeting/start", {"sessionid": iid})
        self.assertEqual(status, 409)
        self.assertEqual(body["message"], "meeting instance is not live")
        self.runner.start.assert_not_called()
        self.rtc.ensure_program_session.assert_not_awaited()

    async def test_idempotent_reschedule_and_cancel(self):
        iid = await self.prepare(starts_at=self.now_ms() + 5_000)
        starts_at = self.now_ms() + 60_000
        status, first = await self.post("/api/meeting/reschedule",
                                        {"instance_id": iid, "starts_at": starts_at})
        self.assertEqual(status, 200)
        status, second = await self.post("/api/meeting/reschedule",
                                         {"instance_id": iid, "starts_at": starts_at})
        self.assertEqual(status, 200)
        self.assertEqual(first["data"]["meeting"]["rescheduled_at"],
                         second["data"]["meeting"]["rescheduled_at"])
        self.assertEqual(len(self.registry.list(50)), 1)

        status, first_cancel = await self.post("/api/meeting/cancel",
                                               {"instance_id": iid, "reason": "一次"})
        self.assertEqual(status, 200)
        status, second_cancel = await self.post("/api/meeting/cancel",
                                                {"instance_id": iid, "reason": "二次"})
        self.assertEqual(status, 200)
        self.assertTrue(second_cancel["data"]["already_cancelled"])
        self.assertEqual(first_cancel["data"]["meeting"]["cancelled_at"],
                         second_cancel["data"]["meeting"]["cancelled_at"])
        self.assertEqual(first_cancel["data"]["meeting"]["cancelled_reason"], "一次")
        self.assertEqual(len(self.registry.list(50)), 1)
        self.runner.start.assert_not_called()

    async def test_reverse_cases_400_404_409(self):
        iid = await self.prepare(starts_at=self.now_ms() + 5_000)
        cases = [
            ("/api/meeting/reschedule", {"instance_id": iid}, 400),
            ("/api/meeting/reschedule",
             {"instance_id": iid, "starts_at": "not-a-time"}, 400),
            ("/api/meeting/reschedule",
             {"instance_id": iid, "starts_at": "2027-01-01T09:00:00"}, 400),  # 无时区
            ("/api/meeting/reschedule",
             {"instance_id": iid, "starts_at": self.now_ms() - 3_600_000}, 400),  # 过去
            ("/api/meeting/reschedule", {"instance_id": "bad id", "starts_at": self.now_ms()}, 400),
            ("/api/meeting/reschedule",
             {"instance_id": "missing01", "starts_at": self.now_ms() + 1_000}, 404),
            ("/api/meeting/cancel", {"instance_id": "missing01"}, 404),
            ("/api/meeting/cancel", {"instance_id": "bad id"}, 400),
            ("/api/meeting/cancel", {"instance_id": iid, "reason": 123}, 400),
        ]
        for path, payload, expected in cases:
            status, body = await self.post(path, payload)
            self.assertEqual(status, expected, (path, payload, body))
            self.assertIn(body["code"], ("invalid", "not_found"))
        # 非法 JSON。
        response = await self.client.post("/api/meeting/cancel", data=b"{",
                                          headers={"Content-Type": "application/json"})
        self.assertEqual(response.status, 400)
        self.assertEqual((await response.json())["message"], "invalid JSON")

        # 已 live 的会：两个动作都拒绝，且不误停 runner。
        status, body = await self.post("/api/meeting/start", {"title": "进行中的会"})
        self.assertEqual(status, 200)
        live_id = body["data"]["instance_id"]
        for path in ("/api/meeting/reschedule", "/api/meeting/cancel"):
            payload = {"instance_id": live_id}
            if path.endswith("reschedule"):
                payload["starts_at"] = self.now_ms() + 60_000
            status, body = await self.post(path, payload)
            self.assertEqual(status, 409)
            expected = ("会议正在进行，请先结束会议再改期" if path.endswith("reschedule")
                        else "会议正在进行，请先结束会议再取消")
            self.assertEqual(body["message"], expected)
        self.assertEqual(self.registry.get(live_id)["state"], "live")
        self.runner.stop.assert_not_called()

        # 已 close 的会：不能取消。
        status, _ = await self.post("/api/meeting/close", {"instance_id": live_id})
        self.assertEqual(status, 200)
        status, body = await self.post("/api/meeting/cancel", {"instance_id": live_id})
        self.assertEqual(status, 409)
        self.assertEqual(body["message"], "会议已结束，不能取消")
        status, body = await self.post("/api/meeting/reschedule",
                                       {"instance_id": live_id,
                                        "starts_at": self.now_ms() + 60_000})
        self.assertEqual(status, 409)
        self.assertEqual(body["message"], "会议已结束，不能改期")

    async def test_unauthenticated_matches_existing_401_semantics(self):
        # 现有控制面中间件/路由守卫对未授权统一 401（不是 403）；新接口沿用，不绕过。
        with patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "test-token",
                                     "EVENT_CONTROL_TOKEN": ""}):
            headers = {"X-Control-Token": "test-token"}
            response = await self.client.post("/api/meeting/prepare",
                                              json={"title": "鉴权会",
                                                    "starts_at": self.now_ms() + 5_000},
                                              headers=headers)
            self.assertEqual(response.status, 200)
            iid = (await response.json())["data"]["instance_id"]
            before = self.registry.get(iid)["starts_at"]

            response = await self.client.post("/api/meeting/reschedule",
                                              json={"instance_id": iid,
                                                    "starts_at": self.now_ms() + 60_000})
            self.assertEqual(response.status, 401)
            self.assertEqual((await response.json())["code"], "invalid")
            response = await self.client.post("/api/meeting/cancel", json={"instance_id": iid})
            self.assertEqual(response.status, 401)
            self.assertEqual(self.registry.get(iid)["starts_at"], before)  # 未授权不改盘
            self.assertEqual(self.registry.get(iid)["state"], "starting")

            response = await self.client.post("/api/meeting/reschedule",
                                              json={"instance_id": iid,
                                                    "starts_at": self.now_ms() + 60_000},
                                              headers=headers)
            self.assertEqual(response.status, 200)
            response = await self.client.post("/api/meeting/cancel", json={"instance_id": iid},
                                              headers=headers)
            self.assertEqual(response.status, 200)


class AutoStartSyncTest(_MeetingHttpBase):
    """fake clock 手动 tick：旧时间作废、新时间生效、取消/在途领取不自动开局。"""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.starter = MeetingAutoStarter(self.app, self.registry,
                                          clock=lambda: self.now[0],
                                          interval=0.2, retry_sec=10, max_attempts=5)

    async def test_reschedule_revokes_old_time_and_installs_new(self):
        iid = await self.prepare(starts_at=self.now_ms() + 2_000)
        old = self.registry.get(iid)["starts_at"]
        self.assertEqual((await self.starter.tick())["action"], "waiting")

        self.now[0] += 0.5
        status, _ = await self.post("/api/meeting/reschedule",
                                    {"instance_id": iid, "starts_at": self.now_ms() + 20_000})
        self.assertEqual(status, 200)
        new = self.registry.get(iid)["starts_at"]
        self.assertGreater(new, old)
        self.now[0] += 3  # 已越过旧时间（base+2s），但还没到新时间
        waiting = await self.starter.tick()
        self.assertEqual(waiting["action"], "waiting")
        self.assertEqual(waiting["starts_at"], new)
        self.runner.start.assert_not_called()

        self.now[0] += 20  # 到新时间
        started = await self.starter.tick()
        self.assertEqual(started["action"], "started")
        self.assertEqual(self.registry.get(iid)["state"], "live")
        self.assertEqual(self.registry.get(iid)["starts_at"], new)  # 预约时间留档
        self.runner.start.assert_called_once()
        self.rtc.ensure_program_session.assert_awaited_once_with(iid)

    async def test_cancel_prevents_autostart_and_minutes(self):
        iid = await self.prepare(starts_at=self.now_ms() + 2_000)
        status, _ = await self.post("/api/meeting/cancel", {"instance_id": iid})
        self.assertEqual(status, 200)
        self.now[0] += 10
        self.assertEqual((await self.starter.tick())["action"], "idle")
        self.runner.start.assert_not_called()
        self.rtc.ensure_program_session.assert_not_awaited()
        self.assertEqual(self.registry.get(iid)["state"], "cancelled")

    async def test_inflight_autostart_canceled_before_runner(self):
        iid = await self.prepare(starts_at=self.now_ms() - 1_000)  # 已到期
        entered = asyncio.Event()
        release = asyncio.Event()

        async def _ensure(sid):
            entered.set()
            await release.wait()

        self.rtc.ensure_program_session = _ensure
        task = asyncio.create_task(self.starter.tick())
        await asyncio.wait_for(entered.wait(), 2)

        status, _ = await self.post("/api/meeting/cancel", {"instance_id": iid})
        self.assertEqual(status, 200)
        release.set()
        result = await asyncio.wait_for(task, 2)
        self.assertEqual(result["action"], "canceled")
        self.runner.start.assert_not_called()
        self.rtc.close_program_session.assert_awaited_once_with(iid)
        self.assertEqual(self.registry.get(iid)["state"], "cancelled")
        self.assertNotIn("start_claim", self.registry.get(iid))
        self.assertEqual(_pending_business_tasks(), [])  # 取消路径没有遗留会议任务

    async def test_inflight_reschedule_yields_then_starts_new_time(self):
        iid = await self.prepare(starts_at=self.now_ms() - 1_000)  # 已到期
        entered = asyncio.Event()
        release = asyncio.Event()

        async def _ensure(sid):
            entered.set()
            await release.wait()

        self.rtc.ensure_program_session = _ensure
        task = asyncio.create_task(self.starter.tick())
        await asyncio.wait_for(entered.wait(), 2)

        status, _ = await self.post("/api/meeting/reschedule",
                                    {"instance_id": iid, "starts_at": self.now_ms() + 5_000})
        self.assertEqual(status, 200)
        release.set()
        result = await asyncio.wait_for(task, 2)
        self.assertEqual(result["action"], "waiting")
        self.assertEqual(result["starts_at"], self.registry.get(iid)["starts_at"])
        self.runner.start.assert_not_called()
        self.rtc.close_program_session.assert_not_awaited()  # 预约仍在，节目会话不回收
        self.assertNotIn("start_claim", self.registry.get(iid))

        self.rtc.ensure_program_session = AsyncMock()
        self.now[0] += 6  # 到新时间
        started = await self.starter.tick()
        self.assertEqual(started["action"], "started")
        self.assertEqual(self.registry.get(iid)["state"], "live")
        self.runner.start.assert_called_once()


class AutoTickerTaskLeakTest(unittest.IsolatedAsyncioTestCase):
    """真时钟 + 0.2s ticker：改期/取消只改记录，不新增也不遗留后台任务。"""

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
        self.show_state = FakeShowState()
        self.app = web.Application()
        self.app["rtc_manager"] = self.rtc
        self.app[SHOW_STATE] = self.show_state
        setup_meeting_routes(self.app, registry=self.registry, auto_live=True,
                             auto_live_interval=0.2)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_reschedule_and_cancel_create_no_background_tasks(self):
        response = await self.client.post("/api/meeting/prepare", json={
            "title": "改期会", "starts_at": int(time.time() * 1000) + 3_600_000})
        self.assertEqual(response.status, 200)
        iid = (await response.json())["data"]["instance_id"]
        starter = self.app[AUTOSTART_KEY]
        await asyncio.sleep(0.3)
        ticker = starter._task
        self.assertIsNotNone(ticker)
        self.assertFalse(ticker.done())

        response = await self.client.post("/api/meeting/reschedule", json={
            "instance_id": iid, "starts_at": int(time.time() * 1000) + 7_200_000})
        self.assertEqual(response.status, 200)
        response = await self.client.post("/api/meeting/cancel", json={"instance_id": iid})
        self.assertEqual(response.status, 200)
        await asyncio.sleep(0.3)

        self.assertIs(self.app[AUTOSTART_KEY]._task, ticker)
        self.assertFalse(ticker.done())
        pending = _pending_business_tasks()
        self.assertEqual(pending, [ticker])  # 只有常驻 ticker，没有按会议起的新任务
        self.assertNotIn("start_claim", self.registry.get(iid))
        self.runner.start.assert_not_called()

        await self.client.close()
        self.assertIsNone(starter._task)  # cleanup 正常取消 ticker


if __name__ == "__main__":
    unittest.main()
