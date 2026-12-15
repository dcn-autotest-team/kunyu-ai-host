"""#345：无参 / meeting_id=default 的纪要接口只解析“最新一份真纪要”。

修前：default 是历史共享键（线上实测 8170 场会），缺省参数会按该键 JOIN 到
任意旧会纪要（12-08）。修后：缺省与 default 和 /api/host/minutes/list 的
latest 同源；没有任何纪要时 404；显式 meeting_id（非 default）/file 语义不变。
"""
import os
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.minutes.store import (
    connect, init_db, latest_minutes_doc, list_minutes_docs,
)
from server import host_routes

OLD = "# 会议纪要 2026-12-08 09:11\n## 议程\n1. 开场与议程说明\n"
NEW = "# 会议纪要 2026-12-14 14:19\n## 结论\n- 新的结论\n"
LEGACY_ONLY = "# 会议纪要 2026-12-01 10:00\n只有磁盘文件，没有库行\n"


class _MinutesRouteCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="minutes-345-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.db = root / "meetings.db"
        init_db(self.db)
        self._prev_db = os.environ.get("MEETING_DB")
        os.environ["MEETING_DB"] = str(self.db)
        self._prev_minutes_dir = host_routes.MINUTES_DIR
        legacy = root / "legacy-minutes"
        legacy.mkdir()
        (legacy / "20261208-091100-000000.md").write_text(OLD, encoding="utf-8")
        (legacy / "legacy-only.md").write_text(LEGACY_ONLY, encoding="utf-8")
        host_routes.MINUTES_DIR = legacy
        app = web.Application()
        host_routes.setup_host_routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        host_routes.MINUTES_DIR = self._prev_minutes_dir
        if self._prev_db is None:
            os.environ.pop("MEETING_DB", None)
        else:
            os.environ["MEETING_DB"] = self._prev_db

    def seed(self, rows):
        """rows: (meeting_key, meeting_id, ended_at, md_name, markdown)。"""
        conn = connect(self.db)
        try:
            for key, meeting_id, ended, md_name, text in rows:
                conn.execute(
                    "INSERT INTO meetings (meeting_key, meeting_id, status, started_at, "
                    "ended_at, updated_at) VALUES (?,?, 'closed', NULL, ?, ?)",
                    (key, meeting_id, ended, ended),
                )
                if md_name:
                    conn.execute(
                        "INSERT INTO minutes_docs (meeting_key, md_name, markdown, "
                        "generated_at) VALUES (?,?,?,?)",
                        (key, md_name, text, ended),
                    )
        finally:
            conn.close()


class MinutesDefaultLookupTest(_MinutesRouteCase):
    async def test_no_params_and_default_return_the_real_latest(self):
        self.seed([
            ("sess-old", "default", "2026-12-08T09:11:00",
             "20261208-091100-000000.md", OLD),
            ("sess-new", "default", "2026-12-14T14:19:00",
             "20261214-141849-532723.md", NEW),
            # 库里最新一场会没有纪要，不能把旧纪要冒充成它。
            ("sess-live", "default", "2026-12-15T00:55:55", "", ""),
        ])
        for url in ("/api/host/minutes", "/api/host/minutes?meeting_id=default"):
            resp = await self.client.get(url)
            self.assertEqual(resp.status, 200)
            body = await resp.text()
            self.assertIn("2026-12-14 14:19", body)
            self.assertNotIn("2026-12-08 09:11", body)
            self.assertEqual(resp.headers.get("X-Minutes-File"),
                             "20261214-141849-532723.md")
        listing = await (await self.client.get("/api/host/minutes/list")).json()
        latest = [i for i in listing["data"]["items"] if i["latest"]]
        self.assertEqual(len(latest), 1)
        self.assertEqual(latest[0]["file"], "20261214-141849-532723.md")

    async def test_no_minutes_returns_404_without_legacy_body(self):
        self.seed([("sess-live", "default", "2026-12-15T00:55:55", "", "")])
        for url in ("/api/host/minutes", "/api/host/minutes?meeting_id=default"):
            resp = await self.client.get(url)
            self.assertEqual(resp.status, 404)
            body = await resp.text()
            self.assertIn("minutes_not_found", body)
            # 磁盘上留着 12-08 的旧 Markdown：无参请求不能拿它兜底。
            self.assertNotIn("2026-12-08 09:11", body)

    async def test_explicit_meeting_id_and_file_keep_their_meaning(self):
        self.seed([
            ("sess-old", "meet-old", "2026-12-08T09:11:00",
             "20261208-091100-000000.md", OLD),
            ("sess-new", "default", "2026-12-14T14:19:00",
             "20261214-141849-532723.md", NEW),
        ])
        resp = await self.client.get("/api/host/minutes?meeting_id=meet-old")
        self.assertEqual(resp.status, 200)
        self.assertIn("2026-12-08 09:11", await resp.text())

        resp = await self.client.get("/api/host/minutes?meeting_id=does-not-exist")
        self.assertEqual(resp.status, 404)
        self.assertIn("not_found", await resp.text())

        resp = await self.client.get("/api/host/minutes?file=20261208-091100-000000.md")
        self.assertEqual(resp.status, 200)
        self.assertIn("2026-12-08 09:11", await resp.text())

        # 显式 file 仍兼容改造前的磁盘 Markdown。
        resp = await self.client.get("/api/host/minutes?file=legacy-only.md")
        self.assertEqual(resp.status, 200)
        self.assertIn("只有磁盘文件", await resp.text())


class LatestDocSourceTest(unittest.TestCase):
    def test_latest_doc_is_the_directory_first_row(self):
        with tempfile.TemporaryDirectory(prefix="minutes-345-store-") as tmp:
            db = Path(tmp) / "meetings.db"
            init_db(db)
            conn = connect(db)
            try:
                # A 有 ended_at；B 没有 ended_at，只能靠 generated_at 排序。
                for key, ended, started, generated, md_name in (
                    ("a", "2026-12-10T10:00:00", "2026-12-10T09:00:00",
                     "2026-12-10T10:00:00", "a.md"),
                    ("b", None, "2026-12-11T09:00:00",
                     "2026-12-11T09:30:00", "b.md"),
                ):
                    conn.execute(
                        "INSERT INTO meetings (meeting_key, meeting_id, status, started_at, "
                        "ended_at, updated_at) VALUES (?, 'default', 'closed', ?, ?, ?)",
                        (key, started, ended, generated),
                    )
                    conn.execute(
                        "INSERT INTO minutes_docs (meeting_key, md_name, markdown, "
                        "generated_at) VALUES (?,?,?,?)",
                        (key, md_name, f"# {md_name}\n", generated),
                    )
            finally:
                conn.close()
            first = list_minutes_docs(1, db_path=db)[0]
            latest = latest_minutes_doc(db_path=db)
            self.assertEqual(latest["md_name"], first["md_name"])
            self.assertEqual(first["md_name"], "b.md")
            # 目录接口的 latest 标记与正文接口必须指向同一份文件。
            items = host_routes._minutes_items(list_minutes_docs(30, db_path=db))
            self.assertEqual(items[0]["file"], latest["md_name"])
            self.assertEqual([i for i in items if i["latest"]][0]["file"], latest["md_name"])


if __name__ == "__main__":
    unittest.main()
