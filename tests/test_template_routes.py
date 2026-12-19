"""#338 会议模板路由（aiohttp，走 venv 门）。

覆盖列表/保存/读取/覆盖/删除、400/401/404/405、64KB 与 name/agenda 上限、客户端 id
拒绝和控制令牌鉴权（#730 起同名模板可 PUT 覆盖、DELETE 删除）。本文件 import aiohttp，
不进免服务静态清单。
"""
import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import template_store  # noqa: E402
from server.auth_middleware import control_auth_middleware  # noqa: E402
from server.template_routes import setup_template_routes  # noqa: E402


def item(title="环节", minutes=5, goal="要点"):
    return {"title": title, "minutes": minutes, "goal": goal}


class TemplateRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "templates"
        self.store = template_store.TemplateStore(self.root)
        app = web.Application()
        app.middlewares.append(control_auth_middleware)
        setup_template_routes(app, self.store)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def test_list_save_and_get(self):
        async with self.client.get("/api/templates") as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()
        self.assertEqual((body["code"], body["data"]["count"]), (0, 0))

        payload = {"name": "季度复盘", "agenda": [item("开场", 5), item("数据", 25, "看三项指标")]}
        async with self.client.post("/api/templates", json=payload) as resp:
            self.assertEqual(resp.status, 200)
            saved = (await resp.json())["data"]
        self.assertRegex(saved["id"], template_store.ID_RE)

        async with self.client.get("/api/templates") as resp:
            data = (await resp.json())["data"]
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["templates"][0]["item_count"], 2)
        self.assertEqual(data["templates"][0]["duration_minutes"], 30)

        async with self.client.get("/api/templates/" + saved["id"]) as resp:
            self.assertEqual(resp.status, 200)
            record = (await resp.json())["data"]
        self.assertEqual(record, saved)

    async def test_empty_agenda_is_allowed_and_listed_as_empty_state(self):
        async with self.client.post("/api/templates", json={"name": "空白", "agenda": []}) as resp:
            self.assertEqual(resp.status, 200)
            saved = (await resp.json())["data"]
        self.assertEqual(saved["agenda"], [])
        async with self.client.get("/api/templates") as resp:
            data = (await resp.json())["data"]
        self.assertEqual((data["templates"][0]["item_count"],
                          data["templates"][0]["duration_minutes"]), (0, 0))

    async def test_invalid_payloads_are_400_and_write_nothing(self):
        cases = [
            {"id": str(uuid.uuid4()), "name": "x", "agenda": []},
            {"name": "字" * (template_store.NAME_MAX + 1), "agenda": []},
            {"name": "x", "agenda": [item() for _ in range(template_store.AGENDA_MAX + 1)]},
            {"name": "x", "agenda": [{"title": 5, "minutes": 5, "goal": ""}]},
            {"name": "x", "agenda": [{"title": "a", "minutes": 0, "goal": ""}]},
            {"name": "x", "agenda": [{"title": "a", "minutes": 5}]},
            {"name": "", "agenda": []},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                async with self.client.post("/api/templates", json=payload) as resp:
                    self.assertEqual(resp.status, 400, payload)
                    body = await resp.json()
                    self.assertEqual(body["code"], "invalid")
        self.assertEqual(self.store.list(), [])

    async def test_body_over_64kb_is_400_not_413(self):
        payload = {"name": "大", "agenda": [item("a", 5, "字" * 70000)]}
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.assertGreater(len(raw), template_store.MAX_BYTES)
        async with self.client.post("/api/templates", data=raw,
                                    headers={"Content-Type": "application/json"}) as resp:
            self.assertEqual(resp.status, 400)
            self.assertEqual((await resp.json())["code"], "invalid")
        self.assertEqual(self.store.list(), [])

    async def test_malformed_json_is_400(self):
        async with self.client.post("/api/templates", data=b"{not json",
                                    headers={"Content-Type": "application/json"}) as resp:
            self.assertEqual(resp.status, 400)

    async def test_id_format_is_400_and_missing_is_404(self):
        # 普通客户端的 `..` 会在 URL 层被规范化成 /api/（拿不到这份路由），
        # 这里验证服务端真正能收到的非法形态：非 uuid、大写 uuid、编码后的穿越段。
        for path in ("/api/templates/not-a-uuid",
                     "/api/templates/" + str(uuid.uuid4()).upper(),
                     "/api/templates/..%2f..%2fx"):
            with self.subTest(path=path):
                async with self.client.get(path) as resp:
                    self.assertEqual(resp.status, 400)
                    self.assertEqual((await resp.json())["code"], "invalid")
        async with self.client.get("/api/templates/" + str(uuid.uuid4())) as resp:
            self.assertEqual(resp.status, 404)
            self.assertEqual((await resp.json())["code"], "not_found")

    async def test_collection_rejects_delete_put_patch(self):
        for method in ("delete", "put", "patch"):
            with self.subTest(method=method):
                async with getattr(self.client, method)("/api/templates") as resp:
                    self.assertEqual(resp.status, 405)

    async def test_replace_keeps_id_and_created_at(self):
        async with self.client.post("/api/templates",
                                    json={"name": "同名模板", "agenda": [item("开场", 5)]}) as resp:
            saved = (await resp.json())["data"]
        async with self.client.put("/api/templates/" + saved["id"],
                                   json={"name": "同名模板", "agenda": [item("新版开场", 8), item("收尾", 3)]}) as resp:
            self.assertEqual(resp.status, 200)
            replaced = (await resp.json())["data"]
        self.assertEqual(replaced["id"], saved["id"])
        self.assertEqual(replaced["created_at"], saved["created_at"])
        self.assertEqual([row["title"] for row in replaced["agenda"]], ["新版开场", "收尾"])
        async with self.client.get("/api/templates/" + saved["id"]) as resp:
            self.assertEqual((await resp.json())["data"], replaced)

    async def test_replace_missing_or_invalid_is_404_and_400(self):
        async with self.client.put("/api/templates/" + str(uuid.uuid4()),
                                   json={"name": "不存在", "agenda": []}) as resp:
            self.assertEqual(resp.status, 404)
            self.assertEqual((await resp.json())["code"], "not_found")
        async with self.client.post("/api/templates", json={"name": "保留", "agenda": []}) as resp:
            saved = (await resp.json())["data"]
        for payload in ({"name": "", "agenda": []},
                        {"name": "x", "agenda": [item() for _ in range(template_store.AGENDA_MAX + 1)]},
                        {"id": str(uuid.uuid4()), "name": "x", "agenda": []}):
            with self.subTest(payload=payload):
                async with self.client.put("/api/templates/" + saved["id"], json=payload) as resp:
                    self.assertEqual(resp.status, 400)
                    self.assertEqual((await resp.json())["code"], "invalid")
        async with self.client.get("/api/templates/" + saved["id"]) as resp:
            self.assertEqual((await resp.json())["data"], saved)
        async with self.client.put("/api/templates/..%2f..%2fx", json={"name": "x", "agenda": []}) as resp:
            self.assertEqual(resp.status, 400)

    async def test_delete_removes_record_and_persists(self):
        async with self.client.post("/api/templates", json={"name": "待删", "agenda": [item()]}) as resp:
            saved = (await resp.json())["data"]
        async with self.client.delete("/api/templates/" + saved["id"]) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual((await resp.json())["data"], {"id": saved["id"], "deleted": True})
        async with self.client.get("/api/templates") as resp:
            self.assertEqual((await resp.json())["data"]["count"], 0)
        async with self.client.get("/api/templates/" + saved["id"]) as resp:
            self.assertEqual(resp.status, 404)
        async with self.client.delete("/api/templates/" + saved["id"]) as resp:
            self.assertEqual(resp.status, 404)
            self.assertEqual((await resp.json())["code"], "not_found")

    async def test_replace_and_delete_require_token_when_configured(self):
        # 不走带令牌的 POST：auth_middleware 会回写会话 cookie，随后无头请求也算授权。
        saved = self.store.create({"name": "授权", "agenda": []})
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "tpl-token"}, clear=False):
            async with self.client.put("/api/templates/" + saved["id"],
                                       json={"name": "授权", "agenda": []}) as resp:
                self.assertEqual(resp.status, 401)
            async with self.client.delete("/api/templates/" + saved["id"]) as resp:
                self.assertEqual(resp.status, 401)
            async with self.client.delete("/api/templates/" + saved["id"],
                                          headers={"X-Control-Token": "tpl-token"}) as resp:
                self.assertEqual(resp.status, 200)
        self.assertEqual(self.store.list(), [])

    async def test_control_token_required_only_when_configured(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "tpl-token"}, clear=False):
            async with self.client.get("/api/templates") as resp:
                self.assertEqual(resp.status, 401)
            async with self.client.post("/api/templates", json={"name": "无令牌", "agenda": []}) as resp:
                self.assertEqual(resp.status, 401)
                self.assertEqual((await resp.json())["code"], "unauthorized")
            self.assertEqual(self.store.list(), [])

            async with self.client.get("/api/templates?token=tpl-token") as resp:
                self.assertEqual(resp.status, 200)
            # 令牌查询参数会回写 HttpOnly cookie；同源后续请求不需要再带令牌。
            async with self.client.get("/api/templates") as resp:
                self.assertEqual(resp.status, 200)

            async with self.client.get("/api/templates",
                                       headers={"X-Control-Token": "wrong"}) as resp:
                self.assertEqual(resp.status, 401)

    async def test_token_header_allows_saving(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "tpl-token"}, clear=False):
            async with self.client.post("/api/templates", json={"name": "带令牌", "agenda": [item()]},
                                        headers={"X-Control-Token": "tpl-token"}) as resp:
                self.assertEqual(resp.status, 200)
                record = (await resp.json())["data"]
            async with self.client.get("/api/templates/" + record["id"],
                                       headers={"X-Control-Token": "tpl-token"}) as resp:
                self.assertEqual(resp.status, 200)


if __name__ == "__main__":
    unittest.main()
