"""P0 热修：会议隔离回归。

覆盖两处线上已复现的泄漏/污染：
  1. 纪要 GET /api/host/minutes 显式 meeting_id 查不到时必须 404，不回退最新。
  2. KB 写入类接口（upload/manual/rebuild）缺 meeting_id 时必须 400，绝不落到
     共享 default。

用临时 SQLite（MEETING_DB 指向临时目录）与 aiohttp TestServer，
不触碰 meeting_host/ 下的真实数据。
"""
import os
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.kb.base import (
    meeting_id_scope,
    require_meeting_id,
    validate_meeting_id,
)
from host.minutes.store import close_meeting, connect, init_db, touch_meeting
from server import host_routes, kb_routes


class RequireMeetingIdTest(unittest.TestCase):
    def test_validate_still_defaults_for_internal_callers(self):
        self.assertEqual(validate_meeting_id(""), "default")
        self.assertEqual(validate_meeting_id(None), "default")
        self.assertEqual(validate_meeting_id("abc-123"), "abc-123")

    def test_require_rejects_missing(self):
        for bad in ("", None, "   "):
            with self.assertRaises(ValueError):
                require_meeting_id(bad)

    def test_require_rejects_malformed(self):
        with self.assertRaises(ValueError):
            require_meeting_id("../../etc/passwd")

    def test_require_accepts_valid(self):
        self.assertEqual(require_meeting_id("meet_01"), "meet_01")

    def test_scope_tags_empty_as_default(self):
        self.assertEqual(meeting_id_scope(""), "default")
        self.assertEqual(meeting_id_scope(None), "default")
        self.assertEqual(meeting_id_scope("m-1"), "m-1")


class _TmpDbMixin:
    def _use_tmp_db(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="fixB-")
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "meetings.db"
        init_db(self.db)
        self._prev_db = os.environ.get("MEETING_DB")
        os.environ["MEETING_DB"] = str(self.db)

    def tearDown(self):
        prev = getattr(self, "_prev_db", None)
        if prev is None:
            os.environ.pop("MEETING_DB", None)
        else:
            os.environ["MEETING_DB"] = prev


class MinutesIsolationTest(_TmpDbMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._use_tmp_db()
        touch_meeting("sess-A", meeting_id="meet-A", status="closed",
                      db_path=self.db)
        close_meeting("sess-A", db_path=self.db)
        conn = connect(self.db)
        conn.execute(
            "INSERT INTO minutes_docs (meeting_key, md_name, markdown, generated_at) "
            "VALUES ('sess-A', 'A.md', '# meeting A minutes', '2026-12-04T10:00:00')"
        )
        conn.close()
        self.app = web.Application()
        host_routes.setup_host_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_explicit_unknown_meeting_id_returns_404(self):
        resp = await self.client.get("/api/host/minutes?meeting_id=does-not-exist")
        self.assertEqual(resp.status, 404)
        body = await resp.text()
        self.assertEqual(resp.content_type, "application/json")
        import json
        data = json.loads(body)
        self.assertEqual(data.get("code"), "not_found")
        # 关键：绝不能拿到别的会议的纪要
        self.assertNotIn("meeting A minutes", body)

    async def test_explicit_known_meeting_id_returns_its_minutes(self):
        resp = await self.client.get("/api/host/minutes?meeting_id=meet-A")
        self.assertEqual(resp.status, 200)
        body = await resp.text()
        self.assertIn("meeting A minutes", body)

    async def test_no_meeting_id_legacy_falls_back_to_latest(self):
        resp = await self.client.get("/api/host/minutes")
        self.assertEqual(resp.status, 200)
        body = await resp.text()
        self.assertIn("meeting A minutes", body)


class UploadIsolationTest(unittest.IsolatedAsyncioTestCase):
    def _build_app(self):
        app = web.Application()
        kb_routes.setup_kb_routes(app)
        return app

    async def asyncSetUp(self):
        self.client = TestClient(TestServer(self._build_app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_upload_missing_meeting_id_returns_400(self):
        import aiohttp
        form = aiohttp.FormData()
        form.add_field(
            "file", b"hello kb", filename="doc.txt",
            content_type="text/plain",
        )
        resp = await self.client.post("/api/kb/upload", data=form)
        self.assertEqual(resp.status, 400)
        data = await resp.json()
        self.assertEqual(data.get("code"), "invalid")
        self.assertIn("meeting_id", data.get("message", ""))

    async def test_manual_missing_meeting_id_returns_400(self):
        resp = await self.client.post("/api/kb/manual", json={"text": "notes"})
        self.assertEqual(resp.status, 400)
        data = await resp.json()
        self.assertIn("meeting_id", data.get("message", ""))

    async def test_rebuild_missing_meeting_id_returns_400(self):
        resp = await self.client.post("/api/kb/rebuild", json={})
        self.assertEqual(resp.status, 400)
        data = await resp.json()
        self.assertIn("meeting_id", data.get("message", ""))


if __name__ == "__main__":
    unittest.main()
