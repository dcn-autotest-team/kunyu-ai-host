"""会议历史 API：``/api/history/meetings`` 与 ``/api/history/meetings/<id>``。

全部用临时 SQLite（``host.minutes.store`` 的 ``db_path`` 参数）+ aiohttp
TestServer，不连 8010/生产库、不起 Playwright。
"""
import csv
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.minutes.store import close_meeting, connect, init_db, touch_meeting
from server.history_routes import setup_history_routes
from server.meeting_registry import MeetingRegistry

K1 = "20261209-090000-111111-structured"
K2 = "20261210-140000-222222-structured"
K3 = "20261211-100000-333333-structured"
K4 = "20261211-120000-444444-structured"

# meeting_id：服务端权威 instance_id（uuid4 hex 口径），与 meeting_key（运行目录）不同。
M1 = "5f6a7b8c9d0e4f1a2b3c4d5e6f708192"
M2 = "6a7b8c9d0e1f4a2b3c4d5e6f70819203"
M3 = "7b8c9d0e1f2a4b3c4d5e6f7081920304"
M4 = "8c9d0e1f2a3b4c5d6e7f809192030405"

MD1 = "# 产品评审会 2026-12-09 09:00\n## 结论与待办\n- 通过 Q1 目标｜负责人：张三\n"
MD2 = "# 客户沟通会 2026-12-10 14:00\n## 结论\n- 下周回访｜负责人：李四\n"
MD4 = "# 其它会议 2026-12-11 12:00\n## 结论\n- 这是另一场会议的纪要\n"


class HistoryRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._dedupe_env = os.environ.pop("KUNYU_HISTORY_DEDUPE", None)
        self.addCleanup(self._restore_dedupe_env)
        self.db = Path(self._tmp.name) / "meetings.db"
        self.app = web.Application()
        setup_history_routes(self.app, db_path=str(self.db))
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def _restore_dedupe_env(self):
        if self._dedupe_env is not None:
            os.environ["KUNYU_HISTORY_DEDUPE"] = self._dedupe_env

    # ── 造数 ───────────────────────────────────────────────
    def seed_meeting(self, key, *, meeting_id="", title="", agenda_title="", started="",
                     ended="", markdown="", md_name=""):
        touch_meeting(key, meeting_id, [{"title": agenda_title}] if agenda_title else [],
                      "live", started or None, str(self.db), f"/tmp/{key}")
        close_meeting(key, ended or None, title=title or None, db_path=str(self.db))
        if markdown:
            conn = connect(self.db)
            try:
                conn.execute(
                    "INSERT INTO minutes_docs (meeting_key, markdown, md_name) VALUES (?,?,?) "
                    "ON CONFLICT(meeting_key) DO UPDATE SET "
                    "markdown=excluded.markdown, md_name=excluded.md_name",
                    (key, markdown, md_name or (key + ".md")),
                )
            finally:
                conn.close()


    def seed_raw(self, key, meeting_id, *, title="", started=None, ended=None,
                 status="closed", agenda="[]", session_dir="",
                 stamp="2026-12-13T00:00:00"):
        """直接插库：``ended_at`` 留空（未结束）或时长不受 close 默认值影响。"""
        init_db(self.db)
        conn = connect(self.db)
        try:
            conn.execute(
                "INSERT INTO meetings (meeting_key, meeting_id, title, status,"
                " started_at, ended_at, agenda_json, session_dir, created_at,"
                " updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (key, meeting_id, title, status, started, ended, agenda,
                 session_dir, stamp, stamp),
            )
        finally:
            conn.close()
    def seed_three(self):
        self.seed_meeting(K1, meeting_id=M1, title="产品评审会", started="2026-12-09T09:00:00",
                          ended="2026-12-09T10:30:00", markdown=MD1)
        self.seed_meeting(K2, meeting_id=M2, title="", agenda_title="客户沟通会",
                          started="2026-12-10T14:00:00", ended="2026-12-10T15:00:00",
                          markdown=MD2)
        self.seed_meeting(K3, meeting_id=M3, title="复盘会", started="2026-12-11T10:00:00",
                          ended="2026-12-11T10:20:00")

    def seed_dup_pair(self, meeting_id, keep_key, fold_key, *, started,
                      keep_title="", fold_title="", keep_markdown="",
                      fold_markdown="", micro_fold=False):
        """同一 meeting_id、同一开始秒的历史双行。

        写入端 #527 已按 (meeting_id, started_at 秒) 幂等，正常 touch_meeting
        造不出这种行；这里直接插库复现历史存量形状（#408 第二批待迁移）。
        """
        init_db(self.db)
        fold_started = started + ".980000" if micro_fold else started
        stamp = "2026-12-13T00:00:00"
        conn = connect(self.db)
        try:
            for key, title, start_text in ((keep_key, keep_title, started),
                                           (fold_key, fold_title, fold_started)):
                conn.execute(
                    "INSERT INTO meetings (meeting_key, meeting_id, title, status,"
                    " started_at, ended_at, agenda_json, session_dir, created_at,"
                    " updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (key, meeting_id, title, "closed", start_text,
                     "2026-12-12T10:30:00", "[]", "", stamp, stamp))
            for key, markdown in ((keep_key, keep_markdown),
                                  (fold_key, fold_markdown)):
                if markdown:
                    conn.execute(
                        "INSERT INTO minutes_docs (meeting_key, markdown, md_name)"
                        " VALUES (?,?,?)", (key, markdown, key + ".md"))
        finally:
            conn.close()

    def sql(self, statement, params=()):
        conn = connect(self.db)
        try:
            conn.execute(statement, params)
        finally:
            conn.close()

    async def get_json(self, path):
        response = await self.client.get(path)
        return response, await response.json()

    async def use_registry(self):
        registry = MeetingRegistry(root=Path(self._tmp.name) / "registry-meetings")
        app = web.Application()
        app["meeting_registry"] = registry       # 必须在 start_server 之前注入
        setup_history_routes(app, db_path=str(self.db))
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        self.client = client
        return registry

    # ── 1. 空库 ────────────────────────────────────────────
    async def test_empty_database_returns_empty_list(self):
        response, body = await self.get_json("/api/history/meetings")
        self.assertEqual(response.status, 200)
        self.assertEqual(body["meetings"], [])
        self.assertEqual(body["total"], 0)
        self.assertEqual(body["limit"], 50)
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")

    # ── 2. 列表字段 / 排序 / has_minutes ────────────────────
    async def test_list_fields_sorted_and_has_minutes(self):
        self.seed_three()
        response, body = await self.get_json("/api/history/meetings")
        self.assertEqual(response.status, 200)
        self.assertEqual(body["total"], 3)
        self.assertEqual(len(body["meetings"]), 3)
        # started_at 倒序：12-11 > 12-10 > 12-09；instance_id 取 meeting_id
        self.assertEqual([m["instance_id"] for m in body["meetings"]], [M3, M2, M1])
        self.assertEqual([m["meeting_key"] for m in body["meetings"]], [K3, K2, K1])
        k1, k2, k3 = body["meetings"][2], body["meetings"][1], body["meetings"][0]
        self.assertEqual(k1["title"], "产品评审会")
        self.assertEqual(k1["state"], "closed")
        self.assertEqual(k1["duration_seconds"], 5400)
        self.assertTrue(k1["has_minutes"])
        self.assertEqual(k1["minutes_ref"], K1 + ".md")
        # 标题为空时用首个议程标题（不是另造标题）
        self.assertEqual(k2["title"], "客户沟通会")
        self.assertTrue(k2["has_minutes"])
        self.assertEqual(k3["has_minutes"], False)
        self.assertIsNone(k3["minutes_ref"])
        self.assertEqual(k3["duration_seconds"], 1200)
        # 主持人字段当前无写入来源 → null（页面隐藏筛选，CSV 标“未记录”）
        for meeting in body["meetings"]:
            self.assertIsNone(meeting["host"])
        # 不泄露 session 目录 / 路径
        payload = json.dumps(body, ensure_ascii=False)
        self.assertNotIn("session_dir", payload)
        self.assertNotIn("/root", payload)
        self.assertNotIn("meeting_host", payload)
        self.assertNotIn("/tmp", payload)

    # ── 3. 分页与上限截断 ──────────────────────────────────
    async def test_pagination_and_limit_cap(self):
        self.seed_three()
        _, page1 = await self.get_json("/api/history/meetings?limit=2&offset=0")
        _, page2 = await self.get_json("/api/history/meetings?limit=2&offset=2")
        self.assertEqual([m["instance_id"] for m in page1["meetings"]], [M3, M2])
        self.assertEqual([m["instance_id"] for m in page2["meetings"]], [M1])
        self.assertEqual(page2["total"], 3)
        _, beyond = await self.get_json("/api/history/meetings?offset=99")
        self.assertEqual(beyond["meetings"], [])
        self.assertEqual(beyond["total"], 3)

        # 上限 200：造 1205 条（直接批量插入，不走 touch/close）
        init_db(self.db)
        conn = connect(self.db)
        try:
            conn.execute("BEGIN")
            conn.executemany(
                "INSERT OR REPLACE INTO meetings (meeting_key, meeting_id, title, status,"
                " started_at, agenda_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                [(f"bulk-{i:04d}-structured", f"bulk-{i:04d}", "", "closed",
                  f"2026-01-01T00:{i % 60:02d}:00", "[]", "2026-01-01T00:00:00",
                  "2026-01-01T00:00:00") for i in range(1205)],
            )
            conn.execute("COMMIT")
        finally:
            conn.close()
        response, capped = await self.get_json("/api/history/meetings?limit=9999")
        self.assertEqual(response.status, 200)
        self.assertEqual(len(capped["meetings"]), 200)
        self.assertEqual(capped["total"], 1208)
        self.assertEqual(capped["limit"], 200)
        # limit=0 = 取上限（不是空列表）；total 仍准确
        response, zero = await self.get_json("/api/history/meetings?limit=0")
        self.assertEqual(response.status, 200)
        self.assertEqual(len(zero["meetings"]), 200)
        self.assertEqual(zero["total"], 1208)
        # offset 翻页可以走完全部 1208 条（页面“加载更多”用同一语义）
        seen = []
        for offset in range(0, 1208, 200):
            _, page = await self.get_json(
                f"/api/history/meetings?limit=200&offset={offset}")
            seen.extend(m["meeting_key"] for m in page["meetings"])
        self.assertEqual(len(seen), 1208)
        self.assertEqual(len(set(seen)), 1208)
        response, bad = await self.get_json("/api/history/meetings?limit=abc")
        self.assertEqual(response.status, 400)
        self.assertIn("整数", bad["message"])

    # ── 3b. 读侧去重（#408，只读折叠） ──────────────────────
    async def test_duplicate_run_rows_fold_by_default(self):
        self.seed_meeting(K1, meeting_id=M1, title="产品评审会",
                          started="2026-12-09T09:00:00",
                          ended="2026-12-09T10:30:00", markdown=MD1)
        self.seed_dup_pair(M2, K2, "20261210-140000-999999-structured",
                           started="2026-12-10T14:00:00", keep_title="正式议程",
                           fold_title="测试议程", keep_markdown=MD2,
                           micro_fold=True)
        _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["total"], 2)
        self.assertEqual([m["meeting_key"] for m in body["meetings"]], [K2, K1])
        folded = body["meetings"][0]
        self.assertEqual(folded["instance_id"], M2)
        self.assertEqual(folded["duplicate_rows"], 2)
        self.assertEqual(folded["alternate_title"], ["测试议程"])
        # 被折叠行的 meeting_key/内部差异不出现在响应里
        self.assertNotIn("20261210-140000-999999-structured",
                         json.dumps(body, ensure_ascii=False))

    async def test_dedupe_switch_off_restores_legacy_rows(self):
        self.seed_dup_pair(M2, K2, "20261210-140000-999999-structured",
                           started="2026-12-10T14:00:00", keep_title="正式议程",
                           fold_title="测试议程", keep_markdown=MD2)
        with patch.dict(os.environ, {"KUNYU_HISTORY_DEDUPE": "0"}):
            _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["total"], 2)
        self.assertEqual([m["meeting_key"] for m in body["meetings"]],
                         ["20261210-140000-999999-structured", K2])
        for item in body["meetings"]:
            self.assertNotIn("duplicate_rows", item)
            self.assertNotIn("alternate_title", item)

    async def test_keeper_priorities_beyond_minutes(self):
        newer = "2027-01-01T00:00:00+00:00"
        older = "2026-01-01T00:00:00+00:00"

        def pair(idx, meeting_id):
            first = f"20261213-0900{idx}-111111-structured"
            second = f"20261213-0900{idx}-999999-structured"
            started = f"2026-12-13T09:00:0{idx}"
            self.seed_dup_pair(meeting_id, first, second, started=started)
            return first, second

        expected = {}
        # 每一档用独立 meeting_id，一次性断言代表行
        first, second = pair(1, "tier-turns")
        self.sql("INSERT INTO minutes_turns (meeting_key, seq, turn_id, text)"
                 " VALUES (?,?,?,?)", (second, 1, "t1", "x"))
        self.sql("UPDATE meetings SET updated_at=? WHERE meeting_key=?",
                 (newer, first))
        expected["tier-turns"] = second

        first, second = pair(2, "tier-items")
        self.sql("INSERT INTO minutes_items (meeting_key, item_id, type, text)"
                 " VALUES (?,?,?,?)", (second, "i1", "todo", "x"))
        self.sql("UPDATE meetings SET updated_at=? WHERE meeting_key=?",
                 (newer, first))
        expected["tier-items"] = second

        first, second = pair(3, "tier-sums")
        self.sql("INSERT INTO minutes_summaries (meeting_key, agenda_index, title,"
                 " summary) VALUES (?,?,?,?)", (second, 0, "t", "s"))
        self.sql("UPDATE meetings SET updated_at=? WHERE meeting_key=?",
                 (newer, first))
        expected["tier-sums"] = second

        first, second = pair(4, "tier-director")
        self.sql("INSERT INTO meeting_director (meeting_key) VALUES (?)", (second,))
        self.sql("UPDATE meetings SET updated_at=? WHERE meeting_key=?",
                 (newer, first))
        expected["tier-director"] = second

        first, second = pair(5, "tier-dir")
        self.sql("UPDATE meetings SET session_dir=? WHERE meeting_key=?",
                 ("/tmp/run", first))
        self.sql("UPDATE meetings SET updated_at=? WHERE meeting_key=?",
                 (newer, second))
        self.sql("UPDATE meetings SET updated_at=? WHERE meeting_key=?",
                 (older, first))
        expected["tier-dir"] = first

        first, second = pair(6, "tier-updated")
        self.sql("UPDATE meetings SET updated_at=? WHERE meeting_key=?",
                 (newer, first))
        expected["tier-updated"] = first

        first, second = pair(7, "tier-rowid")
        self.sql("UPDATE meetings SET updated_at=? WHERE meeting_key=?",
                 (older, second))
        self.sql("UPDATE meetings SET updated_at=? WHERE meeting_key=?",
                 (older, first))
        expected["tier-rowid"] = first

        _, body = await self.get_json("/api/history/meetings?limit=200")
        by_id = {m["instance_id"]: m for m in body["meetings"]}
        for meeting_id, keeper in expected.items():
            item = by_id[meeting_id]
            self.assertEqual(item["meeting_key"], keeper, meeting_id)
            self.assertEqual(item["duplicate_rows"], 2, meeting_id)

    async def test_alternate_title_omitted_when_display_titles_match(self):
        self.seed_dup_pair(M3, "20261214-090000-111111-structured",
                           "20261214-090000-999999-structured",
                           started="2026-12-14T09:00:00",
                           keep_title="产品评审会", fold_title="产品评审会")
        _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["total"], 1)
        item = body["meetings"][0]
        self.assertEqual(item["duplicate_rows"], 2)
        self.assertNotIn("alternate_title", item)

    async def test_folded_away_row_still_reachable_by_meeting_key(self):
        fold_key = "20261214-100000-999999-structured"
        self.seed_dup_pair(M4, K1, fold_key,
                           started="2026-12-14T10:00:00", keep_title="甲",
                           fold_title="乙", keep_markdown=MD1,
                           fold_markdown=MD4)
        self.sql("INSERT INTO minutes_turns (meeting_key, seq, turn_id, text)"
                 " VALUES (?,?,?,?)", (K1, 1, "t1", "x"))
        _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["meetings"][0]["meeting_key"], K1)
        for key, markdown in ((K1, MD1), (fold_key, MD4)):
            response, detail = await self.get_json(
                f"/api/history/meetings/{key}")
            self.assertEqual(response.status, 200)
            self.assertEqual(detail["meeting"]["meeting_key"], key)
            self.assertEqual(detail["minutes"]["markdown"], markdown)
            self.assertNotIn("duplicate_rows", detail["meeting"])
            self.assertNotIn("alternate_title", detail["meeting"])

    async def test_dedupe_pagination_and_filters_use_folded_totals(self):
        self.seed_dup_pair(M2, K2, "20261215-100000-999999-structured",
                           started="2026-12-15T10:00:00", keep_title="测试甲",
                           fold_title="测试乙", keep_markdown=MD2)
        self.seed_dup_pair(M3, K3, "20261215-110000-999999-structured",
                           started="2026-12-15T11:00:00",
                           keep_title="产品评审会", fold_title="产品评审会")
        self.seed_meeting(K4, meeting_id=M4, title="客户沟通会",
                          started="2026-12-15T12:00:00",
                          ended="2026-12-15T12:30:00")
        _, page = await self.get_json(
            "/api/history/meetings?limit=1&offset=1")
        self.assertEqual(page["total"], 3)
        self.assertEqual(len(page["meetings"]), 1)
        _, test_body = await self.get_json("/api/history/meetings?kind=test")
        self.assertEqual(test_body["total"], 1)
        self.assertEqual(test_body["meetings"][0]["instance_id"], M2)
        self.assertEqual(test_body["meetings"][0]["duplicate_rows"], 2)
        self.assertEqual(test_body["meetings"][0]["alternate_title"],
                         ["测试乙"])
        _, official = await self.get_json(
            "/api/history/meetings?kind=official")
        self.assertEqual(official["total"], 2)
        self.assertEqual({m["instance_id"] for m in official["meetings"]},
                         {M3, M4})
        _, q_body = await self.get_json(
            "/api/history/meetings?q=%E6%B5%8B%E8%AF%95")
        self.assertEqual(q_body["total"], 1)
        self.assertEqual(q_body["meetings"][0]["duplicate_rows"], 2)

    async def test_csv_export_folds_duplicate_rows(self):
        self.seed_dup_pair(M2, K2, "20261216-090000-999999-structured",
                           started="2026-12-16T09:00:00", keep_title="甲",
                           fold_title="乙", keep_markdown=MD2)
        response = await self.client.get("/api/history/meetings?format=csv")
        self.assertEqual(response.headers.get("X-Kunyu-Export-Rows"), "1")
        text = await response.text()
        rows = [line for line in text.splitlines() if line.strip()]
        self.assertEqual(len(rows), 2)

    async def test_empty_meeting_id_rows_are_not_folded(self):
        self.seed_meeting(K1, started="2026-12-17T09:00:00",
                          ended="2026-12-17T09:10:00")
        self.seed_meeting(K2, started="2026-12-17T09:00:00",
                          ended="2026-12-17T09:10:01")
        _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["total"], 2)
        for item in body["meetings"]:
            self.assertNotIn("duplicate_rows", item)

    # ── 3c. 二修（2026-12-17）：±30s 聚类 + 保护 + 标题兜底 ──────
    async def test_seconds_drift_rows_cluster_with_visible_merged_info(self):
        self.seed_meeting(K1, meeting_id=M1, started="2026-12-15T10:00:00",
                          ended="2026-12-15T10:01:00", markdown=MD1)
        self.seed_meeting(K2, meeting_id=M1, started="2026-12-15T10:00:20",
                          ended="2026-12-15T10:01:22")
        _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["total"], 1)
        item = body["meetings"][0]
        self.assertEqual(item["meeting_key"], K1)       # 有纪要者仍是代表行
        self.assertEqual(item["duplicate_rows"], 2)
        self.assertEqual(len(item["merged_into"]), 1)
        merged = item["merged_into"][0]
        self.assertEqual(set(merged), {"title", "started_at", "ended_at",
                                       "duration_seconds", "state"})
        self.assertEqual(merged["started_at"], "2026-12-15T10:00:20")
        self.assertEqual(merged["duration_seconds"], 62)
        self.assertNotIn(K2, json.dumps(body, ensure_ascii=False))

    async def test_consecutive_runs_with_same_id_are_kept_apart(self):
        """两条都有非零时长且相差 >5s：先后两场，不合并。"""
        self.seed_meeting(K1, meeting_id=M1, started="2026-12-15T10:00:00",
                          ended="2026-12-15T10:01:00")
        self.seed_meeting(K2, meeting_id=M1, started="2026-12-15T10:00:20",
                          ended="2026-12-15T10:02:20")
        _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["total"], 2)
        for item in body["meetings"]:
            self.assertNotIn("duplicate_rows", item)
            self.assertNotIn("merged_into", item)

    async def test_duration_within_five_seconds_clusters(self):
        self.seed_meeting(K1, meeting_id=M1, started="2026-12-15T10:00:00",
                          ended="2026-12-15T10:01:00")
        self.seed_meeting(K2, meeting_id=M1, started="2026-12-15T10:00:10",
                          ended="2026-12-15T10:01:12")
        _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["meetings"][0]["duplicate_rows"], 2)

    async def test_zero_duration_row_clusters_with_long_run(self):
        self.seed_meeting(K1, meeting_id=M1, started="2026-12-15T10:00:00",
                          ended="2026-12-15T10:00:00")
        self.seed_meeting(K2, meeting_id=M1, started="2026-12-15T10:00:20",
                          ended="2026-12-15T10:02:20")
        _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["meetings"][0]["duplicate_rows"], 2)

    async def test_open_rows_with_same_id_cluster(self):
        """两条 ended_at 都空：即便时长未知也算同一场。"""
        self.seed_raw(K1, M1, started="2026-12-15T10:00:00")
        self.seed_raw(K2, M1, started="2026-12-15T10:00:29")
        _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["meetings"][0]["duplicate_rows"], 2)
        self.assertIsNone(body["meetings"][0]["merged_into"][0]["duration_seconds"])

    async def test_unrecognizable_titles_get_list_fallback_only(self):
        uuid_title = "51606abe-8c14-41d9-9758-5b48e8a59c19"
        self.seed_meeting(K1, meeting_id=M1, started="2026-12-15T10:03:00",
                          ended="2026-12-15T10:03:30")
        self.seed_meeting(K2, meeting_id=M2, title=uuid_title,
                          started="2026-12-15T10:04:00",
                          ended="2026-12-15T10:04:30")
        self.seed_meeting(K3, meeting_id=M3, title="QA",
                          started="2026-12-15T10:05:00",
                          ended="2026-12-15T10:05:30")
        self.seed_meeting(K4, meeting_id=M4, title="复盘",
                          started="2026-12-15T10:06:00",
                          ended="2026-12-15T10:06:30")
        _, body = await self.get_json("/api/history/meetings")
        titles = {item["instance_id"]: item["title"] for item in body["meetings"]}
        self.assertEqual(titles[M1], "未命名测试会议 · 12-15 10:03（1 行）")
        self.assertEqual(titles[M2], "未命名测试会议 · 12-15 10:04（1 行）")
        self.assertEqual(titles[M3], "未命名测试会议 · 12-15 10:05（1 行）")
        self.assertEqual(titles[M4], "复盘")            # 2 字中文不兜底
        _, detail = await self.get_json(f"/api/history/meetings/{K1}")
        self.assertEqual(detail["meeting"]["title"], "")   # 深链读库里原值
        conn = connect(self.db)
        try:
            row = conn.execute("SELECT title FROM meetings WHERE meeting_key=?",
                               (K1,)).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["title"], "")                 # 不写回库

    async def test_pure_a_title_gets_fallback(self):
        self.seed_meeting(K1, meeting_id=M1, title="aaa",
                          started="2026-12-15T10:07:00",
                          ended="2026-12-15T10:07:30")
        _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["meetings"][0]["title"],
                         "未命名测试会议 · 12-15 10:07（1 行）")

    async def test_fallback_title_counts_folded_rows(self):
        self.seed_raw(K1, M1, started="2026-12-15T10:03:05")
        self.seed_raw(K2, M1, started="2026-12-15T10:03:25")
        _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["meetings"][0]["title"],
                         "未命名测试会议 · 12-15 10:03（2 行）")

    async def test_dedupe_switch_off_keeps_raw_titles_and_no_fold_fields(self):
        self.seed_raw(K1, M1, started="2026-12-15T10:03:05")
        self.seed_raw(K2, M1, started="2026-12-15T10:03:25")
        with patch.dict(os.environ, {"KUNYU_HISTORY_DEDUPE": "0"}):
            _, body = await self.get_json("/api/history/meetings")
        self.assertEqual(body["total"], 2)
        for item in body["meetings"]:
            self.assertEqual(item["title"], "")
            for field in ("duplicate_rows", "alternate_title", "merged_into"):
                self.assertNotIn(field, item)

    async def test_limit_500_total_matches_csv_rows(self):
        self.seed_dup_pair(M2, K2, "20261216-090000-999999-structured",
                           started="2026-12-16T09:00:00", keep_title="甲",
                           fold_title="乙", keep_markdown=MD2)
        self.seed_meeting(K4, meeting_id=M4, title="客户沟通会",
                          started="2026-12-15T12:00:00",
                          ended="2026-12-15T12:30:00")
        _, body = await self.get_json("/api/history/meetings?limit=500")
        self.assertEqual(len(body["meetings"]), body["total"])   # 上限 200，本库更小
        response = await self.client.get("/api/history/meetings?format=csv")
        text = await response.text()
        data_rows = len([line for line in text.splitlines() if line.strip()]) - 1
        self.assertEqual(data_rows, body["total"])

    # ── 4. q / date 过滤 ───────────────────────────────────
    async def test_query_and_date_filters(self):
        self.seed_three()
        self.seed_meeting("20261211-130000-555555-structured", title="增长 50% 复盘",
                          started="2026-12-11T13:00:00", ended="2026-12-11T13:30:00")
        _, by_title = await self.get_json("/api/history/meetings?q=%E4%BA%A7%E5%93%81")
        self.assertEqual([m["meeting_key"] for m in by_title["meetings"]], [K1])
        # 标题为空、只有议程标题的会议也能搜到
        _, by_agenda = await self.get_json(
            "/api/history/meetings?q=%E5%AE%A2%E6%88%B7%E6%B2%9F%E9%80%9A")
        self.assertEqual([m["meeting_key"] for m in by_agenda["meetings"]], [K2])
        # 字面 % 必须被转义（不能当通配符）
        _, literal_pct = await self.get_json("/api/history/meetings?q=50%25")
        self.assertEqual([m["meeting_key"] for m in literal_pct["meetings"]],
                         ["20261211-130000-555555-structured"])
        _, only_pct = await self.get_json("/api/history/meetings?q=%25")
        self.assertEqual(len(only_pct["meetings"]), 1)
        _, underscore = await self.get_json("/api/history/meetings?q=_")
        self.assertEqual(underscore["meetings"], [])
        # 注入式字符串不炸、不放大结果
        _, injected = await self.get_json(
            "/api/history/meetings?q=%27%29%20OR%201%3D1--")
        self.assertEqual(injected["meetings"], [])
        self.assertEqual(injected["total"], 0)
        # 日期前缀
        _, by_date = await self.get_json("/api/history/meetings?date=2026-12-10")
        self.assertEqual([m["meeting_key"] for m in by_date["meetings"]], [K2])
        _, no_date = await self.get_json("/api/history/meetings?date=2020-01-01")
        self.assertEqual(no_date["meetings"], [])
        self.assertEqual(no_date["total"], 0)
        response, bad_date = await self.get_json("/api/history/meetings?date=2026-13-40")
        self.assertEqual(response.status, 400)
        self.assertIn("YYYY-MM-DD", bad_date["message"])

    # ── 4b. #491 q 覆盖名称 / 编号 / 三形态日期 ────────────────
    async def test_query_covers_registry_title_key_id_and_date_forms(self):
        registry = await self.use_registry()
        registry.create(instance_id=M2, title="qa6-r6-remind", state="closed")
        self.seed_meeting(K1, meeting_id=M1, title="产品评审会",
                          started="2026-12-08T09:00:00", ended="2026-12-08T10:00:00")
        self.seed_meeting(K2, meeting_id=M2, agenda_title="QA提醒-甲",
                          started="2026-12-09T14:00:00", ended="2026-12-09T15:00:00",
                          markdown=MD2)
        # 库 title 为空时按注册表标题命中（历史页此前只认 title/agenda_json）
        _, by_name = await self.get_json("/api/history/meetings?q=qa6-r6-remind")
        self.assertEqual([m["meeting_key"] for m in by_name["meetings"]], [K2])
        self.assertEqual(by_name["meetings"][0]["title"], "qa6-r6-remind")
        # 会议编号：meeting_key 与 meeting_id 都能命中
        _, by_key = await self.get_json("/api/history/meetings?q=" + quote(K1))
        self.assertEqual([m["meeting_key"] for m in by_key["meetings"]], [K1])
        _, by_id = await self.get_json("/api/history/meetings?q=" + quote(M2[:12]))
        self.assertEqual([m["meeting_key"] for m in by_id["meetings"]], [K2])
        # 8 位 / 横线 / 斜线日期同一集合；反例 0
        for term in ("20261208", "2026-12-08", "2026/12/08"):
            _, by_day = await self.get_json("/api/history/meetings?q=" + quote(term))
            self.assertEqual([m["meeting_key"] for m in by_day["meetings"]], [K1], term)
            self.assertEqual(by_day["total"], 1, term)
        _, none = await self.get_json("/api/history/meetings?q=no-such-meeting")
        self.assertEqual(none["meetings"], [])
        self.assertEqual(none["total"], 0)

    # ── 4c. #494 分类下沉服务端：total 与列表同源 ──────────────
    async def test_kind_filter_uses_server_side_classification(self):
        registry = await self.use_registry()
        registry.create(instance_id=M1, title="产品评审会", state="closed")
        self.seed_meeting(K1, meeting_id=M1, agenda_title="开场与议程说明",
                          started="2026-12-09T09:00:00", ended="2026-12-09T10:30:00",
                          markdown=MD1)                       # 注册表有名字 → 正式
        self.seed_meeting(K2, meeting_id="m1", title="a",
                          started="2026-12-10T09:00:00", ended="2026-12-10T10:00:00")
        self.seed_meeting(K3, meeting_id="host-baseline-v1", title="项目进展",
                          started="2026-12-11T09:00:00", ended="2026-12-11T10:00:00")
        self.seed_meeting(K4, meeting_id="default", title="营销方案",
                          started="2026-12-11T12:00:00", ended="2026-12-11T13:00:00")
        _, all_body = await self.get_json("/api/history/meetings")
        self.assertEqual(all_body["total"], 4)
        # 无 kind 参数时响应形状不变
        self.assertEqual(set(all_body["filters"]), {"q", "date", "host"})
        _, test_body = await self.get_json("/api/history/meetings?kind=test&limit=1")
        self.assertEqual(test_body["total"], 2)                 # 批量默认「a」+ baseline
        self.assertEqual(len(test_body["meetings"]), 1)         # total 与切片独立
        self.assertEqual(test_body["filters"]["kind"], "test")
        _, official_body = await self.get_json("/api/history/meetings?kind=official")
        self.assertEqual(official_body["total"], 2)
        self.assertEqual({m["meeting_key"] for m in official_body["meetings"]},
                         {K1, K4})
        csv_response = await self.client.get(
            "/api/history/meetings?format=csv&kind=test")
        self.assertEqual(csv_response.headers.get("X-Kunyu-Export-Rows"), "2")
        response, bad = await self.get_json("/api/history/meetings?kind=unknown")
        self.assertEqual(response.status, 400)
        self.assertIn("kind", bad["message"])

    # ── 5. 单场纪要 ────────────────────────────────────────
    async def test_detail_with_minutes(self):
        self.seed_three()
        response, body = await self.get_json(f"/api/history/meetings/{K1}")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        # 按 meeting_key 命中的行，对外 instance_id 仍是 meeting_id
        self.assertEqual(body["meeting"]["instance_id"], M1)
        self.assertEqual(body["meeting"]["meeting_key"], K1)
        self.assertEqual(body["meeting"]["title"], "产品评审会")
        self.assertTrue(body["meeting"]["has_minutes"])
        self.assertEqual(body["meeting"]["duration_seconds"], 5400)
        self.assertEqual(body["minutes"]["markdown"], MD1)
        self.assertFalse(body["minutes"]["truncated"])
        self.assertEqual(body["minutes"]["name"], K1 + ".md")
        self.assertNotIn("/root", json.dumps(body, ensure_ascii=False))
        # meeting_id 与 meeting_key 两种寻址结果一致
        _, by_id = await self.get_json(f"/api/history/meetings/{M1}")
        self.assertEqual(by_id["meeting"], body["meeting"])
        self.assertEqual(by_id["minutes"], body["minutes"])

    async def test_detail_reused_meeting_id_is_409_ambiguous(self):
        # meeting_id 跨场复用：≥2 场必须 409 + 候选 meeting_key，不静默取最近一场。
        self.seed_three()
        self.seed_meeting(K4, meeting_id=M1, title="产品评审会（第二次）",
                          started="2026-12-11T12:00:00", ended="2026-12-11T12:30:00",
                          markdown=MD4)
        response, ambiguous = await self.get_json(f"/api/history/meetings/{M1}")
        self.assertEqual(response.status, 409)
        self.assertEqual(ambiguous["code"], "ambiguous_instance_id")
        keys = [x["meeting_key"] for x in ambiguous["candidates"]]
        self.assertEqual(keys, [K4, K1])   # 按时间倒序
        self.assertNotIn("minutes", ambiguous)
        # 唯一 meeting_key 仍可精确打开任一旧场，不串场
        response, older = await self.get_json(f"/api/history/meetings/{K1}")
        self.assertEqual(response.status, 200)
        self.assertEqual(older["meeting"]["meeting_key"], K1)
        self.assertEqual(older["minutes"]["markdown"], MD1)
        response, newer = await self.get_json(f"/api/history/meetings/{K4}")
        self.assertEqual(newer["minutes"]["markdown"], MD4)

    async def test_detail_meeting_key_wins_over_reused_meeting_id(self):
        # 极端并发：A 的 meeting_key 恰好等于 B 的 meeting_id 时，key 精确命中优先。
        self.seed_meeting("20261211-120000-444444-structured", meeting_id=M4,
                          title="按 key", started="2026-12-11T12:00:00",
                          ended="2026-12-11T12:30:00", markdown=MD4)
        self.seed_meeting(K1, meeting_id="20261211-120000-444444-structured",
                          title="按 id", started="2026-12-09T09:00:00",
                          ended="2026-12-09T10:00:00", markdown=MD1)
        response, body = await self.get_json(
            "/api/history/meetings/20261211-120000-444444-structured")
        self.assertEqual(response.status, 200)
        self.assertEqual(body["meeting"]["meeting_key"],
                         "20261211-120000-444444-structured")
        self.assertEqual(body["meeting"]["title"], "按 key")

    async def test_detail_empty_meeting_id_falls_back_to_key(self):
        self.seed_meeting(K1, meeting_id="", title="无实例 id 的旧场次",
                          started="2026-12-09T09:00:00", ended="2026-12-09T10:00:00",
                          markdown=MD1)
        _, listing = await self.get_json("/api/history/meetings")
        self.assertEqual(listing["meetings"][0]["instance_id"], K1)
        self.assertEqual(listing["meetings"][0]["meeting_key"], K1)
        response, body = await self.get_json(f"/api/history/meetings/{K1}")
        self.assertEqual(response.status, 200)
        self.assertEqual(body["meeting"]["instance_id"], K1)
        self.assertEqual(body["minutes"]["markdown"], MD1)

    async def test_detail_without_minutes_is_404_minutes_not_found(self):
        self.seed_three()
        response, body = await self.get_json(f"/api/history/meetings/{K3}")
        self.assertEqual(response.status, 404)
        self.assertEqual(body["code"], "minutes_not_found")
        self.assertEqual(body["message"], "本场会议暂无纪要")
        self.assertIsNone(body["minutes"])
        self.assertEqual(body["meeting"]["meeting_key"], K3)
        self.assertFalse(body["meeting"]["has_minutes"])
        # 空态元数据够页面显示，但不带任何别的场次 markdown
        self.assertNotIn(MD1, json.dumps(body, ensure_ascii=False))
        self.assertNotIn(MD2, json.dumps(body, ensure_ascii=False))

    async def test_detail_unknown_meeting_404(self):
        response, body = await self.get_json("/api/history/meetings/nope-0000-0000")
        self.assertEqual(response.status, 404)
        self.assertEqual(body["message"], "会议不存在")

    async def test_detail_never_falls_back_to_another_meeting(self):
        # 目标会议存在但没有纪要 → 404 minutes_not_found；绝不回落别的场次 markdown
        self.seed_meeting(K1, title="目标会议", started="2026-12-09T09:00:00",
                          ended="2026-12-09T10:00:00")
        self.seed_meeting(K4, title="另一场会议", started="2026-12-11T12:00:00",
                          ended="2026-12-11T12:30:00", markdown=MD4)
        response, body = await self.get_json(f"/api/history/meetings/{K1}")
        self.assertEqual(response.status, 404)
        self.assertEqual(body["code"], "minutes_not_found")
        self.assertIsNone(body["minutes"])
        self.assertFalse(body["meeting"]["has_minutes"])
        self.assertNotIn(MD4, json.dumps(body, ensure_ascii=False))
        # 库里只有 K4 有纪要；K4 自己仍能取到
        _, other = await self.get_json(f"/api/history/meetings/{K4}")
        self.assertEqual(other["minutes"]["markdown"], MD4)
        # 不存在的 id 也不会回落到 K4
        response, missing = await self.get_json("/api/history/meetings/ghost-0000-0000")
        self.assertEqual(response.status, 404)
        self.assertNotIn(MD4, json.dumps(missing, ensure_ascii=False))

    async def test_host_unrecorded_degrades_explicitly(self):
        # 真实库没有主持人字段：筛选不生效，明确报 host_recorded=false，
        # 不把“未记录”说成“没有会议”，也不假造 host。
        self.seed_three()
        response, body = await self.get_json(
            "/api/history/meetings?host=" + quote("张主持"))
        self.assertEqual(response.status, 200)
        self.assertEqual(body["host_recorded"], False)
        self.assertEqual(body["host_filter_applied"], False)
        self.assertEqual(body["total"], 3)
        self.assertTrue(all(m["host"] is None for m in body["meetings"]))
        csv_response = await self.client.get(
            "/api/history/meetings?format=csv&host=" + quote("张主持"))
        self.assertEqual(csv_response.headers.get("X-Kunyu-Host-Recorded"), "0")
        self.assertEqual(csv_response.headers.get("X-Kunyu-Host-Filter-Applied"), "0")

    async def test_host_comes_only_from_meta_json(self):
        self.seed_meeting(K1, meeting_id=M1, title="有主持人字段的会议",
                          started="2026-12-09T09:00:00", ended="2026-12-09T10:00:00",
                          markdown=MD1)
        conn = connect(self.db)
        try:
            conn.execute(
                "UPDATE meetings SET meta_json=? WHERE meeting_key=?",
                (json.dumps({"host": "张主持"}, ensure_ascii=False), K1),
            )
        finally:
            conn.close()
        _, listing = await self.get_json("/api/history/meetings")
        self.assertEqual(listing["meetings"][0]["host"], "张主持")

    # ── 5b. 主持人：registry（新流程真实数据源） ────────────
    async def test_registry_host_enriches_list_detail_and_filter(self):
        registry = await self.use_registry()
        registry.create(instance_id=M1, host="张三", title="产品评审会", state="live")
        registry.create(instance_id=M2, host="李四", title="客户沟通会", state="live")
        self.seed_meeting(K1, meeting_id=M1, title="产品评审会",
                          started="2026-12-09T09:00:00", ended="2026-12-09T10:30:00",
                          markdown=MD1)
        self.seed_meeting(K2, meeting_id=M2, title="客户沟通会",
                          started="2026-12-10T14:00:00", ended="2026-12-10T15:00:00",
                          markdown=MD2)
        self.seed_meeting(K3, meeting_id="host-baseline-v1", title="旧浏览器记录",
                          started="2026-12-11T10:00:00", ended="2026-12-11T10:20:00")

        _, listing = await self.get_json("/api/history/meetings")
        self.assertEqual(listing["host_recorded"], True)
        self.assertEqual([m["host"] for m in listing["meetings"]][:3],
                         [None, "李四", "张三"])
        # 子串筛选：输入「张」命中「张三」
        _, by_host = await self.get_json(
            "/api/history/meetings?host=" + quote("张"))
        self.assertEqual(by_host["host_filter_applied"], True)
        self.assertEqual(by_host["total"], 1)
        self.assertEqual([m["meeting_key"] for m in by_host["meetings"]], [K1])
        self.assertEqual(by_host["meetings"][0]["host"], "张三")
        _, none = await self.get_json("/api/history/meetings?host=" + quote("王"))
        self.assertEqual(none["total"], 0)
        # 旧记录无 registry → null，不拿 meeting_id 冒充
        _, detail = await self.get_json(f"/api/history/meetings/{K3}")
        self.assertIsNone(detail["meeting"]["host"])
        # 详情也 enrich
        _, detail_k1 = await self.get_json(f"/api/history/meetings/{K1}")
        self.assertEqual(detail_k1["meeting"]["host"], "张三")
        # CSV 同样 enrich + 过滤
        csv_response = await self.client.get(
            "/api/history/meetings?format=csv&host=" + quote("张"))
        self.assertEqual(csv_response.headers.get("X-Kunyu-Host-Recorded"), "1")
        self.assertEqual(csv_response.headers.get("X-Kunyu-Host-Filter-Applied"), "1")
        self.assertEqual(csv_response.headers.get("X-Kunyu-Export-Rows"), "1")
        text = await csv_response.text()
        self.assertIn("张三", text)
        self.assertNotIn("李四", text)
        self.assertNotIn("未记录", text)

    async def test_registry_program_session_id_maps_to_host(self):
        registry = await self.use_registry()
        registry.create(instance_id="aaaa1111bbbb2222", program_session_id=M1,
                        host="王五", title="换舞台会话", state="live")
        self.seed_meeting(K1, meeting_id=M1, title="换舞台会话",
                          started="2026-12-09T09:00:00", ended="2026-12-09T10:00:00")
        _, listing = await self.get_json("/api/history/meetings")
        self.assertEqual(listing["meetings"][0]["host"], "王五")

    async def test_registry_without_host_degrades(self):
        registry = await self.use_registry()
        # host 字段刚上线：旧记录只有 null
        registry.create(instance_id=M2, title="旧记录", state="live")
        self.seed_meeting(K1, meeting_id="host-baseline-v1", title="旧浏览器记录",
                          started="2026-12-09T09:00:00", ended="2026-12-09T10:00:00")
        _, listing = await self.get_json("/api/history/meetings")
        self.assertEqual(listing["host_recorded"], False)
        self.assertIsNone(listing["meetings"][0]["host"])
        _, filtered = await self.get_json(
            "/api/history/meetings?host=" + quote("张"))
        self.assertEqual(filtered["host_filter_applied"], False)
        self.assertEqual(filtered["total"], 1)     # 筛选不生效，不误报 0

    async def test_registry_bad_json_does_not_500(self):
        import logging
        registry = await self.use_registry()
        registry.create(instance_id=M1, host="张三", title="好记录", state="live")
        bad = Path(registry.root) / "badjson0001.json"
        bad.write_text("{bad", encoding="utf-8")
        # 注册表会 warning + traceback（预期降级），测试里压掉噪声
        logging.getLogger("server.meeting_registry").setLevel(logging.CRITICAL)
        self.addCleanup(logging.getLogger("server.meeting_registry").setLevel, logging.NOTSET)
        self.seed_meeting(K1, meeting_id=M1, title="好记录",
                          started="2026-12-09T09:00:00", ended="2026-12-09T10:00:00")
        response, listing = await self.get_json("/api/history/meetings")
        self.assertEqual(response.status, 200)
        self.assertEqual(listing["host_recorded"], True)
        self.assertEqual(listing["meetings"][0]["host"], "张三")

    async def test_host_filter_with_pagination_slices_after_filter(self):
        registry = await self.use_registry()
        registry.create(instance_id=M1, host="张三", state="live")
        registry.create(instance_id=M2, host="张三", state="live")
        registry.create(instance_id=M3, host="张三", state="live")
        for key, mid, day in ((K1, M1, "2026-12-09"), (K2, M2, "2026-12-10"),
                              (K4, M3, "2026-12-11")):
            self.seed_meeting(key, meeting_id=mid, title="会议" + day,
                              started=day + "T09:00:00", ended=day + "T10:00:00")
        _, first = await self.get_json(
            "/api/history/meetings?host=" + quote("张") + "&limit=2&offset=0")
        self.assertEqual(first["total"], 3)
        self.assertEqual(len(first["meetings"]), 2)
        _, second = await self.get_json(
            "/api/history/meetings?host=" + quote("张") + "&limit=2&offset=2")
        self.assertEqual(len(second["meetings"]), 1)
        self.assertEqual(second["total"], 3)
        self.assertEqual({m["instance_id"] for m in first["meetings"] + second["meetings"]},
                         {M1, M2, M3})

    async def test_host_filter_applies_to_list_and_csv(self):
        self.seed_three()
        conn = connect(self.db)
        try:
            conn.execute("UPDATE meetings SET meta_json=? WHERE meeting_key=?",
                         (json.dumps({"主持人": "张主持"}, ensure_ascii=False), K1))
            conn.execute("UPDATE meetings SET meta_json=? WHERE meeting_key=?",
                         (json.dumps({"host_name": "李主持"}, ensure_ascii=False), K2))
        finally:
            conn.close()
        _, by_host = await self.get_json(
            "/api/history/meetings?host=" + quote("张主持"))
        self.assertEqual([m["meeting_key"] for m in by_host["meetings"]], [K1])
        self.assertEqual(by_host["total"], 1)
        _, by_alias = await self.get_json(
            "/api/history/meetings?host=" + quote("李主持"))
        self.assertEqual([m["meeting_key"] for m in by_alias["meetings"]], [K2])
        _, unknown = await self.get_json(
            "/api/history/meetings?host=" + quote("王主持"))
        self.assertEqual(unknown["meetings"], [])
        self.assertEqual(unknown["total"], 0)
        # 一条损坏的 meta_json 不能让整表 500；json_valid 先挡掉再比较。
        conn = connect(self.db)
        try:
            conn.execute("UPDATE meetings SET meta_json='{bad' WHERE meeting_key=?", (K3,))
        finally:
            conn.close()
        response, listing = await self.get_json("/api/history/meetings")
        self.assertEqual(response.status, 200)
        self.assertEqual(listing["total"], 3)
        response = await self.client.get(
            "/api/history/meetings?format=csv&host=" + quote("张主持"))
        self.assertEqual(response.status, 200)
        text = await response.text()
        self.assertIn("张主持", text)
        self.assertNotIn("李主持", text)

    async def test_csv_export_bom_and_columns(self):
        self.seed_three()
        self.seed_meeting("20261211-130000-555555-structured", title="增长,50% 复盘",
                          started="2026-12-11T13:00:00", ended="2026-12-11T13:30:00")
        response = await self.client.get("/api/history/meetings?format=csv")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "text/csv")
        self.assertIn("attachment", response.headers.get("Content-Disposition", ""))
        self.assertEqual(response.headers.get("X-Kunyu-Export-Rows"), "4")
        text = await response.text()
        self.assertTrue(text.startswith("\ufeff"))
        rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
        self.assertEqual(rows[0], ["日期", "标题", "时长", "状态", "主持人", "纪要有无",
                                   "meeting_key", "instance_id", "纪要文件名"])
        self.assertEqual(len(rows), 5)              # 表头 + 4 场
        newest_row = [r for r in rows[1:] if r[6] == "20261211-130000-555555-structured"][0]
        self.assertEqual(newest_row[5], "无")
        self.assertEqual(newest_row[4], "未记录")     # host 缺失不瞎猜
        titled = [r for r in rows[1:] if r[1] == "增长,50% 复盘"]
        self.assertEqual(len(titled), 1)             # 逗号字段被正确引用
        k1_row = [r for r in rows[1:] if r[6] == K1][0]
        self.assertEqual(k1_row[3], "已结束")
        self.assertEqual(k1_row[5], "有")
        self.assertEqual(k1_row[8], K1 + ".md")
        self.assertNotIn(MD1, text)                  # 不含 markdown 正文
        self.assertNotIn("/root", text)
        self.assertNotIn("meeting_host", text)
        # 导出与列表同一套 q/date 过滤
        response = await self.client.get(
            "/api/history/meetings?format=csv&date=2026-12-10")
        text = await response.text()
        rows = [line for line in text.splitlines() if line.strip()]
        self.assertEqual(len(rows), 2)              # 表头 + K2
        self.assertIn("客户沟通会", text)
        self.assertIn("meeting-history-20261210.csv",
                      response.headers.get("Content-Disposition", ""))
        # 分页参数同样生效（limit=1 → 1 行数据，并标 Partial）
        response = await self.client.get("/api/history/meetings?format=csv&limit=1")
        self.assertEqual(response.headers.get("X-Kunyu-Export-Rows"), "1")
        self.assertEqual(response.headers.get("X-Kunyu-Export-Partial"), "1")
        response = await self.client.get("/api/history/meetings?format=xlsx")
        self.assertEqual(response.status, 400)
        self.assertIn("csv", (await response.json())["message"])

    async def test_cors_add_accepts_every_history_route(self):
        # P0 启动回归：app.py 在 setup 后对每条 route 调 cors.add；
        # 通配方法路由会抛 ValueError（曾导致启动失败），这里锁住。
        import aiohttp_cors

        app = web.Application()
        setup_history_routes(app, db_path=str(self.db))
        cors = aiohttp_cors.setup(app, defaults={
            "*": aiohttp_cors.ResourceOptions(
                allow_credentials=True, expose_headers="*", allow_headers="*"),
        })
        routes = list(app.router.routes())
        self.assertGreaterEqual(len(routes), 11)
        for route in routes:
            cors.add(route)  # 不抛 ValueError 即通过

    # ── 6. 非法 instance_id ────────────────────────────────
    async def test_invalid_instance_id(self):
        for path in (
            "/api/history/meetings/..%2F..%2Fetc%2Fpasswd",
            "/api/history/meetings/" + "a" * 129,
            "/api/history/meetings/%3Cscript%3E",
        ):
            response, body = await self.get_json(path)
            self.assertEqual(response.status, 400, path)
            self.assertEqual(body["message"], "instance_id 格式不正确")
        # 空 id 落到命名空间兜底（404 JSON），不落到详情处理器、也不回落最新
        response, body = await self.get_json("/api/history/meetings/")
        self.assertEqual(response.status, 404)
        self.assertEqual(response.content_type, "application/json")
        self.assertEqual(body["message"], "接口不存在")

    # ── 7. 鉴权 ────────────────────────────────────────────
    async def test_unauthorized_returns_401(self):
        app = web.Application()
        setup_history_routes(app, db_path=str(self.db), authorized=lambda request: False)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        for path in ("/api/history/meetings", f"/api/history/meetings/{K1}"):
            response = await client.get(path)
            self.assertEqual(response.status, 401, path)
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            body = await response.json()
            self.assertEqual(body["code"], "unauthorized")

    # ── 8. 路由可达性 / 命名空间兜底 ───────────────────────
    async def test_route_reachability_and_json_404(self):
        self.seed_three()
        response, body = await self.get_json("/api/history/meetings")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "application/json")
        response = await self.client.get(f"/api/history/meetings/{K1}")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "application/json")

        response, body = await self.get_json("/api/history/nope")
        self.assertEqual(response.status, 404)
        self.assertEqual(response.content_type, "application/json")
        self.assertEqual(body["message"], "接口不存在")
        response, body = await self.get_json("/api/history/meetings/a/b")
        self.assertEqual(response.status, 404)
        self.assertEqual(body["message"], "接口不存在")

        response = await self.client.post("/api/history/meetings", json={})
        self.assertEqual(response.status, 405)
        self.assertEqual(response.content_type, "application/json")
        self.assertEqual(response.headers.get("Allow"), "GET, HEAD")

    async def test_history_namespace_not_swallowed_by_root_static(self):
        # 生产顺序：先 setup_history_routes 后 add_static('/')；未知命名空间仍须 JSON 404。
        web_root = Path(__file__).resolve().parents[1] / "web"
        app = web.Application()
        setup_history_routes(app, db_path=str(self.db))
        app.router.add_static("/", path=str(web_root))
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        response = await client.get("/api/history/xxx")
        self.assertEqual(response.status, 404)
        self.assertEqual(response.content_type, "application/json")
        response = await client.post("/api/history/meetings", json={})
        self.assertEqual(response.status, 405)
        self.assertEqual(response.content_type, "application/json")
        response = await client.get("/api/history/meetings")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "application/json")

    # ── 9. 长纪要截断 + 不泄露路径 ─────────────────────────
    async def test_markdown_truncated_and_no_paths_leaked(self):
        long_md = "# 长会 2026-12-11 09:00\n" + ("内容" * 120_000)
        self.seed_meeting(K1, title="长会", started="2026-12-11T09:00:00",
                          ended="2026-12-11T10:00:00", markdown=long_md,
                          md_name="20261211-090000-111111.md")
        _, body = await self.get_json(f"/api/history/meetings/{K1}")
        self.assertEqual(len(body["minutes"]["markdown"]), 200_000)
        self.assertTrue(body["minutes"]["truncated"])
        payload = json.dumps(body, ensure_ascii=False)
        for forbidden in ("/root", "meeting_host", "session_dir", "\\u"):
            self.assertNotIn(forbidden, payload)
        self.assertEqual(body["minutes"]["name"], "20261211-090000-111111.md")
        self.assertNotIn("/", body["minutes"]["name"])


    # ── 10. #435 时间口径：历史混排行 + UTC 反例 + 幂等 + 日期筛选 ──
    async def test_history_duration_normalizes_legacy_timezone_mix(self):
        init_db(self.db)
        fmt = "%Y-%m-%dT%H:%M:%S"
        reals = [270, 2586, 60, 300, 1200, 1800, 2700, 3600, 5400, 7200]
        legacy = []
        for i, real in enumerate(reals):
            start = datetime(2026, 12, 14, 17, 26, 5) + timedelta(seconds=10 * i)
            end = start + timedelta(hours=8, seconds=real)
            legacy.append((f"tz-mixed-{i}", start.strftime(fmt), end.strftime(fmt),
                           start.strftime(fmt), real))
        conn = connect(self.db)
        try:
            # 10 条旧混排行：#408 生产形态（started_at/created_at=UTC 墙钟，
            # ended_at/updated_at=服务收口的 CST 墙钟）。
            conn.executemany(
                "INSERT INTO meetings (meeting_key, meeting_id, title, status, started_at, "
                "ended_at, created_at, updated_at) VALUES (?,?,'','closed',?,?,?,?)",
                [(key, "tz" + key, started, ended, created, ended)
                 for key, started, ended, created, _ in legacy],
            )
            rows = (
                ("tz-legacy-cst", "2026-12-13T09:00:00", "2026-12-13T09:30:00",
                 "2026-12-13T09:00:00"),
                # 反例：测试进程整行按 UTC 写下的旧行，时长不能被改。
                ("tz-legacy-utc", "2026-12-10T05:00:00", "2026-12-10T05:05:00",
                 "2026-12-10T05:00:00"),
                # 反例：修复后的新行（带偏移），权威，不得再减 8 小时。
                ("tz-utc-new", "2026-12-15T08:00:00+00:00", "2026-12-15T08:20:00+00:00",
                 "2026-12-15T08:00:00+00:00"),
            )
            conn.executemany(
                "INSERT INTO meetings (meeting_key, meeting_id, title, status, started_at, "
                "ended_at, created_at, updated_at) VALUES (?,?,'','closed',?,?,?,?)",
                [(key, "tz" + key, started, ended, created, ended)
                 for key, started, ended, created in rows],
            )
        finally:
            conn.close()

        _, body = await self.get_json("/api/history/meetings?limit=50")
        by_key = {m["meeting_key"]: m for m in body["meetings"]}
        for key, started, ended, created, real in legacy:
            item = by_key[key]
            # 修前口径（naive 直接相减）系统性多 8 小时；修后等于真实时长。
            raw = int((datetime.fromisoformat(ended) -
                       datetime.fromisoformat(started)).total_seconds())
            self.assertEqual(raw, real + 8 * 3600, key)
            self.assertEqual(item["duration_seconds"], real, key)
            # 展示层：started_at 前移 8h 到 CST 墙钟，ended_at 原样。
            self.assertEqual(item["started_at"],
                             (datetime.fromisoformat(started) +
                              timedelta(hours=8)).strftime(fmt), key)
            self.assertEqual(item["ended_at"], ended, key)

        self.assertEqual(by_key["tz-legacy-cst"]["duration_seconds"], 1800)
        self.assertEqual(by_key["tz-legacy-cst"]["started_at"], "2026-12-13T09:00:00")
        # 反例：整行 UTC 墙钟的旧行，时长与更新前一致（300s）。
        self.assertEqual(by_key["tz-legacy-utc"]["duration_seconds"], 300)
        self.assertEqual(by_key["tz-utc-new"]["duration_seconds"], 1200)
        self.assertEqual(by_key["tz-utc-new"]["started_at"], "2026-12-15T16:00:00")
        # 排序用有效 UTC 时刻：12-15 16:00 CST 的新行第一。
        self.assertEqual(body["meetings"][0]["meeting_key"], "tz-utc-new")

        # 幂等：同一批行连续读 3 次，duration 恒定，库内文本不变。
        durations = []
        for _ in range(3):
            _, again = await self.get_json("/api/history/meetings?limit=50")
            durations.append({m["meeting_key"]: m["duration_seconds"]
                              for m in again["meetings"]})
        self.assertEqual(durations[0], durations[1])
        self.assertEqual(durations[1], durations[2])
        self.assertEqual(durations[2]["tz-mixed-0"], 270)
        conn = connect(self.db)
        try:
            stored = conn.execute(
                "SELECT started_at, ended_at, created_at FROM meetings "
                "WHERE meeting_key='tz-mixed-0'"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(tuple(stored), (legacy[0][1], legacy[0][2], legacy[0][3]))

        # date 筛选按 CST 展示日：混排行的 started_at 已前移到 12-15，
        # 不能再用存储的 UTC 日期（12-14）过滤。
        _, by_date = await self.get_json("/api/history/meetings?date=2026-12-15")
        self.assertEqual(by_date["total"], len(legacy) + 1)
        self.assertEqual({m["meeting_key"] for m in by_date["meetings"]},
                         {row[0] for row in legacy} | {"tz-utc-new"})
        _, by_cst_day = await self.get_json("/api/history/meetings?date=2026-12-13")
        self.assertEqual([m["meeting_key"] for m in by_cst_day["meetings"]],
                         ["tz-legacy-cst"])

        # 新写入（走 touch/close）落 UTC+偏移，接口 duration 与真实起止差一致。
        started = datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc)
        ended = started + timedelta(minutes=7)
        touch_meeting("tz-new-run", "tznew", status="live", started_at=started,
                      db_path=str(self.db))
        close_meeting("tz-new-run", ended_at=ended, db_path=str(self.db))
        _, after = await self.get_json("/api/history/meetings?limit=50")
        new_item = next(m for m in after["meetings"] if m["meeting_key"] == "tz-new-run")
        self.assertEqual(new_item["duration_seconds"], 420)
        self.assertEqual(new_item["started_at"], "2026-12-16T16:00:00")

if __name__ == "__main__":
    unittest.main()
