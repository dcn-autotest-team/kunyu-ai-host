"""大会四件套单元测试：复盘/备份纯函数、三条只读接口、日程预检。

运行：cd /root/kunyu-app && PYTHONPATH=. venv/bin/python -m unittest tests.test_event_recap -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import host.runner as host_runner_module
import event_host
from event_host import recap_routes
from event_host.recap import (
    analyze_schedule,
    build_backup_script,
    build_preflight,
    build_recap,
    load_minutes_source,
)
from event_host.schema import SCHEMA_ID

SAMPLE_PATH = REPO_ROOT / "event_host" / "packs" / "sample_conference.json"


def sample_pack():
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


def mini_pack(agenda=None, **extra):
    pack = {
        "schema": SCHEMA_ID,
        "id": "demo",
        "title": "测试大会",
        "date": "2026-12-05",
        "venue": "测试场地",
        "meeting_id": "demo",
        "start_at_index": 0,
        "opening": "测试开场白。",
        "closing": "测试收尾词。",
        "emergency": "测试应急话术。",
        "agenda": agenda if agenda is not None else [
            {"id": "01", "title": "开场", "minutes": 10, "start_at": "09:00", "status": "pending"},
            {"id": "02", "title": "分享", "minutes": 20, "start_at": "09:10", "status": "pending"},
        ],
    }
    pack.update(extra)
    return pack


class FakeBrain:
    def __init__(self):
        self.state = "discussing"
        self.current = 1
        self.item_started_at = time.time() - 120
        self.agenda = [
            {"title": "开场", "minutes": 10, "start_at": "09:00", "status": "done"},
            {"title": "分享", "minutes": 20, "start_at": "09:10", "status": "active"},
            {"title": "收尾", "minutes": 10, "start_at": "09:30", "status": "pending"},
        ]
        self.host_log = [
            {"t": time.time() - 200, "kind": "opening", "text": "现场主持记录一"},
            {"t": time.time() - 100, "kind": "host", "text": "现场主持记录二"},
        ]
        self.transcript = [
            {"t": time.time() - 180, "text": "现场发言一"},
            {"t": time.time() - 90, "text": "现场发言二"},
        ]

    def status(self):
        return {
            "state": self.state,
            "current": self.current,
            "agenda": [dict(item) for item in self.agenda],
            "item_started_at": self.item_started_at,
            "host_log": list(self.host_log),
            "transcript": list(self.transcript),
            "speaking": False,
        }


class FakeRunner:
    def __init__(self, brain=None):
        self.brain = brain

    def status(self):
        if self.brain is None:
            return {"running": False, "brain": None, "asr_connected": False}
        return {"running": True, "brain": self.brain.status()}


class RecapBuildTest(unittest.TestCase):
    def test_sample_recap_contains_eight_items_and_total_minutes(self):
        text = build_recap(sample_pack())
        self.assertIn("# 2026 神州鲲泰生态大会 · 大会复盘简报", text)
        self.assertIn("总时长：150 分钟", text)
        self.assertIn("| 09:00 | 10 分钟 | 开场与大会致辞", text)
        self.assertIn("大会总结与闭幕", text)
        for item in sample_pack()["agenda"]:
            self.assertIn(item["title"], text)
        self.assertIn("## 主持过程（最近 40 条）", text)
        self.assertIn("## 关键发言（最近 40 条）", text)
        self.assertIn("本简报由小泰自动整理，请人工复核。", text)

    def test_recap_without_live_is_static_skeleton(self):
        text = build_recap(sample_pack(), None)
        self.assertIn("当前：会议尚未开始", text)
        self.assertIn("暂无主持过程记录", text)
        self.assertIn("暂无转写发言记录", text)
        self.assertEqual(text.count("\n|"), 10)  # 表头 + 分隔行 + 8 项

    def test_recap_uses_live_status_and_recent_40_lines(self):
        brain = FakeBrain()
        brain.host_log = [
            {"t": 1700000000 + i, "kind": "host", "text": "日志%02d" % i}
            for i in range(60)
        ]
        brain.transcript = [
            {"t": 1700000000 + i, "text": "发言%02d" % i}
            for i in range(60)
        ]
        live = {"running": True, "brain": brain.status()}
        text = build_recap(mini_pack(), live)
        self.assertIn("当前：第 2 项「分享」", text)
        self.assertIn("已完成：1/3", text)
        self.assertIn("日志20", text)
        self.assertIn("日志59", text)
        self.assertNotIn("日志19", text)
        self.assertIn("发言20", text)
        self.assertNotIn("发言19", text)

    def test_recap_ignores_optional_qa_import_failure(self):
        # 仓库当前没有 event_host.qa，正常生成不应报错
        text = build_recap(sample_pack())
        self.assertIn("大会复盘简报", text)
        self.assertNotIn("问答回顾", text)

    def test_recap_includes_answered_qa_when_module_exists(self):
        qa_module = types.ModuleType("event_host.qa")

        def answered_questions(pack, live=None):
            return [{"q": "平台何时可用？", "a": "2026 年 12 月首批试用。"}]

        qa_module.answered_questions = answered_questions
        with patch.dict(sys.modules, {"event_host.qa": qa_module}):
            text = build_recap(mini_pack())
        self.assertIn("## 问答回顾（已回答）", text)
        self.assertIn("平台何时可用？", text)
        self.assertIn("2026 年 12 月首批试用。", text)

    def test_recap_tolerates_odd_live_values(self):
        text = build_recap(mini_pack(), {"current": "not-a-number", "brain": "bad"})
        self.assertIn("测试大会", text)
        self.assertIn("本简报由小泰自动整理", text)


class BackupBuildTest(unittest.TestCase):
    def test_backup_has_opening_agenda_closing_and_emergency_in_order(self):
        pack = sample_pack()
        text = build_backup_script(pack)
        self.assertIn("# 2026 神州鲲泰生态大会 · 备份台词", text)
        self.assertIn("## 1. 开场白", text)
        self.assertIn(pack["opening"], text)
        self.assertIn("## 2. 开场与大会致辞（10 分钟）", text)
        self.assertIn("## 9. 大会总结与闭幕（10 分钟）", text)
        self.assertIn("## 10. 收尾词", text)
        self.assertIn(pack["closing"], text)
        self.assertIn("## 11. 应急话术", text)
        self.assertIn(pack["emergency"], text)

        numbers = []
        for line in text.splitlines():
            if line.startswith("## "):
                numbers.append(int(line.split(".")[0][3:]))
        self.assertEqual(numbers, list(range(1, 12)))

    def test_backup_includes_every_script_and_cue_but_no_internal_notes(self):
        pack = sample_pack()
        text = build_backup_script(pack)
        for item in pack["agenda"]:
            self.assertIn(item["script"], text)
            self.assertIn(item["cue"], text)
        # notes/goal/done_when 属于内部备注，不能进备份台词
        for item in pack["agenda"]:
            self.assertNotIn(item["notes"], text)
        self.assertNotIn("模拟数据", text)
        self.assertNotIn("完成判据", text)
        self.assertNotIn("done_when", text)

    def test_backup_with_missing_optional_fields(self):
        pack = mini_pack(agenda=[{"id": "01", "title": "空环节", "minutes": 5}])
        pack.pop("opening")
        pack.pop("closing")
        pack.pop("emergency")
        text = build_backup_script(pack)
        self.assertIn("## 1. 开场白", text)
        self.assertIn("（未提供）", text)
        self.assertIn("## 2. 空环节（5 分钟）", text)


class ScheduleAnalysisTest(unittest.TestCase):
    def test_sample_schedule_has_no_conflicts(self):
        schedule = analyze_schedule(sample_pack())
        self.assertEqual(schedule["count"], 8)
        self.assertEqual(schedule["total_minutes"], 150)
        self.assertEqual(schedule["overlap"], [])
        self.assertEqual(schedule["reverse"], [])
        self.assertEqual(schedule["invalid_start"], [])
        self.assertEqual(schedule["missing_start"], [])
        self.assertTrue(schedule["ok"])
        first = schedule["items"][0]
        self.assertEqual(first["planned_start"], "09:00")
        self.assertEqual(first["planned_end"], "09:10")
        last = schedule["items"][-1]
        self.assertEqual(last["planned_start"], "11:20")
        self.assertEqual(last["planned_end"], "11:30")
        self.assertTrue(schedule["start_at_index"]["ok"])

    def test_overlap_is_detected(self):
        pack = mini_pack([
            {"title": "A", "minutes": 10, "start_at": "09:00"},
            {"title": "B", "minutes": 10, "start_at": "09:05"},
        ])
        schedule = analyze_schedule(pack)
        self.assertEqual(len(schedule["overlap"]), 1)
        self.assertEqual(schedule["overlap"][0]["overlap_minutes"], 5)
        self.assertTrue(schedule["items"][1]["overlap"])
        self.assertFalse(schedule["ok"])

    def test_reverse_order_is_detected(self):
        pack = mini_pack([
            {"title": "A", "minutes": 10, "start_at": "09:00"},
            {"title": "B", "minutes": 10, "start_at": "08:50"},
        ])
        schedule = analyze_schedule(pack)
        self.assertEqual(len(schedule["reverse"]), 1)
        self.assertTrue(schedule["items"][1]["reverse"])
        self.assertFalse(schedule["ok"])

    def test_invalid_and_missing_start_at_are_reported(self):
        pack = mini_pack([
            {"title": "A", "minutes": 10, "start_at": "09:00"},
            {"title": "B", "minutes": 10, "start_at": "9:0"},
            {"title": "C", "minutes": 10},
            {"title": "D", "minutes": 10, "start_at": "25:00"},
        ])
        schedule = analyze_schedule(pack)
        self.assertEqual(len(schedule["invalid_start"]), 2)
        self.assertEqual(len(schedule["missing_start"]), 1)
        self.assertFalse(schedule["ok"])
        self.assertEqual(schedule["items"][1]["planned_start"], None)

    def test_start_at_index_range(self):
        pack = mini_pack()
        pack["start_at_index"] = 9
        self.assertFalse(analyze_schedule(pack)["start_at_index"]["ok"])
        pack["start_at_index"] = -1
        self.assertFalse(analyze_schedule(pack)["start_at_index"]["ok"])
        pack["start_at_index"] = True
        self.assertFalse(analyze_schedule(pack)["start_at_index"]["ok"])
        pack["start_at_index"] = "1"
        self.assertTrue(analyze_schedule(pack)["start_at_index"]["ok"])

    def test_gap_is_informational_not_error(self):
        pack = mini_pack([
            {"title": "A", "minutes": 10, "start_at": "09:00"},
            {"title": "B", "minutes": 10, "start_at": "09:20"},
        ])
        schedule = analyze_schedule(pack)
        self.assertEqual(len(schedule["gaps"]), 1)
        self.assertEqual(schedule["gaps"][0]["gap_minutes"], 10)
        self.assertTrue(schedule["ok"])


class PreflightSummaryTest(unittest.TestCase):
    def test_build_preflight_contains_health_agenda_and_kb(self):
        health = {
            "ok": True,
            "checks": [
                {"name": "host", "ok": True, "ms": 4, "detail": "HTTP 200"},
                {"name": "render", "ok": True, "ms": 10, "detail": "HTTP 200"},
                {"name": "tts", "ok": True, "ms": 8, "detail": "HTTP 200"},
                {"name": "asr", "ok": True, "ms": 5, "detail": "HTTP 200"},
                {"name": "llm", "ok": True, "ms": 12, "detail": "HTTP 200"},
            ],
        }
        kb = {"code": 0, "data": {"ready": True, "docs": [{"name": "a.pdf"}], "chunk_count": 3}}
        data = build_preflight(sample_pack(), health=health, kb=kb)
        self.assertTrue(data["ok"])
        self.assertEqual(data["agenda"]["count"], 8)
        self.assertEqual(data["agenda"]["total_minutes"], 150)
        self.assertEqual(data["kb"]["docs_count"], 1)
        self.assertEqual(data["kb"]["chunk_count"], 3)
        ids = {check["id"] for check in data["checks"]}
        self.assertIn("health_host", ids)
        self.assertIn("health_llm", ids)
        self.assertIn("schedule", ids)
        self.assertIn("kb", ids)

    def test_kb_docs_project_only_typed_metadata_and_preserve_legacy_names(self):
        current = {"doc_id": "doc-a", "title": "手册", "filename": "guide.md",
                   "status": "ready", "chunks": 2, "chars": 140}
        docs = [{**current, "sha256": "PRIVATE_SHA", "raw": "PRIVATE_TEXT",
                 "error": "PRIVATE_ERROR", "path": "PRIVATE_PATH"},
                {"name": "old.pdf"}, {"file": r"C:\PRIVATE_DIR\notes.md"}, "legacy.md",
                {"title": "/PRIVATE_DIR/讲义.docx"}, "{'error': 'PRIVATE_BODY'}", "[2026]会议.md",
                {"filename": "fail.md", "status": "failed", "error": "PRIVATE_FAILURE",
                 "title": {"secret": "PRIVATE_TITLE"}, "chunks": True, "chars": -1}]
        for raw in ({"ready": True, "docs": docs},
                    {"code": "0", "data": {"ready": True, "docs": docs}}):
            with self.subTest(wrapped="data" in raw):
                kb = build_preflight(mini_pack(), kb=raw)["kb"]
                self.assertEqual(kb["docs"], [current, {"filename": "old.pdf"},
                                 {"filename": "notes.md"}, {"filename": "legacy.md"},
                                 {"title": "讲义.docx"}, {}, {"filename": "[2026]会议.md"},
                                 {"filename": "fail.md", "status": "failed"}])
                self.assertEqual(kb["docs_count"], len(docs))
                self.assertNotIn("PRIVATE", json.dumps(kb))
        self.assertIn("sha256", docs[0])  # never mutate the provider's status

    def test_kb_empty_building_unknown_and_wrong_meeting_are_not_ready(self):
        def summary(payload):
            return build_preflight(mini_pack(), kb=payload)["kb"]

        empty = summary({"meeting_id": "demo", "ready": False, "docs": []})
        self.assertTrue(empty["available"])
        self.assertFalse(empty["ready"] or empty["building"])
        self.assertEqual(empty["docs"], [])
        building = summary({"building": True, "ready": False, "docs": [{"title": "索引中"}]})
        self.assertTrue(building["building"])
        self.assertFalse(building["ok"])
        self.assertEqual(building["docs"], [{"title": "索引中"}])
        for attrs in ({"failed": True}, {"error": "PRIVATE"}, {"chunk_count": 0},
                      {"has_text": False}, {"docs": []}):
            result = summary({"ready": True, "docs": ["测试.md"], **attrs})
            self.assertFalse(result["ok"] or result["ready"])
            self.assertNotIn("PRIVATE", json.dumps(result))
        private = {"meeting_id": "other", "ready": True, "docs": [{"filename": "PRIVATE.pdf"}]}
        for payload in (None, {}, private, {"code": 0, "data": private},
                        {"code": 403, "data": private}, {"code": 0, "data": "PRIVATE"},
                        {"available": False, "detail": "PRIVATE_BODY"},
                        {"ready": "false", "docs": ["PRIVATE"]},
                        {"ready": True, "shared": True, "docs": ["PRIVATE"]}):
            with self.subTest(payload=payload):
                kb = summary(payload)
                self.assertFalse(kb["available"] or kb["ready"] or kb["ok"])
                self.assertEqual((kb["meeting_id"], kb["docs_count"], kb["docs"]), ("demo", 0, []))
                self.assertNotIn("PRIVATE", json.dumps(kb))

    def test_kb_document_cap_and_count_only_providers(self):
        raw = {"ready": True, "docs": [{"filename": f"{i}.md"} for i in range(53)]}
        kb = build_preflight(mini_pack(), kb=raw)["kb"]
        self.assertEqual(kb["docs_count"], 53)
        self.assertEqual(kb["docs"], raw["docs"][:50])
        meta = build_preflight(mini_pack(), kb={"ready": False, "doc_count": 6})["kb"]
        self.assertEqual((meta["docs_count"], meta["docs"]), (6, []))

    def test_build_preflight_flags_schedule_conflict(self):
        pack = mini_pack([
            {"title": "A", "minutes": 10, "start_at": "09:00"},
            {"title": "B", "minutes": 10, "start_at": "09:05"},
        ])
        data = build_preflight(pack, health={"checks": []}, kb={"ready": False})
        self.assertFalse(data["agenda"]["ok"])
        self.assertFalse(data["ok"])
        schedule_check = [c for c in data["checks"] if c["id"] == "schedule"][0]
        self.assertEqual(schedule_check["level"], "fail")
        self.assertIn("重叠", schedule_check["detail"])


class RecapRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_pack_dir = os.environ.get("EVENT_PACK_DIR")
        os.environ["EVENT_PACK_DIR"] = os.path.join(self.tmp.name, "events")
        self._old_runner = host_runner_module.runner
        host_runner_module.runner = FakeRunner(None)

        self.pack = sample_pack()
        from event_host import store
        store.save_pack(self.pack)

        self.app = web.Application()
        recap_routes.setup_recap_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        host_runner_module.runner = self._old_runner
        if self._old_pack_dir is None:
            os.environ.pop("EVENT_PACK_DIR", None)
        else:
            os.environ["EVENT_PACK_DIR"] = self._old_pack_dir
        self.tmp.cleanup()

    async def _get(self, path, **params):
        response = await self.client.get(path, params=params or None)
        return response

    async def test_recap_returns_markdown(self):
        response = await self._get("/api/event/recap", pack=self.pack["id"])
        self.assertEqual(response.status, 200)
        self.assertIn("text/markdown", response.headers.get("Content-Type", ""))
        text = await response.text()
        self.assertIn("# 2026 神州鲲泰生态大会 · 大会复盘简报", text)
        self.assertIn("总时长：150 分钟", text)
        self.assertIn("本简报由小泰自动整理，请人工复核。", text)

    async def test_recap_without_live_still_returns_skeleton(self):
        host_runner_module.runner = None
        response = await self._get("/api/event/recap", pack=self.pack["id"])
        self.assertEqual(response.status, 200)
        text = await response.text()
        self.assertIn("会议尚未开始", text)
        self.assertIn("暂无主持过程记录", text)

    async def test_recap_with_live_history(self):
        host_runner_module.runner = FakeRunner(FakeBrain())
        response = await self._get("/api/event/recap", pack=self.pack["id"])
        self.assertEqual(response.status, 200)
        text = await response.text()
        self.assertIn("现场主持记录二", text)
        self.assertIn("现场发言二", text)

    async def test_recap_unknown_pack_returns_404(self):
        response = await self._get("/api/event/recap", pack="missing-pack")
        self.assertEqual(response.status, 404)
        body = await response.json()
        self.assertEqual(body["code"], "not_found")

    async def test_recap_missing_pack_param_returns_400(self):
        response = await self._get("/api/event/recap")
        self.assertEqual(response.status, 400)
        body = await response.json()
        self.assertEqual(body["code"], "invalid")

    async def test_backup_returns_markdown_with_opening_and_closing(self):
        response = await self._get("/api/event/backup", pack=self.pack["id"])
        self.assertEqual(response.status, 200)
        self.assertIn("text/markdown", response.headers.get("Content-Type", ""))
        text = await response.text()
        self.assertIn("## 1. 开场白", text)
        self.assertIn("## 10. 收尾词", text)
        self.assertIn(self.pack["closing"], text)

    async def test_preflight_returns_summary_without_network(self):
        health = {
            "ok": True,
            "checks": [
                {"name": "host", "ok": True, "ms": 4, "detail": "HTTP 200"},
                {"name": "render", "ok": True, "ms": 9, "detail": "HTTP 200"},
                {"name": "tts", "ok": True, "ms": 7, "detail": "HTTP 200"},
                {"name": "asr", "ok": True, "ms": 6, "detail": "HTTP 200"},
                {"name": "llm", "ok": True, "ms": 11, "detail": "HTTP 200"},
            ],
        }
        kb = {"code": 0, "data": {"ready": True, "docs": [{"name": "a.pdf"}], "chunk_count": 5}}
        with patch.object(recap_routes.control, "health", AsyncMock(return_value=health)), \
                patch.object(recap_routes, "_fetch_kb_status", AsyncMock(return_value=kb)):
            response = await self._get("/api/event/preflight", pack=self.pack["id"])
        self.assertEqual(response.status, 200)
        body = await response.json()
        self.assertEqual(body["code"], 0)
        data = body["data"]
        self.assertTrue(data["ok"])
        self.assertEqual(data["agenda"]["count"], 8)
        self.assertEqual(data["agenda"]["total_minutes"], 150)
        self.assertTrue(data["kb"]["ready"])
        self.assertEqual(data["kb"]["docs_count"], 1)
        self.assertEqual(len([c for c in data["checks"] if c["id"].startswith("health_")]), 5)

    async def test_preflight_projects_the_same_meeting_status_over_http(self):
        from host.kb.local_pack import LocalPackProvider
        from server import kb_routes

        root = Path(self.tmp.name)
        provider = LocalPackProvider(root=root / "kb", db_path=root / "kb.db", enable_brief=False)
        doc = root / "会前手册.md"
        doc.write_text("# 会务\n这是测试资料，禁止出现在预检结果中。", encoding="utf-8")
        meeting = self.pack["meeting_id"]
        provider.build(meeting, [str(doc)], manual="合成资料卡正文")
        status_app = web.Application()
        status_app.router.add_get("/api/kb/status", kb_routes.status)
        async with TestClient(TestServer(status_app)) as client:
            url = str(client.make_url("/api/kb/status"))
            with patch.object(kb_routes, "_provider", return_value=provider), \
                    patch.object(recap_routes, "kb_status_url", return_value=url), \
                    patch.object(recap_routes.control, "health", AsyncMock(return_value={"checks": []})):
                status = await client.get("/api/kb/status", params={"meeting_id": meeting})
                docs = (await status.json())["data"]["docs"]
                fields = {"doc_id", "title", "filename", "status", "chunks", "chars"}
                expected = [{key: doc[key] for key in fields} for doc in docs]
                self.assertEqual(len(expected), 2)
                for _ in range(2):
                    resp = await self._get("/api/event/preflight", pack=self.pack["id"])
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers["Cache-Control"], "no-store")
                    kb = (await resp.json())["data"]["kb"]
                    self.assertEqual(kb["meeting_id"], meeting)
                    self.assertEqual(kb["docs_count"], 2)
                    self.assertEqual(kb["docs"], expected)

    async def test_preflight_unknown_pack_returns_404(self):
        response = await self._get("/api/event/preflight", pack="missing-pack")
        self.assertEqual(response.status, 404)

    async def test_store_failure_returns_400_not_500(self):
        with patch.object(recap_routes.store, "load_pack", side_effect=RuntimeError("boom")):
            response = await self._get("/api/event/recap", pack=self.pack["id"])
        self.assertEqual(response.status, 400)
        body = await response.json()
        self.assertEqual(body["code"], "invalid")


if __name__ == "__main__":
    unittest.main()


class MinutesSourceTest(unittest.TestCase):
    """#237：复盘要么只读地读纪要库，要么老实说没有，不许把开过的会写成“尚未开始”。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "meetings.db"
        from host.minutes import store as minutes_store
        minutes_store.init_db(self.db)
        import sqlite3
        conn = sqlite3.connect(self.db)
        conn.execute(
            "INSERT INTO meetings (meeting_key, meeting_id, title, status, started_at, "
            "ended_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            ("mk-1", "mid-1", "生态大会", "closed",
             "2026-12-05T09:30:00", "2026-12-05T11:30:00", "2026-12-05T11:31:00"))
        conn.execute(
            "INSERT INTO minutes_docs (meeting_key, markdown, md_name, generated_at) "
            "VALUES (?,?,?,?)",
            ("mk-1", "# 生态大会纪要\n\n## 结论\n- 联调验收定在周三", "20261205.md",
             "2026-12-05T11:30:00"))
        conn.execute(
            "INSERT INTO minutes_turns (meeting_key, seq, turn_id, t, text, agenda_index, "
            "agenda_title) VALUES (?,?,?,?,?,?,?)",
            ("mk-1", 0, "turn-1", 20.0, "联调验收定在周三，负责人是谁？", 0, "项目进展"))
        conn.execute(
            "INSERT INTO minutes_turns (meeting_key, seq, turn_id, t, text, agenda_index, "
            "agenda_title) VALUES (?,?,?,?,?,?,?)",
            ("mk-1", 1, "turn-2", 42.0, "负责人是张工。", 0, "项目进展"))
        conn.execute(
            "INSERT INTO minutes_items (meeting_key, item_id, type, text, owner, due, "
            "due_iso, due_unparsed, agenda_index, evidence_json, raw_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("mk-1", "i-1", "decision", "联调验收定在周三", "张工", "周三", "", 0, 0,
             "[]", "{}"))
        conn.commit()
        conn.close()

    def test_loads_markdown_turns_and_items_read_only(self):
        before = self.db.stat().st_mtime_ns
        source = load_minutes_source("mid-1", self.db)
        self.assertTrue(source["available"], source)
        self.assertEqual(source["meeting"]["meeting_id"], "mid-1")
        self.assertIn("联调验收定在周三", source["markdown"])
        self.assertEqual(len(source["turns"]), 2)
        self.assertEqual(self.db.stat().st_mtime_ns, before, "读纪要库不能写盘")
        # 序号小的在前：复盘按时间正序展示
        self.assertIn("负责人是谁", source["turns"][0]["text"])

    def test_unknown_meeting_is_unavailable(self):
        self.assertFalse(load_minutes_source("no-such-id", self.db)["available"])

    def test_missing_db_is_unavailable(self):
        self.assertFalse(load_minutes_source("mid-1", self.db.parent / "absent.db")["available"])

    def test_build_recap_uses_minutes_instead_of_not_started(self):
        source = load_minutes_source("mid-1", self.db)
        text = build_recap(sample_pack(), {}, source)
        self.assertIn("会议已结束（纪要已生成）", text)
        self.assertNotIn("会议尚未开始", text)
        self.assertIn("## 纪要要点（来自纪要库）", text)
        self.assertIn("[结论] 联调验收定在周三（负责人 张工，截止 周三）", text)
        self.assertIn("联调验收定在周三，负责人是谁？", text)   # 转写来自纪要库
        self.assertNotIn("纪要库里本场也没有转写记录", text)

    def test_build_recap_without_minutes_keeps_skeleton(self):
        text = build_recap(sample_pack(), {})
        self.assertIn("会议尚未开始", text)
