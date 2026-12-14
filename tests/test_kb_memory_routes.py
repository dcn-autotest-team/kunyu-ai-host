"""#332 meeting-memory HTTP contract: list / soft delete / restore / entries.

Runs a real aiohttp TestServer (ephemeral local port) with the production auth
middleware. No 8010/150/OpenViking is touched.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.kb.local_pack import LocalPackProvider
from host.minutes.store import init_db
from server.auth_middleware import control_auth_middleware
from server.kb_brief_routes import setup_kb_brief_routes
from server.kb_memory_routes import setup_kb_memory_routes

MID = "client-http"


class FakeProvider:
    name = "openviking"


class MemoryRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="kb-mem-http-")
        self.root = Path(self.tmp.name)
        self.db = self.root / "meetings.db"
        init_db(self.db)
        self.provider = LocalPackProvider(root=self.root / "kb", enable_brief=False,
                                          db_path=self.db)
        self.app = web.Application(middlewares=[control_auth_middleware])
        setup_kb_memory_routes(self.app)
        setup_kb_brief_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        for target in ("server.kb_memory_routes.get_provider",
                       "server.kb_brief_routes.get_provider"):
            patcher = patch(target, return_value=self.provider)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.env = patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "",
                                           "EVENT_CONTROL_TOKEN": "",
                                           "KB_MEMORY_INGEST": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)

    async def tearDown(self):
        self.tmp.cleanup()

    async def _write(self, entries, meeting_id=MID, **extra):
        payload = {"meeting_id": meeting_id, "entries": entries, **extra}
        return await self.client.post("/api/kb/memory/entries", json=payload)

    async def test_list_write_delete_restore_roundtrip(self):
        resp = await self._write([
            {"kind": "conclusion", "text": "确定采用方案 B", "source_quote": "我们确定采用方案 B"},
            {"kind": "todo", "text": "张工准备材料", "owner": "张工"},
        ])
        self.assertEqual(resp.status, 200, await resp.text())
        data = (await resp.json())["data"]
        self.assertEqual(data["written"], 2)
        listing = await self.client.get(f"/api/kb/memory?meeting_id={MID}")
        self.assertEqual(listing.status, 200, await listing.text())
        body = (await listing.json())["data"]
        self.assertEqual(body["counts"], {"active": 2, "deleted": 0})
        self.assertEqual({x["kind"] for x in body["items"]}, {"conclusion", "todo"})
        target = next(x for x in body["items"] if x["kind"] == "conclusion")

        deleted = await self.client.post("/api/kb/memory/delete", json={"id": target["id"]})
        self.assertEqual(deleted.status, 200, await deleted.text())
        self.assertTrue((await deleted.json())["data"]["changed"])
        again = await self.client.post("/api/kb/memory/delete", json={"id": target["id"]})
        self.assertFalse((await again.json())["data"]["changed"])
        after = (await (await self.client.get(f"/api/kb/memory?meeting_id={MID}")).json())["data"]
        row = next(x for x in after["items"] if x["id"] == target["id"])
        self.assertFalse(row["active"])
        self.assertIsNotNone(row["deleted_at"])

        restored = await self.client.post("/api/kb/memory/restore", json={"id": target["id"]})
        self.assertTrue((await restored.json())["data"]["changed"])
        again = await self.client.post("/api/kb/memory/restore", json={"id": target["id"]})
        self.assertFalse((await again.json())["data"]["changed"])

    async def test_unknown_id_is_404_and_batch_delete_idempotent(self):
        for path in ("/api/kb/memory/delete", "/api/kb/memory/restore"):
            resp = await self.client.post(path, json={"id": "mem-000000000000"})
            self.assertEqual(resp.status, 404, (path, await resp.text()))
        resp = await self.client.post("/api/kb/memory/delete", json={"meeting_id": "no-such"})
        self.assertEqual(resp.status, 404, await resp.text())
        await self._write([{"kind": "risk", "text": "交付有延期风险"}])
        first = await self.client.post("/api/kb/memory/delete", json={"meeting_id": MID})
        self.assertEqual((await first.json())["data"]["affected"], 1)
        second = await self.client.post("/api/kb/memory/delete", json={"meeting_id": MID})
        self.assertEqual(second.status, 200)
        self.assertFalse((await second.json())["data"]["changed"])
        listing = (await (await self.client.get(f"/api/kb/memory?meeting_id={MID}")).json())["data"]
        self.assertEqual(listing["counts"], {"active": 0, "deleted": 1})

    async def test_write_validation_400(self):
        no_meeting = await self.client.post(
            "/api/kb/memory/entries", json={"entries": [{"kind": "todo", "text": "x"}]})
        self.assertEqual(no_meeting.status, 400)
        blank = await self._write([{"kind": "todo", "text": "x"}], meeting_id="")
        self.assertEqual(blank.status, 400)
        bad_kind = await self._write([{"kind": "draft", "text": "x"}])
        self.assertEqual(bad_kind.status, 400)
        self.assertIn("kind", (await bad_kind.json())["message"])
        no_text = await self._write([{"kind": "todo", "text": ""}])
        self.assertEqual(no_text.status, 400)
        no_entries = await self.client.post(
            "/api/kb/memory/entries", json={"meeting_id": MID, "entries": []})
        self.assertEqual(no_entries.status, 400)

    async def test_limits_31_entries_and_501_chars(self):
        entries = [{"kind": "todo", "text": "长" * 501}]
        entries += [{"kind": "todo", "text": f"待办 {i}"} for i in range(30)]
        resp = await self._write(entries)
        self.assertEqual(resp.status, 200, await resp.text())
        data = (await resp.json())["data"]
        self.assertEqual(data["written"], 30)
        self.assertGreaterEqual(data["truncated_entries"], 1)
        self.assertGreaterEqual(data["truncated_chars"], 1)
        rows = self.provider.memory_list(MID, True, 100)
        self.assertEqual(len(rows), 30)
        longest = max(rows, key=lambda r: len(r["text"]))
        self.assertLessEqual(len(longest["text"]), 500)
        self.assertTrue(longest["text"].endswith("…"))
        resp = await self._write([{"kind": "qa", "question": "哪天上线", "answer": "长" * 501}])
        self.assertEqual(resp.status, 200)
        row = self.provider.memory_list(MID, True, 100)
        qa = next(r for r in row if r["kind"] == "qa")
        self.assertLessEqual(len(qa["answer"]), 500)
        self.assertLessEqual(len(qa["text"]), 500)

    async def test_switch_off_returns_409_and_keeps_rows(self):
        await self._write([{"kind": "conclusion", "text": "历史结论"}])
        with patch.dict(os.environ, {"KB_MEMORY_INGEST": "0"}):
            resp = await self._write([{"kind": "conclusion", "text": "新结论"}])
            self.assertEqual(resp.status, 409, await resp.text())
            self.assertEqual((await resp.json())["code"], "disabled")
            listing = (await (await self.client.get(
                f"/api/kb/memory?meeting_id={MID}")).json())["data"]
            self.assertEqual(listing["counts"], {"active": 1, "deleted": 0})
            self.assertIs(listing["memory_enabled"], False)

    async def test_auth_uses_existing_middleware_semantics(self):
        with patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "secret"}):
            resp = await self.client.get(f"/api/kb/memory?meeting_id={MID}")
            self.assertEqual(resp.status, 401, await resp.text())
            resp = await self.client.get(
                f"/api/kb/memory?meeting_id={MID}",
                headers={"X-Control-Token": "secret"})
            self.assertEqual(resp.status, 200, await resp.text())
            resp = await self.client.post(
                "/api/kb/memory/entries",
                json={"meeting_id": MID, "entries": [{"kind": "todo", "text": "x"}]},
                headers={"X-Control-Token": "secret"})
            self.assertEqual(resp.status, 200, await resp.text())

    async def test_provider_without_memory_support_is_501(self):
        with patch("server.kb_memory_routes.get_provider", return_value=FakeProvider()):
            resp = await self.client.get("/api/kb/memory")
            self.assertEqual(resp.status, 501, await resp.text())

    async def test_brief_contract_stays_pack_only(self):
        await self._write([{"kind": "conclusion", "text": "记忆不应进入 brief docs"}])
        resp = await self.client.get(f"/api/kb/brief?meeting_id={MID}")
        self.assertEqual(resp.status, 200, await resp.text())
        data = (await resp.json())["data"]
        self.assertEqual(data["meeting_id"], MID)
        self.assertIs(data["brief_ready"], False)
        self.assertEqual(data["docs"], [])
        self.assertEqual(data["brief_md"], "")
