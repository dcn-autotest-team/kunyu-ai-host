"""#326 纪要待办：`actions_json` 覆写、PATCH 契约、CSV RFC4180 往返。

全部用临时 SQLite + aiohttp TestServer，不连 8010/生产库、不起浏览器。
真实 HTTP 响应原文与落盘元数据由 `test_patch_persists_overlay` 等用例断言。
"""
import asyncio
import csv
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.minutes import actions as minute_actions
from host.minutes import summarizer
from host.minutes.store import (
    MinutesStore, close_meeting, connect, touch_meeting,
)
from server.minutes_actions_routes import setup_minutes_actions_routes

KEY = "20261215-090000-000001-structured"
MID = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"
IT_A = "it_00000000a01"
IT_B = "it_00000000b02"
IT_D = "it_00000000d03"


def _item(item_id, text, owner="待确认", due="", due_iso="", status="open",
          kind="action", evidence=None):
    return {
        "id": item_id,
        "type": kind,
        "text": text,
        "owner": owner,
        "due": due,
        "due_iso": due_iso,
        "due_unparsed": False,
        "status": status,
        "agenda_index": 0,
        "agenda_title": "项目进展",
        "evidence": evidence or [],
        "dedup_key": f"{kind}|{owner}|{text}",
        "conflicts_with": [],
    }


def _doc(items, generated="2026-12-15T10:00:05"):
    return {
        "version": 1,
        "meeting_id": MID,
        "generated_at": generated,
        "meeting": {"title": "周会"},
        "agenda": [{"index": 0, "title": "项目进展"}],
        "items": items,
        "summaries": [],
        "counts": {"action": sum(1 for x in items if x["type"] == "action")},
        "turns": 0,
        "llm": {"calls": 0, "failures": 0, "budget_skipped": 0, "enabled": False},
        "fallback": False,
        "session_dir": "/tmp/session",
    }


def _markdown(doc):
    return summarizer.render_minutes(
        doc["meeting"], doc["agenda"], doc["items"], {}, {
            "structured": "ok", "turns": 0, "mode": "local",
            "llm_calls": 0, "llm_failures": 0,
        })


def _seed_doc(db, doc, key=KEY, meeting_id=MID, md_name=None,
              started="2026-12-15T09:00:00", ended="2026-12-15T10:00:00"):
    # 同一 meeting_id 的两场必须有不同的 started_at（#511 按秒判重）。
    touch_meeting(key, meeting_id, [{"title": "项目进展"}], "live",
                  started, str(db), f"/tmp/{key}")
    close_meeting(key, ended, title="周会", db_path=str(db))
    conn = connect(db)
    try:
        conn.execute(
            "INSERT INTO minutes_docs (meeting_key, doc_json, markdown, md_name, generated_at) "
            "VALUES (?,?,?,?,?) ON CONFLICT(meeting_key) DO UPDATE SET "
            "doc_json=excluded.doc_json, markdown=excluded.markdown, "
            "md_name=excluded.md_name, generated_at=excluded.generated_at",
            (key, json.dumps(doc, ensure_ascii=False), _markdown(doc),
             md_name or f"{key}.md", doc["generated_at"]),
        )
    finally:
        conn.close()


def _doc_row(db, key=KEY):
    conn = connect(db)
    try:
        return conn.execute(
            "SELECT doc_json, markdown FROM minutes_docs WHERE meeting_key=?", (key,)
        ).fetchone()
    finally:
        conn.close()


LATEST_KEY = "20261215-100000-000002-structured"
LATEST_FILE = "20261215-100000-000002.md"
OLD_KEY = "20261215-080000-000001-structured"
OLD_FILE = "20261215-080000-000001.md"
OTHER_MID = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"
OTHER_KEY = "20261215-110000-000003-structured"
OTHER_FILE = "20261215-110000-000003.md"

# GET/PATCH without `file` on the pre-#390 code must produce these exact
# bodies. `LegacyByteCompatTest` is also run against a `git archive
# origin/main` tree to prove the hashes were produced by the old code.
LEGACY_GET_SHA256 = "95706c38fe022d8e6f02ee45ec94555aaf5845e202398c49e0b19700462f7223"
LEGACY_PATCH_SHA256 = "403165cf51b40b7d96e570a41dc4b02dc578ac05220a62095653834b2ec2860f"

def _actions_doc(items):
    return _doc(items)


class ValidationTest(unittest.TestCase):
    def test_status_enum_is_strict(self):
        for bad in ("finished", "", "  ", "DONE_X", 1, None):
            with self.assertRaises(minute_actions.ActionError) as ctx:
                minute_actions.normalize_status(bad)
            self.assertEqual(ctx.exception.status, 400)

    def test_due_requires_real_iso_date(self):
        for bad in ("明天", "2026-13-01", "2026-02-30", "2026-12-2", 20261220):
            with self.assertRaises(minute_actions.ActionError) as ctx:
                minute_actions.normalize_due(bad)
            self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(minute_actions.normalize_due("2026-12-20"), "2026-12-20")
        self.assertEqual(minute_actions.normalize_due(None), "")

    def test_owner_is_trimmed_and_bounded(self):
        self.assertEqual(minute_actions.normalize_owner("  张三 "), "张三")
        for bad in ("a" * 65, "张\n三", 42):
            with self.assertRaises(minute_actions.ActionError):
                minute_actions.normalize_owner(bad)

    def test_empty_update_is_rejected(self):
        with self.assertRaises(minute_actions.ActionError) as ctx:
            minute_actions.patch_action(None, MID, item_id=IT_A, fields={}, meeting_key=KEY)
        self.assertEqual(ctx.exception.code, "invalid")


class CsvRoundTripTest(unittest.TestCase):
    ACTIONS = [
        {"index": 0, "text": "联调，验收", "owner": "张三", "due": "2026-12-20",
         "due_iso": "2026-12-20", "status": "done"},
        {"index": 1, "text": '报价"复核"', "owner": "李四", "due": "",
         "due_iso": "", "status": "open"},
        {"index": 2, "text": "第一行\n第二行", "owner": "待确认", "due": "2026-12-21",
         "due_iso": "2026-12-21", "status": "blocked"},
        {"index": 3, "text": "中文待办：上线复核", "owner": "王五", "due": "",
         "due_iso": "", "status": "open"},
        {"index": 4, "text": "长" * 300, "owner": "赵六", "due": "2026-12-22",
         "due_iso": "2026-12-22", "status": "done"},
        {"index": 5, "text": "=SUM(A1)", "owner": "孙七", "due": "2026-12-23",
         "due_iso": "2026-12-23", "status": "open"},
    ]

    def test_roundtrip_preserves_every_field(self):
        text = minute_actions.render_actions_csv(self.ACTIONS)
        parsed = minute_actions.parse_actions_csv(text)
        self.assertEqual(len(parsed), len(self.ACTIONS))
        for written, read in zip(self.ACTIONS, parsed):
            self.assertEqual(read["index"], written["index"])
            self.assertEqual(read["text"], written["text"])
            self.assertEqual(read["owner"], written["owner"])
            self.assertEqual(read["due"], written["due"])
            self.assertEqual(read["status"], written["status"])
        # RFC4180: a cell with a newline stays one quoted field.
        raw = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
        self.assertEqual(raw[0], list(minute_actions.CSV_COLUMNS))
        self.assertEqual(raw[3][1], "第一行\n第二行")
        self.assertEqual(raw[2][1], '报价"复核"')

    def test_header_only_for_no_actions(self):
        text = minute_actions.render_actions_csv([])
        rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
        self.assertEqual(rows, [list(minute_actions.CSV_COLUMNS)])
        self.assertEqual(minute_actions.parse_actions_csv(text), [])


class MarkdownRewriteTest(unittest.TestCase):
    def test_only_action_section_changes(self):
        items = [
            _item(IT_A, "联调排期", due="周三", due_iso="2026-12-17"),
            _item("it_risk", "联调风险", kind="risk"),
        ]
        markdown = _markdown(_doc(items))
        merged = dict(items[0], owner="张三", due="2026-12-20", due_iso="2026-12-20",
                      status="done")
        out, changed = minute_actions.rewrite_action_section(
            markdown, [merged, items[1]])
        self.assertTrue(changed)
        self.assertIn("## 待办（action）\n- 联调排期｜负责人：张三"
                      "｜截止：2026-12-20｜状态：已完成\n", out)
        self.assertIn("## 风险（risk）\n- 联调风险", out)
        self.assertNotIn("- 联调排期｜负责人：待确认", out)

    def test_evidence_quotes_survive_rewrite(self):
        items = [_item(IT_A, "联调排期", evidence=[{"turn_id": "1", "t": 0.0,
                                                  "quote": "张三说联调排期"}] )]
        markdown = _markdown(_doc(items))
        merged = dict(items[0], owner="张三", status="done")
        out, changed = minute_actions.rewrite_action_section(markdown, [merged])
        self.assertTrue(changed)
        self.assertIn("“张三说联调排期”", out)

    def test_missing_heading_is_not_rewritten(self):
        out, changed = minute_actions.rewrite_action_section("# 旧纪要\n- 没有待办标题", [])
        self.assertFalse(changed)
        self.assertEqual(out, "# 旧纪要\n- 没有待办标题")

    def test_open_status_keeps_legacy_line(self):
        line = summarizer.item_lines([_item(IT_A, "联调排期")], "action")[0]
        self.assertEqual(line, "- 联调排期｜负责人：待确认")


class ActionsApiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "meetings.db"
        self.app = web.Application()
        setup_minutes_actions_routes(self.app, db_path=str(self.db))
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.items = [
            _item(IT_A, "联调排期", due="周三", due_iso="2026-12-17"),
            _item(IT_B, "验收材料，含逗号", owner="李四"),
            _item(IT_D, "上线评审", kind="decision"),
        ]
        _seed_doc(self.db, _doc(self.items))

    async def patch(self, body):
        response = await self.client.patch("/api/host/minutes/actions", json=body)
        return response, await response.json()

    async def test_patch_persists_overlay_and_rewrites_markdown(self):
        response, body = await self.patch({
            "meeting_id": MID, "meeting_key": KEY, "index": 0, "owner": "张三",
            "due": "2026-12-20", "status": "done",
        })
        self.assertEqual(response.status, 200, body)
        self.assertEqual(body["code"], 0)
        self.assertTrue(body["data"]["changed"])
        self.assertEqual(body["data"]["item"]["owner"], "张三")
        self.assertEqual(body["data"]["item"]["due"], "2026-12-20")
        self.assertEqual(body["data"]["item"]["status"], "done")

        row = _doc_row(self.db)
        doc = json.loads(row["doc_json"])
        overlay = doc["actions_json"]
        self.assertEqual(overlay["version"], 1)
        self.assertEqual(sorted(overlay["items"]), [IT_A])
        entry = overlay["items"][IT_A]
        self.assertEqual(entry["owner"], "张三")
        self.assertEqual(entry["due"], "2026-12-20")
        self.assertEqual(entry["status"], "done")
        self.assertTrue(entry["updated_at"])
        # 抽取基线不动：item 仍是「待确认」/「周三」，分享页靠 markdown 更新。
        self.assertEqual(doc["items"][0]["owner"], "待确认")
        self.assertEqual(doc["items"][0]["due"], "周三")
        self.assertIn("- 联调排期｜负责人：张三｜截止：2026-12-20｜状态：已完成",
                      row["markdown"])
        self.assertNotIn("- 联调排期｜负责人：待确认", row["markdown"])

    async def test_item_id_patch_is_idempotent(self):
        body = {"meeting_id": MID, "meeting_key": KEY, "item_id": IT_B, "status": "done"}
        first_response, first = await self.patch(body)
        self.assertEqual(first_response.status, 200, first)
        first_doc = _doc_row(self.db)["doc_json"]
        second_response, second = await self.patch(body)
        self.assertEqual(second_response.status, 200, second)
        self.assertEqual(first_response.status, second_response.status)
        # 同值重复 PATCH：响应逐字段一致、库内容逐字节不变。
        self.assertEqual(json.dumps(first, sort_keys=True),
                         json.dumps(second, sort_keys=True))
        self.assertEqual(_doc_row(self.db)["doc_json"], first_doc)
        self.assertEqual(len(json.loads(first_doc)["actions_json"]["items"]), 1)

    async def test_revert_to_baseline_drops_override(self):
        await self.patch({"meeting_id": MID, "meeting_key": KEY, "item_id": IT_A, "status": "done"})
        response, body = await self.patch({
            "meeting_id": MID, "meeting_key": KEY, "item_id": IT_A, "status": "open",
        })
        self.assertEqual(response.status, 200)
        self.assertFalse(body["data"]["changed"])
        doc = json.loads(_doc_row(self.db)["doc_json"])
        self.assertNotIn("actions_json", doc)

    async def test_clear_due_and_owner(self):
        response, body = await self.patch({
            "meeting_id": MID, "meeting_key": KEY, "item_id": IT_A, "due": None, "owner": None,
        })
        self.assertEqual(response.status, 200, body)
        self.assertEqual(body["data"]["item"]["due"], "")
        self.assertEqual(body["data"]["item"]["due_iso"], "")
        self.assertEqual(body["data"]["item"]["owner"], "")

    async def test_concurrent_identical_patch_has_no_duplicates(self):
        body = {"meeting_id": MID, "meeting_key": KEY, "item_id": IT_A, "owner": "张三", "status": "done"}
        first, second = await asyncio.gather(self.patch(body), self.patch(body))
        for response, payload in (first, second):
            self.assertEqual(response.status, 200, payload)
        doc = json.loads(_doc_row(self.db)["doc_json"])
        self.assertEqual(list(doc["actions_json"]["items"]), [IT_A])

    async def test_reverse_cases(self):
        cases = [
            ({"meeting_id": MID, "index": 0, "status": "finished"}, 400, "invalid"),
            ({"meeting_id": MID, "meeting_key": KEY, "index": 0, "status": "finished"}, 400, "invalid"),
            ({"meeting_id": MID, "meeting_key": KEY, "index": 0, "due": "2026-02-30"}, 400, "invalid"),
            ({"meeting_id": MID, "meeting_key": KEY, "index": 0, "due": "明天"}, 400, "invalid"),
            ({"meeting_id": "no-such-meeting", "meeting_key": KEY, "index": 0, "status": "done"},
             409, "conflict"),
            ({"meeting_id": "no-such-meeting", "meeting_key": "no-such-key",
              "index": 0, "status": "done"}, 404, "not_found"),
            ({"meeting_id": MID, "meeting_key": KEY, "index": 99, "status": "done"}, 404, "not_found"),
            ({"meeting_id": MID, "meeting_key": KEY, "item_id": IT_D, "status": "done"}, 400, "not_action"),
            ({"meeting_id": MID, "meeting_key": KEY, "item_id": "it_nope", "status": "done"}, 404, "not_found"),
            ({"meeting_id": MID, "meeting_key": KEY, "status": "done"}, 400, "invalid"),
            ({"meeting_id": MID, "meeting_key": KEY, "item_id": IT_A, "index": 0,
              "status": "done"}, 400, "invalid"),
            ({"meeting_id": MID, "meeting_key": KEY, "index": 0}, 400, "invalid"),
            ({"meeting_id": MID, "index": 0, "status": "done"}, 400, "invalid"),
            ({"index": 0, "status": "done"}, 400, "invalid"),
            ({"meeting_id": MID, "meeting_key": "", "index": 0, "status": "done"}, 400, "invalid"),
        ]
        for body, expected_status, expected_code in cases:
            response, payload = await self.patch(body)
            self.assertEqual(response.status, expected_status, (body, payload))
            self.assertEqual(payload["code"], expected_code, (body, payload))

    async def test_bad_json_and_non_object_body(self):
        response = await self.client.patch(
            "/api/host/minutes/actions", data="{", headers={"Content-Type": "application/json"})
        self.assertEqual(response.status, 400)
        self.assertEqual((await response.json())["code"], "invalid")
        response = await self.client.patch("/api/host/minutes/actions", json=[1])
        self.assertEqual(response.status, 400)

    async def test_csv_export_rfc4180_and_reimport(self):
        _seed_doc(self.db, _doc([
            _item(IT_A, "联调，验收", owner="张三", status="done"),
            _item(IT_B, '报价"复核"', owner="李四"),
            _item("it_c", "第一行\n第二行", owner="王五", status="blocked"),
            _item("it_d", "中文待办：上线复核"),
            _item("it_e", "长" * 300, owner="赵六"),
        ]))
        response = await self.client.get(
            f"/api/host/minutes/actions.csv?meeting_id={MID}")
        self.assertEqual(response.status, 200)
        self.assertTrue(response.content_type.startswith("text/csv"))
        self.assertEqual(response.headers["X-Kunyu-Export-Rows"], "5")
        self.assertIn("attachment;", response.headers["Content-Disposition"])
        text = await response.text()
        self.assertTrue(text.startswith("\ufeff序号,待办,负责人,截止,状态\r\n"))
        rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
        self.assertEqual(rows[0], ["序号", "待办", "负责人", "截止", "状态"])
        self.assertEqual(rows[1][1], "联调，验收")
        self.assertEqual(rows[1][4], "已完成")
        self.assertEqual(rows[2][1], '报价"复核"')
        self.assertEqual(rows[3][1], "第一行\n第二行")
        self.assertEqual(rows[3][4], "阻塞")
        self.assertEqual(rows[4][1], "中文待办：上线复核")
        self.assertEqual(rows[5][1], "长" * 300)
        # 同一份 CSV 再导入：逐字段等于导出源。
        parsed = minute_actions.parse_actions_csv(text)
        exported = [row for row in json.loads(_doc_row(self.db)["doc_json"])["items"]
                    if row["type"] == "action"]
        self.assertEqual(len(parsed), len(exported))
        for written, read in zip(exported, parsed):
            self.assertEqual(read["text"], written["text"])
            self.assertEqual(read["owner"], written["owner"])
            self.assertEqual(read["due"], written["due_iso"])
            self.assertEqual(read["status"], written["status"])

    async def test_csv_with_no_actions_is_header_only(self):
        _seed_doc(self.db, _doc([_item(IT_D, "上线评审", kind="decision")]))
        response = await self.client.get(
            f"/api/host/minutes/actions.csv?meeting_id={MID}")
        self.assertEqual(response.status, 200)
        rows = list(csv.reader(io.StringIO((await response.text()).lstrip("\ufeff"))))
        self.assertEqual(rows, [["序号", "待办", "负责人", "截止", "状态"]])
        self.assertEqual(response.headers["X-Kunyu-Export-Rows"], "0")

    async def test_missing_meeting_id_is_400_and_unknown_is_404(self):
        for path in ("/api/host/minutes/actions", "/api/host/minutes/actions.csv"):
            response = await self.client.get(path)
            self.assertEqual(response.status, 400)
            response = await self.client.get(f"{path}?meeting_id={MID[:-1]}x")
            self.assertEqual(response.status, 404)

    async def test_old_document_without_actions_json_reads_baseline(self):
        conn = connect(self.db)
        try:
            doc = json.loads(conn.execute(
                "SELECT doc_json FROM minutes_docs WHERE meeting_key=?", (KEY,)
            ).fetchone()["doc_json"])
        finally:
            conn.close()
        self.assertNotIn("actions_json", doc)
        response = await self.client.get(f"/api/host/minutes/actions?meeting_id={MID}")
        payload = await response.json()
        self.assertEqual(response.status, 200)
        actions = payload["data"]["actions"]
        self.assertEqual(len(actions), 2)
        self.assertEqual(actions[0]["owner"], "待确认")
        self.assertEqual(actions[0]["due"], "周三")
        self.assertEqual(actions[0]["status"], "open")


class StorePreservationTest(unittest.TestCase):
    def test_regenerated_doc_keeps_operator_overlay(self):
        with tempfile.TemporaryDirectory(prefix="minutes-actions-") as tmp:
            db = Path(tmp) / "meetings.db"
            root = Path(tmp)
            store = MinutesStore(root, root / KEY, MID, db_path=db)
            store.ensure()
            store.touch_meeting(agenda=[{"title": "项目进展"}])
            items = [_item(IT_A, "联调排期")]
            doc1 = _doc(items, generated="2026-12-15T10:00:05")
            store.save_minutes(doc1)
            store.write_markdown(_markdown(doc1), md_name=f"{KEY}.md")

            minute_actions.patch_action(db, MID, IT_A, None, {"status": "done"},
                                        meeting_key=KEY)
            doc2 = _doc(items, generated="2026-12-15T10:10:00")
            store.save_minutes(doc2)
            saved = store.load_minutes()
            self.assertEqual(saved["generated_at"], "2026-12-15T10:10:00")
            self.assertEqual(saved["actions_json"]["items"][IT_A]["status"], "done")


class SessionScopedActionsApiTest(unittest.IsolatedAsyncioTestCase):
    """#390: `file=` pins read/patch/CSV to one session under a shared meeting_id."""

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "meetings.db"
        self.app = web.Application()
        setup_minutes_actions_routes(self.app, db_path=str(self.db))
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        latest_items = [
            _item(IT_A, "确认由张伟跟进权限"),
            _item("it_latest_only", "最新场待办"),
        ]
        old_items = [
            _item(IT_A, "确认由张伟跟进权限", owner="张伟"),
            _item("it_old_only", "旧场独有待办"),
        ]
        _seed_doc(self.db, _doc(latest_items, generated="2026-12-15T10:00:05"),
                  key=LATEST_KEY, md_name=LATEST_FILE)
        _seed_doc(self.db, _doc(old_items, generated="2026-12-15T08:00:05"),
                  key=OLD_KEY, md_name=OLD_FILE,
                  started="2026-12-15T07:00:00", ended="2026-12-15T08:00:00")
        _seed_doc(self.db, _doc([_item(IT_A, "另一场待办", owner="王五")],
                                generated="2026-12-15T11:00:05"),
                  key=OTHER_KEY, meeting_id=OTHER_MID, md_name=OTHER_FILE)

    async def get(self, **params):
        response = await self.client.get("/api/host/minutes/actions", params=params)
        return response, await response.json()

    async def patch(self, body):
        response = await self.client.patch("/api/host/minutes/actions", json=body)
        return response, await response.json()

    async def test_get_without_file_returns_latest_session(self):
        response, body = await self.get(meeting_id=MID)
        self.assertEqual(response.status, 200, body)
        data = body["data"]
        self.assertEqual(data["meeting_key"], LATEST_KEY)
        self.assertEqual([row["item_id"] for row in data["actions"]],
                         [IT_A, "it_latest_only"])
        self.assertEqual(data["actions"][0]["owner"], "待确认")

    async def test_get_file_returns_named_session(self):
        response, body = await self.get(meeting_id=MID, file=OLD_FILE)
        self.assertEqual(response.status, 200, body)
        data = body["data"]
        self.assertEqual(data["meeting_key"], OLD_KEY)
        self.assertEqual([row["item_id"] for row in data["actions"]],
                         [IT_A, "it_old_only"])
        self.assertEqual(data["actions"][0]["owner"], "张伟")
        latest_response, latest = await self.get(meeting_id=MID, file=LATEST_FILE)
        self.assertEqual(latest_response.status, 200, latest)
        self.assertEqual(latest["data"]["meeting_key"], LATEST_KEY)
        # 显式最新场与不传参数解析到同一份文档。
        self.assertEqual([row["item_id"] for row in latest["data"]["actions"]],
                         [IT_A, "it_latest_only"])

    async def test_patch_without_file_changes_latest_only(self):
        old_before = _doc_row(self.db, OLD_KEY)
        response, body = await self.patch(
            {"meeting_id": MID, "meeting_key": LATEST_KEY, "item_id": IT_A, "status": "done"})
        self.assertEqual(response.status, 200, body)
        self.assertEqual(body["data"]["meeting_key"], LATEST_KEY)
        latest = json.loads(_doc_row(self.db, LATEST_KEY)["doc_json"])
        self.assertEqual(latest["actions_json"]["items"][IT_A]["status"], "done")
        old_after = _doc_row(self.db, OLD_KEY)
        self.assertEqual(old_before["doc_json"], old_after["doc_json"])
        self.assertEqual(old_before["markdown"], old_after["markdown"])
        self.assertNotIn("actions_json", old_after["doc_json"])

    async def test_patch_file_changes_named_session_only(self):
        latest_before = _doc_row(self.db, LATEST_KEY)
        response, body = await self.patch(
            {"meeting_id": MID, "meeting_key": OLD_KEY, "file": OLD_FILE,
             "item_id": IT_A, "status": "done"})
        self.assertEqual(response.status, 200, body)
        self.assertEqual(body["data"]["meeting_key"], OLD_KEY)
        self.assertEqual(body["data"]["item"]["status"], "done")
        old = json.loads(_doc_row(self.db, OLD_KEY)["doc_json"])
        self.assertEqual(old["actions_json"]["items"][IT_A]["status"], "done")
        latest_after = _doc_row(self.db, LATEST_KEY)
        self.assertEqual(latest_before["doc_json"], latest_after["doc_json"])
        self.assertEqual(latest_before["markdown"], latest_after["markdown"])
        self.assertNotIn("actions_json", latest_after["doc_json"])

    async def test_file_must_belong_to_the_named_meeting_id(self):
        response, body = await self.get(meeting_id=OTHER_MID, file=OLD_FILE)
        self.assertEqual(response.status, 404, body)
        self.assertEqual(body["code"], "not_found")
        response, body = await self.get(meeting_id=MID, file=OTHER_FILE)
        self.assertEqual(response.status, 404, body)
        self.assertEqual(body["code"], "not_found")

    async def test_empty_or_unsafe_file_is_400(self):
        for params in ({"meeting_id": MID, "file": ""},
                       {"meeting_id": MID, "file": "  "},
                       {"meeting_id": MID, "file": "../" + OLD_FILE},
                       {"meeting_id": MID, "file": OLD_FILE + ".txt"}):
            response, body = await self.get(**params)
            self.assertEqual(response.status, 400, (params, body))
            self.assertEqual(body["code"], "invalid", (params, body))
        response, body = await self.patch(
            {"meeting_id": MID, "file": "", "item_id": IT_A, "status": "done"})
        self.assertEqual(response.status, 400, body)
        self.assertEqual(body["code"], "invalid")

    async def test_unknown_file_is_404(self):
        for response, body in (await self.get(
                meeting_id=MID, file="20261215-000000-000000.md"),
                await self.patch({"meeting_id": MID,
                                  "meeting_key": "20261215-000000-000000-structured",
                                  "file": "20261215-000000-000000.md",
                                  "item_id": IT_A, "status": "done"})):
            self.assertEqual(response.status, 404, body)
            self.assertEqual(body["code"], "not_found")

    async def test_get_actions_by_meeting_key_exact_and_conflict(self):
        response, body = await self.get(meeting_key=OLD_KEY)
        self.assertEqual(response.status, 200, body)
        self.assertEqual(body["data"]["meeting_key"], OLD_KEY)
        self.assertEqual([row["item_id"] for row in body["data"]["actions"]],
                         [IT_A, "it_old_only"])
        response, body = await self.get(meeting_key=OLD_KEY, meeting_id=OTHER_MID)
        self.assertEqual(response.status, 409, body)
        self.assertEqual(body["code"], "conflict")
        response, body = await self.get(meeting_key="no-such-key")
        self.assertEqual(response.status, 404, body)
        response, body = await self.get(meeting_key="")
        self.assertEqual(response.status, 400, body)
        self.assertEqual(body["code"], "invalid")

    async def test_patch_requires_meeting_key_and_rejects_mismatch(self):
        response, body = await self.patch(
            {"meeting_id": MID, "item_id": IT_A, "status": "done"})
        self.assertEqual(response.status, 400, body)
        self.assertIn("meeting_key", body["message"])
        before_old = _doc_row(self.db, OLD_KEY)
        before_latest = _doc_row(self.db, LATEST_KEY)
        response, body = await self.patch(
            {"meeting_id": OTHER_MID, "meeting_key": OLD_KEY,
             "item_id": IT_A, "status": "done"})
        self.assertEqual(response.status, 409, body)
        self.assertEqual(body["code"], "conflict")
        response, body = await self.patch(
            {"meeting_id": MID, "meeting_key": OLD_KEY, "file": LATEST_FILE,
             "item_id": IT_A, "status": "done"})
        self.assertEqual(response.status, 409, body)
        self.assertEqual(_doc_row(self.db, OLD_KEY)["doc_json"], before_old["doc_json"])
        self.assertEqual(_doc_row(self.db, LATEST_KEY)["doc_json"], before_latest["doc_json"])

    async def test_cross_session_same_item_id_only_touches_target(self):
        response, body = await self.patch(
            {"meeting_key": OLD_KEY, "item_id": IT_A, "status": "done"})
        self.assertEqual(response.status, 200, body)
        self.assertEqual(body["data"]["meeting_key"], OLD_KEY)
        old = json.loads(_doc_row(self.db, OLD_KEY)["doc_json"])
        latest = json.loads(_doc_row(self.db, LATEST_KEY)["doc_json"])
        self.assertEqual(old["actions_json"]["items"][IT_A]["status"], "done")
        self.assertNotIn("actions_json", latest)
        response, body = await self.patch(
            {"meeting_key": LATEST_KEY, "item_id": IT_A, "status": "done"})
        self.assertEqual(response.status, 200, body)
        latest = json.loads(_doc_row(self.db, LATEST_KEY)["doc_json"])
        self.assertEqual(latest["actions_json"]["items"][IT_A]["status"], "done")
    async def test_csv_file_exports_that_session(self):
        response = await self.client.get(
            "/api/host/minutes/actions.csv",
            params={"meeting_id": MID, "file": OLD_FILE})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["X-Kunyu-Export-Rows"], "2")
        rows = list(csv.reader(io.StringIO((await response.text()).lstrip("\ufeff"))))
        self.assertEqual(rows[1][1], "确认由张伟跟进权限")
        self.assertEqual(rows[2][1], "旧场独有待办")
        latest = await self.client.get(
            "/api/host/minutes/actions.csv",
            params={"meeting_id": MID, "file": LATEST_FILE})
        self.assertEqual(latest.status, 200)
        latest_rows = list(csv.reader(
            io.StringIO((await latest.text()).lstrip("\ufeff"))))
        self.assertEqual(latest_rows[1][1], "确认由张伟跟进权限")
        self.assertEqual(latest_rows[2][1], "最新场待办")


class LegacyByteCompatTest(unittest.IsolatedAsyncioTestCase):
    """No `file`: the response bytes equal the pre-#390 origin/main output."""

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "meetings.db"
        self.app = web.Application()
        setup_minutes_actions_routes(self.app, db_path=str(self.db))
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.items = [
            _item(IT_A, "联调排期", due="周三", due_iso="2026-12-17"),
            _item(IT_B, "验收材料，含逗号", owner="李四"),
        ]
        _seed_doc(self.db, _doc(self.items))

    async def test_get_without_file_hashes_like_pre_390(self):
        first = await self.client.get("/api/host/minutes/actions",
                                      params={"meeting_id": MID})
        second = await self.client.get("/api/host/minutes/actions",
                                       params={"meeting_id": MID})
        self.assertEqual(first.status, 200)
        first_body = await first.read()
        self.assertEqual(first_body, await second.read())
        self.assertEqual(hashlib.sha256(first_body).hexdigest(), LEGACY_GET_SHA256)

    async def test_patch_requires_meeting_key_instead_of_legacy_hash(self):
        payload = {"meeting_id": MID, "item_id": IT_A, "status": "done",
                   "owner": "张三"}
        before = _doc_row(self.db)["doc_json"]
        response = await self.client.patch("/api/host/minutes/actions", json=payload)
        self.assertEqual(response.status, 400)
        body = await response.json()
        self.assertEqual(body["code"], "invalid")
        self.assertIn("meeting_key", body["message"])
        self.assertEqual(_doc_row(self.db)["doc_json"], before)
