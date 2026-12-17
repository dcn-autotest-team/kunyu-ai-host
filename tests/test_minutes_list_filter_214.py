# -*- coding: utf-8 -*-
"""#214：纪要列表的服务端 q/limit。

修前：`/api/host/minutes/list` 永远只发最近 30 条，limit/q 全被忽略，第 31 条
之后的旧纪要不可达。修后约束（本文件逐条钉住）：

- 不带 q/limit：响应与旧版逐字节一致（不能用新增字段改变现有调用）；
- q 在 SQL 侧匹配标题 / 议程标题 / 展示日期 / meeting_id；库标题为空的历史行再按
  注册表标题补查，命中可以落在 30 条之外；
- limit 默认 30、上限 500；0/负数/非数字/超上限 → 400，message 带字段名；
- 空 q（含全空白）等价无参；q 是字面值，注入形状与 %/_ 都不当通配符。
"""
import json
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.minutes.store import connect, init_db
from server import host_routes
from server.meeting_registry import MeetingRegistry

CST = timezone(timedelta(hours=8))
BASE = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
DOCS = 45
DB_TITLE_EDGE = 10          # 最新 10 条 title 落库；更早的历史行 title 只在注册表
DB_TITLE_OLD = 42           # 第 30 条之外、但 title 落在库里的一行
ALPHA_OLD = 40              # 第 30 条之外、标题只在注册表的一行
AGENDA_ONLY = 35            # 只有议程含关键词、标题不含的一行


def _meeting_key(when_cst, index):
    return when_cst.strftime("%Y%m%d-%H%M%S") + f"-{index:06d}-structured"


def _seed(root):
    db = root / "meetings.db"
    registry = root / "registry"
    registry.mkdir()
    init_db(db)
    conn = connect(db)
    try:
        conn.execute("BEGIN")
        for i in range(DOCS):
            ended = BASE - timedelta(days=i)
            cst = ended.astimezone(CST)
            key = _meeting_key(cst, i)
            meeting_id = "default" if i % 7 == 0 else f"mid{i:04d}-a1b2c3d4e5f6"
            title = f"Roadmap Review {i}" if i < DB_TITLE_EDGE or i == DB_TITLE_OLD else ""
            agenda = json.dumps([{"title": f"议题 {i}"}], ensure_ascii=False)
            if i == AGENDA_ONLY:
                meeting_id = ""
                agenda = json.dumps([
                    {"title": ""}, "同步测试",
                    {"title": "机密议程 复核", "speaker": "私有嘉宾", "note": "安全私注"},
                ])
            body = f"# 会议纪要 {cst:%Y-%m-%d}\n\n- 场次 {i}\n" + "正文 " * 30
            conn.execute(
                "INSERT INTO meetings (meeting_key, meeting_id, title, status, started_at,"
                " ended_at, agenda_json, meta_json, session_dir, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (key, meeting_id, title, "closed",
                 (ended - timedelta(minutes=30)).isoformat(timespec="seconds"),
                 ended.isoformat(timespec="seconds"), agenda, "{}", key,
                 (ended - timedelta(minutes=30)).isoformat(timespec="seconds"),
                 ended.isoformat(timespec="seconds")),
            )
            conn.execute(
                "INSERT INTO minutes_docs (meeting_key, doc_json, markdown, md_name, generated_at)"
                " VALUES (?,?,?,?,?)",
                (key, "{}", body, key.replace("-structured", ".md"),
                 (ended + timedelta(seconds=30)).isoformat(timespec="seconds")),
            )
            if i >= DB_TITLE_EDGE and meeting_id and meeting_id != "default":
                reg_title = "旧会议 Alpha 预算复盘" if i == ALPHA_OLD else f"历史会议 {i}"
                (registry / f"{meeting_id}.json").write_text(
                    json.dumps({"instance_id": meeting_id, "title": reg_title},
                               ensure_ascii=False), encoding="utf-8")
        # 关会但没有纪要的新行：不得把真纪要挤出目录窗口。
        for j in range(3):
            stamp = (BASE + timedelta(minutes=30 + j)).isoformat(timespec="seconds")
            key = f"20261215-20{30 + j}-000000-{800 + j:06d}-structured"
            conn.execute(
                "INSERT INTO meetings (meeting_key, meeting_id, title, status, started_at,"
                " ended_at, agenda_json, meta_json, session_dir, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (key, "default", f"空场次 {j}", "closed", stamp, stamp, "[]", "{}",
                 key, stamp, stamp),
            )
        conn.execute("COMMIT")
    finally:
        conn.close()
    return db, registry


class MinutesListFilterTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="t214-")
        cls.root = Path(cls._tmp.name)
        cls.db, cls.registry = _seed(cls.root)
        cls.files = {}      # 序号 → 纪要文件名
        conn = connect(cls.db)
        try:
            rows = conn.execute(
                "SELECT m.meeting_key, d.md_name FROM meetings m JOIN minutes_docs d"
                " ON d.meeting_key=m.meeting_key ORDER BY m.meeting_key").fetchall()
            for row in rows:
                match = re.search(r"-(\d{6})-structured", row["meeting_key"])
                if match:
                    cls.files[int(match.group(1))] = row["md_name"]
        finally:
            conn.close()

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    async def asyncSetUp(self):
        self._prev_db = os.environ.get("MEETING_DB")
        os.environ["MEETING_DB"] = str(self.db)
        self.app = web.Application()
        host_routes.setup_host_routes(self.app)
        self.app["meeting_registry"] = MeetingRegistry(root=self.registry)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        if self._prev_db is None:
            os.environ.pop("MEETING_DB", None)
        else:
            os.environ["MEETING_DB"] = self._prev_db
        await self.client.close()

    async def _get(self, query=""):
        return await self.client.get("/api/host/minutes/list" + query)

    async def test_bare_response_keeps_old_shape_and_30_items(self):
        resp = await self._get()
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertEqual(list(data), ["dir", "items"])     # 不新增 total
        self.assertEqual(len(data["items"]), 30)
        self.assertEqual(data["items"][0]["file"], self.files[0])
        self.assertEqual(data["items"][29]["file"], self.files[29])
        self.assertTrue(data["items"][0]["latest"])

    async def test_empty_q_and_blank_q_are_byte_identical_to_bare(self):
        bare = await (await self._get()).read()
        for query in ("?q=", "?q=%20%20%20", "?q=%09"):
            body = await (await self._get(query)).read()
            self.assertEqual(body, bare, query)

    async def test_empty_limit_is_default_and_byte_identical_to_bare(self):
        bare = await (await self._get()).read()
        body = await (await self._get("?limit=")).read()
        self.assertEqual(body, bare)

    async def test_q_hits_old_registry_title_beyond_30(self):
        resp = await self._get("?q=Alpha")
        payload = (await resp.json())["data"]
        self.assertEqual(payload["total"], 1)
        self.assertEqual(len(payload["items"]), 1)
        item = payload["items"][0]
        self.assertEqual(item["file"], self.files[ALPHA_OLD])
        self.assertEqual(item["title"], "旧会议 Alpha 预算复盘")
        self.assertEqual(item["meeting_id"], "mid0040-a1b2c3d4e5f6")
        self.assertEqual(item["date"], "2026-11-05")

    async def test_q_hits_old_db_title_beyond_30_case_insensitive(self):
        resp = await self._get("?q=roadMAP")
        payload = (await resp.json())["data"]
        # 最新 10 条 + 第 42 条（30 条之外）都有库标题。
        self.assertEqual(payload["total"], DB_TITLE_EDGE + 1)
        files = [item["file"] for item in payload["items"]]
        self.assertIn(self.files[DB_TITLE_OLD], files)
        self.assertNotIn(self.files[11], files)

    async def test_q_matches_date_and_meeting_id(self):
        by_date = (await (await self._get("?q=2026-11-20")).json())["data"]
        self.assertEqual([item["file"] for item in by_date["items"]],
                         [self.files[25]])
        self.assertEqual(by_date["items"][0]["date"], "2026-11-20")
        by_id = (await (await self._get(
            "?q=mid0040-a1b2c3d4e5f6")).json())["data"]
        self.assertEqual([item["file"] for item in by_id["items"]],
                         [self.files[ALPHA_OLD]])

    async def test_whitespace_around_q_is_ignored(self):
        plain = await (await self._get("?q=Alpha")).read()
        padded = await (await self._get("?q=%20Alpha%20%20")).read()
        self.assertEqual(padded, plain)

    async def test_limit_500_boundary_and_bound_errors(self):
        resp = await self._get("?limit=500")
        payload = (await resp.json())["data"]
        self.assertEqual(resp.status, 200)
        self.assertEqual(payload["total"], DOCS)
        self.assertEqual(len(payload["items"]), DOCS)
        for bad in ("501", "5000", "0", "-1", "abc", "1.5", "1e2"):
            resp = await self._get("?limit=" + bad)
            self.assertEqual(resp.status, 400, bad)
            message = (await resp.json())["message"]
            self.assertIn("limit", message)
            self.assertIn("1", message)
            self.assertIn("500", message)

    async def test_q_with_limit_caps_and_keeps_newest_first(self):
        resp = await self._get("?q=历史会议&limit=5")
        payload = (await resp.json())["data"]
        expected_all = [
            i for i in range(DB_TITLE_EDGE, DOCS)
            if i != ALPHA_OLD and i % 7 != 0      # Alpha 与 default 行不匹配“历史会议”
        ]
        self.assertEqual(payload["total"], len(expected_all))
        self.assertEqual(len(payload["items"]), 5)
        self.assertEqual([item["file"] for item in payload["items"]],
                         [self.files[i] for i in expected_all[:5]])
        dates = [item["date"] for item in payload["items"]]
        self.assertEqual(dates, sorted(dates, reverse=True))

    async def test_injection_shape_and_wildcards_are_literals(self):
        for query in ("?q=%27%20OR%201%3D1--", "?q=%25", "?q=_"):
            resp = await self._get(query)
            self.assertEqual(resp.status, 200, query)
            payload = (await resp.json())["data"]
            self.assertEqual(payload["total"], 0, query)
            self.assertEqual(payload["items"], [], query)

    async def test_old_agenda_without_id_is_reachable_and_uses_history_title(self):
        for q in ("同步测试", "机密议程"):
            payload = (await (await self._get("?q=" + q)).json())["data"]
            self.assertEqual(payload["total"], 1)
            item, = payload["items"]
            self.assertEqual(item["file"], self.files[AGENDA_ONLY])
            self.assertEqual(item["meeting_id"], "")
            self.assertEqual(item["title"], "同步测试")
            self.assertEqual(item["agenda"], ["同步测试", "机密议程 复核"])

    async def test_date_spellings_and_partial_date_keep_the_same_old_doc(self):
        for q in ("20261110", "2026-11-10", "2026/11/10", "11-10"):
            payload = (await (await self._get("?q=" + q)).json())["data"]
            self.assertEqual(payload["total"], 1, q)
            self.assertEqual(payload["items"][0]["file"], self.files[AGENDA_ONLY], q)

    async def test_agenda_matches_keep_explicit_and_registry_titles_and_limit(self):
        hits = (await (await self._get("?q=议题&limit=2")).json())["data"]
        self.assertEqual(hits["total"], DOCS - 1)
        self.assertEqual([i["title"] for i in hits["items"]],
                         ["Roadmap Review 0", "Roadmap Review 1"])
        result = (await (await self._get("?q=议题%2040")).json())["data"]
        self.assertEqual(result["items"][0]["title"], "旧会议 Alpha 预算复盘")

    async def test_q_excludes_clock_body_non_title_fields_and_missing_registry(self):
        for query in ("?q=私有嘉宾", "?q=安全私注", "?q=18%3A00", "?q=正文", "?q=none"):
            payload = (await (await self._get(query)).json())["data"]
            self.assertEqual(payload["total"], 0, query)

    async def test_total_only_when_a_parameter_is_given(self):
        bare = (await (await self._get()).json())["data"]
        self.assertNotIn("total", bare)
        limited = (await (await self._get("?limit=5")).json())["data"]
        self.assertEqual(limited["total"], DOCS)
        self.assertEqual(len(limited["items"]), 5)


if __name__ == "__main__":
    unittest.main()
