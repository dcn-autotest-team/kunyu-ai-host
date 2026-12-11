"""彩排节目单持久化：空态、PUT/版本 CAS、会议键隔离、鉴权、原子写、路由语义。"""
import asyncio
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.rehearsal_plan import (MAX_PLAN_BYTES, ROUTE, RehearsalPlanStore,
                                   setup_rehearsal_plan_routes)

PLAN = {
    "cues": [{"id": "cue-1", "title": "开场", "kind": "fixed", "minutes": 5,
              "owner": "主持", "content": "各位好。", "deck": None,
              "meta": {"tags": ["a", "b"], "n": 1}}],
    "notes": {"theme": "深空"},
}


def make_app(root, authorized=lambda req: True, clock=None):
    app = web.Application()
    setup_rehearsal_plan_routes(app, authorized, root=root, clock=clock)
    return app


class RehearsalPlanApiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "rehearsal"
        self.now = 1_800_000_000
        self.client = TestClient(TestServer(make_app(
            self.root, clock=lambda: self.now)))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def put(self, body):
        resp = await self.client.put(ROUTE, json=body)
        payload = await resp.json()
        return resp.status, payload, resp

    async def get(self, **params):
        resp = await self.client.get(ROUTE, params=params)
        payload = await resp.json()
        return resp.status, payload, resp

    def body(self, **over):
        body = {"rundown_id": "plan-1", "meeting_key": "evt-1", "actor": "ops",
                "version": 0, "plan": PLAN}
        body.update(over)
        return body

    # 1. 空库 GET → plan:null, version:0（200，不要 404）
    async def test_get_empty_returns_null_and_zero(self):
        status, payload, resp = await self.get(rundown_id="plan-1")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"plan": None, "version": 0})
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))

    # 2. PUT v0 → v1；GET 回读一致（含嵌套结构）
    async def test_put_then_get_roundtrip(self):
        status, payload, _ = await self.put(self.body())
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["updated_at"], "2027-01-15T08:00:00Z")
        status, got, _ = await self.get(rundown_id="plan-1", meeting_key="evt-1")
        self.assertEqual(status, 200)
        self.assertEqual(got["version"], 1)
        record = got["plan"]
        self.assertEqual(record["rundown_id"], "plan-1")
        self.assertEqual(record["meeting_key"], "evt-1")
        self.assertEqual(record["actor"], "ops")
        self.assertEqual(record["updated_by"], "ops")
        self.assertEqual(record["version"], 1)
        self.assertIsInstance(record["updated_at"], str)
        self.assertEqual(record["plan"], PLAN)  # 嵌套 dict/list 原样往返
        # 不带 meeting_key 也能读（纯彩排场景）
        status, bare, _ = await self.get(rundown_id="plan-1")
        self.assertEqual((status, bare["version"]), (200, 1))

    # 3. 并发版本冲突：先 v0，再 v0（内容不同）→ 409 current_version=1，带 updated_by
    async def test_version_conflict_then_retry(self):
        status, first, _ = await self.put(self.body())
        self.assertEqual((status, first["version"]), (200, 1))
        changed = dict(PLAN, cues=[dict(PLAN["cues"][0], title="开场·改")])
        status, conflict, _ = await self.put(self.body(version=0, plan=changed))
        self.assertEqual(status, 409)
        self.assertEqual(conflict["message"], "节目单已被更新")
        self.assertEqual(conflict["current_version"], 1)
        self.assertEqual(conflict["updated_at"], "2027-01-15T08:00:00Z")
        # 横幅要回答「谁改的」：409 必须带 updated_by，不能只给版本号。
        self.assertEqual(conflict["updated_by"], "ops")
        status, second, _ = await self.put(self.body(version=1, plan=changed))
        self.assertEqual((status, second["version"]), (200, 2))
        # 无记录时只有 version 0 可以写；凭空给大版本号 → 409 current_version 0
        status, none_yet, _ = await self.put(
            self.body(rundown_id="plan-2", version=3))
        self.assertEqual(status, 409)
        self.assertEqual(none_yet["current_version"], 0)

    # 3b. 同会议同内容的重发（双窗口 pagehide 兜底 / 重复点击）→ 幂等 200，不写盘、不涨版本
    async def test_identical_content_resend_is_idempotent(self):
        status, first, _ = await self.put(self.body())
        self.assertEqual((status, first["version"]), (200, 1))
        path = self.root / "plan-1.json"
        before = path.read_bytes()
        status, again, _ = await self.put(self.body())
        self.assertEqual(status, 200)
        self.assertEqual(again["version"], 1)
        self.assertTrue(again["idempotent"])
        self.assertEqual(again["updated_at"], first["updated_at"])
        self.assertEqual(path.read_bytes(), before)  # 真的没有第二次写盘
        # 键序不同的同一份内容也算幂等：客户端 JSON 重排不应变成冲突。
        reordered = {"notes": PLAN["notes"], "cues": [dict(cue) for cue in PLAN["cues"]]}
        status, again2, _ = await self.put(self.body(plan=reordered))
        self.assertEqual((status, again2["version"]), (200, 1))
        self.assertTrue(again2["idempotent"])
        # 换成另一场会议的键：那是别的记录，必须照常 409，不能幂等吞掉。
        status, other, _ = await self.put(self.body(meeting_key="evt-2"))
        self.assertEqual(status, 409)
        self.assertEqual(other["current_version"], 1)

    # 4. 非法 rundown_id / actor / plan / version → 400
    async def test_invalid_inputs(self):
        for bad in ("../x", "", "x" * 65, "..", ".", "a/b", "a\\b", "a b"):
            with self.subTest(rundown_id=bad):
                status, payload, _ = await self.get(rundown_id=bad)
                self.assertEqual(status, 400, payload)
                status, payload, _ = await self.put(self.body(rundown_id=bad))
                self.assertEqual(status, 400, payload)
        status, payload, _ = await self.get(rundown_id="plan-1", meeting_key="a b")
        self.assertEqual(status, 400)
        status, payload, _ = await self.get(rundown_id="plan-1", meeting_key="x" * 129)
        self.assertEqual(status, 400)
        for actor in ("", "   ", "x" * 65, None, 7):
            with self.subTest(actor=actor):
                status, payload, _ = await self.put(self.body(actor=actor))
                self.assertEqual(status, 400, payload)
        for plan in ([], "plan", 3, None):
            with self.subTest(plan=plan):
                status, payload, _ = await self.put(self.body(plan=plan))
                self.assertEqual(status, 400, payload)
        oversized = {"blob": "x" * (MAX_PLAN_BYTES + 1)}
        status, payload, _ = await self.put(self.body(plan=oversized))
        self.assertEqual(status, 400)
        for version in (-1, True, "1", 1.5, None):
            with self.subTest(version=version):
                status, payload, _ = await self.put(self.body(version=version))
                self.assertEqual(status, 400, payload)
        # 非法请求不能留下文件
        self.assertFalse(self.root.exists())

    # 5. meeting_key 不匹配 → null，不串台
    async def test_meeting_key_isolation(self):
        status, _, _ = await self.put(self.body(meeting_key="evt-1"))
        self.assertEqual(status, 200)
        status, other, _ = await self.get(rundown_id="plan-1", meeting_key="evt-2")
        self.assertEqual((status, other), (200, {"plan": None, "version": 0}))
        status, same, _ = await self.get(rundown_id="plan-1", meeting_key="evt-1")
        self.assertEqual((status, same["version"]), (200, 1))
        # 不同会议键但版本已过期：409 里带服务端 meeting_key，客户端能判断串台
        status, conflict, _ = await self.put(self.body(meeting_key="evt-2", version=0))
        self.assertEqual(status, 409)
        self.assertEqual(conflict["current_version"], 1)
        self.assertEqual(conflict["meeting_key"], "evt-1")
        # 空 meeting_key 是纯彩排，也只能匹配空键记录
        status, _, _ = await self.put(self.body(rundown_id="plan-3", meeting_key=""))
        self.assertEqual(status, 200)
        status, pure, _ = await self.get(rundown_id="plan-3", meeting_key="evt-1")
        self.assertEqual(pure, {"plan": None, "version": 0})

    # 6. 鉴权失败 → 401（authorized 恒 False），且没有副作用
    async def test_authorized_false_blocks_get_and_put(self):
        app = make_app(self.root, authorized=lambda req: False)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            resp = await client.get(ROUTE, params={"rundown_id": "plan-1"})
            self.assertEqual(resp.status, 401)
            self.assertEqual((await resp.json())["code"], "unauthorized")
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
            resp = await client.put(ROUTE, json=self.body())
            self.assertEqual(resp.status, 401)
        finally:
            await client.close()
        self.assertFalse(self.root.exists())

    # 7. 原子写：JSON 可解析、权限 0600、无临时文件残留
    async def test_atomic_write_is_parseable_0600_and_no_temp_leftovers(self):
        status, payload, _ = await self.put(self.body())
        self.assertEqual(status, 200)
        path = self.root / "plan-1.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((record["version"], record["plan"]), (1, PLAN))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.root.glob("*.tmp")], [])

    # 8. 路由注册：GET/PUT 可达，其他方法 405、未知路径 404，不被吞
    async def test_route_methods(self):
        for method in ("post", "patch", "delete"):
            resp = await getattr(self.client, method)(ROUTE, json={})
            self.assertEqual(resp.status, 405, method)
            self.assertEqual(resp.headers.get("Allow"), "GET, PUT")
        resp = await self.client.head(ROUTE + "?rundown_id=plan-1")
        self.assertEqual(resp.status, 200)
        resp = await self.client.get("/api/show/rehearsal-plan-unknown")
        self.assertEqual(resp.status, 404)

    # 9. 损坏 JSON：GET/PUT 500 且不覆盖原文件（不静默当空态）
    async def test_corrupt_record_is_explicit_and_never_overwritten(self):
        self.root.mkdir(parents=True)
        path = self.root / "plan-1.json"
        broken = b'{"rundown_id": "plan-1", "version": 1, "plan": '
        path.write_bytes(broken)
        status, payload, _ = await self.get(rundown_id="plan-1")
        self.assertEqual(status, 500)
        self.assertEqual(payload["code"], "rehearsal_plan_corrupt")
        status, payload, _ = await self.put(self.body())
        self.assertEqual(status, 500)
        self.assertEqual(path.read_bytes(), broken)

    # 并发 PUT（同一基准 version=0）：同内容重发幂等，只写一次、版本停在 1
    async def test_concurrent_identical_puts_write_once(self):
        results = await asyncio.gather(*(self.put(self.body()) for _ in range(6)))
        statuses = [status for status, _, _ in results]
        payloads = [payload for _, payload, _ in results]
        self.assertEqual(statuses, [200] * 6, statuses)  # 六个窗口都不该看到冲突横幅
        self.assertEqual(sum(1 for payload in payloads if not payload.get("idempotent")), 1)
        self.assertEqual({payload["version"] for payload in payloads}, {1})
        record = json.loads((self.root / "plan-1.json").read_text(encoding="utf-8"))
        self.assertEqual(record["version"], 1)

    # 并发 PUT（同一基准 version=0、内容各不相同）：恰好一个 200，其余 409，最终版本 1
    async def test_concurrent_different_puts_have_single_winner(self):
        bodies = [self.body(plan={"cues": [dict(PLAN["cues"][0], title="窗口 %d" % i)]})
                  for i in range(6)]
        results = await asyncio.gather(*(self.put(body) for body in bodies))
        statuses = [status for status, _, _ in results]
        self.assertEqual(statuses.count(200), 1, statuses)
        self.assertEqual(statuses.count(409), 5, statuses)
        record = json.loads((self.root / "plan-1.json").read_text(encoding="utf-8"))
        self.assertEqual(record["version"], 1)

    # 环境变量覆盖存储目录（测试/隔离实例用）
    async def test_env_root_override(self):
        target = Path(self.tmp.name) / "env-root"
        with patch.dict(os.environ, {"KUNYU_REHEARSAL_ROOT": str(target)}):
            store = RehearsalPlanStore(clock=lambda: self.now)
            record = await store.save(rundown_id="plan-env", meeting_key="",
                                      actor="ops", version=0, plan=PLAN)
        self.assertEqual(record["version"], 1)
        self.assertEqual(json.loads((target / "plan-env.json").read_text("utf-8"))["plan"],
                         PLAN)


if __name__ == "__main__":
    unittest.main()
