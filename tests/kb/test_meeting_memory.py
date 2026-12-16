"""#332 meeting memory: close-time ingest, two-way recall, soft delete, switch.

Run:
    python -m unittest tests.kb.test_meeting_memory -v
"""
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from host.kb.answer import answer_with_kb
from host.kb.local_pack import LocalPackProvider
from host.kb.relevance import retrieve_evidence
from host.kb import memory as kb_memory
from host.minutes.store import close_meeting, connect, init_db, touch_meeting

MID = "client-a"


def _item(item_id, item_type, text, owner="待确认", status="open", quote=""):
    return {
        "id": item_id,
        "type": item_type,
        "text": text,
        "owner": owner,
        "status": status,
        "evidence": [{"turn_id": "t1", "t": 1.0, "quote": quote or text}],
    }


def seed_run(db, key, meeting_id=MID, title="周会", started="2026-12-14T10:00:00",
             ended="2026-12-14T11:00:00", items=None, qa=None):
    init_db(db)
    touch_meeting(key, meeting_id=meeting_id, status="live", started_at=started,
                  db_path=db)
    conn = connect(db)
    try:
        conn.execute(
            "UPDATE meetings SET status='closed', ended_at=?, title=?, started_at=? "
            "WHERE meeting_key=?", (ended, title, started, key))
        doc = {
            "version": 1,
            "meeting_id": meeting_id,
            "generated_at": ended,
            "meeting": {"closed_at": ended},
            "items": items or [],
        }
        conn.execute(
            "INSERT INTO minutes_docs (meeting_key, doc_json, markdown, md_name, generated_at) "
            "VALUES (?,?,?,?,?) ON CONFLICT(meeting_key) DO UPDATE SET doc_json=excluded.doc_json",
            (key, json.dumps(doc, ensure_ascii=False), "# 纪要", "minutes.md", ended))
        for qa_row in qa or []:
            conn.execute(
                "INSERT INTO kb_queries (meeting_id, ts, query, top_k, latency_ms, refused, "
                "record_json) VALUES (?,?,?,?,?,?,?)",
                (meeting_id, qa_row["ts"], qa_row["question"], 4, 10,
                 1 if qa_row.get("refused") else 0,
                 json.dumps(qa_row, ensure_ascii=False)))
    finally:
        conn.close()


class MeetingMemoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="kb-memory-")
        self.root = Path(self.tmp.name)
        self.db = self.root / "meetings.db"
        self.p = LocalPackProvider(root=self.root / "kb", enable_brief=False, db_path=self.db)
        init_db(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def _ingest(self, key, **kwargs):
        args = {"items": [
            _item("it1", "decision", "确定采用方案 B，十二月二十八日上线。", quote="我们确定采用方案 B"),
            _item("it2", "action", "张工负责准备评审材料。", owner="张工"),
            _item("it3", "risk", "接口联调可能延期两天。"),
            _item("it4", "open_question", "是否追加一次彩排还未确认。"),
            _item("it5", "decision", "备选方案 A 与方案 B 冲突。", status="disputed"),
        ]}
        args.update(kwargs)
        seed_run(self.db, key, **args)
        return self.p.build(MID, [], source="memory", meeting_key=key)

    def test_close_ingest_writes_confirmed_items_only(self):
        result = self._ingest("run-1")
        self.assertEqual(result["written"], 4, result)
        rows = kb_memory.list_memories(MID, True, 50, self.db)
        self.assertEqual(sorted(r["kind"] for r in rows),
                         ["conclusion", "risk", "todo", "unconfirmed"])
        for row in rows:
            self.assertEqual(row["meeting_id"], MID)
            self.assertEqual(row["created_at"], "2026-12-14T11:00:00")
            self.assertLessEqual(len(row["text"]), 500)
            self.assertTrue(row["source_quote"])
        todo_row = next(r for r in rows if r["kind"] == "todo")
        self.assertEqual(todo_row["owner"], "张工")
        self.assertNotIn("方案 A 与方案 B 冲突", json.dumps(rows, ensure_ascii=False))
        conn = sqlite3.connect(self.db)
        try:
            ing = conn.execute("SELECT * FROM kb_memory_ingests WHERE meeting_key='run-1'").fetchone()
        finally:
            conn.close()
        self.assertIsNotNone(ing)
        self.assertEqual(ing[4], 4)  # entry_count

    def test_verified_qa_only(self):
        qa = [
            {"ts": "2026-12-14T10:10:00", "question": "上线日期是哪天？",
             "answer": "十二月二十八日。", "verified": True, "refused": False,
             "citations": [{"title": "排期", "section": "上线"}]},
            {"ts": "2026-12-14T10:20:00", "question": "预算是多少？",
             "answer": "资料里没有提到。", "verified": False, "refused": True},
            {"ts": "2026-12-14T10:30:00", "question": "草稿问题",
             "answer": "草稿答复", "verified": False, "refused": False},
        ]
        result = self._ingest("run-qa", qa=qa, items=[])
        self.assertEqual(result["qa_count"], 1, result)
        rows = kb_memory.list_memories(MID, True, 50, self.db)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "qa")
        self.assertTrue(rows[0]["question"].startswith("上线日期是哪天"))
        self.assertEqual(rows[0]["answer"], "十二月二十八日。")
        self.assertEqual(rows[0]["cited_docs"][0]["title"], "排期")

    def test_limits_truncate_to_30_entries_and_500_chars(self):
        items = [_item("it-long", "action", "长" * 501)]
        items += [_item(f"it{i}", "action", f"待办事项 {i}") for i in range(30)]
        seed_run(self.db, "run-limit", items=items)
        result = self.p.build(MID, [], source="memory", meeting_key="run-limit")
        self.assertEqual(result["written"], 30, result)
        self.assertGreaterEqual(result["truncated_entries"], 1, result)
        self.assertGreaterEqual(result["truncated_chars"], 1, result)
        rows = kb_memory.list_memories(MID, True, 50, self.db)
        self.assertEqual(len(rows), 30)
        longest = max((r for r in rows), key=lambda r: len(r["text"]))
        self.assertLessEqual(len(longest["text"]), 500)
        self.assertTrue(longest["text"].endswith("…"))

    def test_second_meeting_recall_hits_first_conclusion_with_citation(self):
        self._ingest("run-1")
        # Pack route: this client has no uploaded pack at all.
        pack_hits = self.p._score(MID, "上次定了什么", 4, 600, None, sources=("pack",))
        self.assertEqual(pack_hits, [])
        mem_hits = self.p._score(MID, "上次定了什么", 2, 600, None, sources=("memory",))
        self.assertEqual(mem_hits, [])
        # BM25 cannot bridge 上次/定了 → 上周确定; the recap route does.
        evidence = retrieve_evidence(self.p, MID, "上次定了什么")
        self.assertTrue(evidence, "memory recap route returned no evidence")
        first = evidence[0]
        self.assertEqual(first.source, "memory")
        self.assertIn("会议记忆", first.title)
        self.assertIn("2026-12-14", first.title)
        self.assertIn("确定采用方案 B", first.text)
        self.assertIn("原句", first.text)
        result = answer_with_kb(self.p, MID, "上次定了什么", llm=False)
        self.assertIn("确定采用方案 B", result.text)
        citation = result.citations[0]
        self.assertEqual(citation["source"], "memory")
        self.assertIn("会议记忆", citation["title"])
        self.assertIn("确定采用方案 B", citation["text"])
        self.assertEqual(citation["meeting_key"], "run-1")

    def test_soft_delete_hides_both_routes_and_restore_brings_it_back(self):
        self._ingest("run-1")
        rows = kb_memory.list_memories(MID, True, 50, self.db)
        target = rows[0]["id"]
        one = self.p.memory_delete(memory_id=target)
        self.assertTrue(one["changed"], one)
        partial = retrieve_evidence(self.p, MID, "上次定了什么")
        self.assertTrue(partial)
        self.assertNotIn(target, [h.memory_id for h in partial])
        result = self.p.memory_delete(meeting_id=MID)
        self.assertTrue(result["changed"], result)
        self.assertEqual(self.p._score(MID, "上次定了什么", 2, 600, None,
                                        sources=("memory",)), [])
        self.assertEqual(self.p._score(MID, "方案 B", 2, 600, None,
                                        sources=("memory",)), [])
        self.assertEqual(self.p._score(MID, "上次定了什么", 4, 600, None,
                                        sources=("pack",)), [])
        self.assertEqual(retrieve_evidence(self.p, MID, "上次定了什么"), [])
        listed = kb_memory.list_memories(MID, True, 50, self.db)
        deleted = next(r for r in listed if r["id"] == target)
        self.assertFalse(deleted["active"])
        self.assertIsNotNone(deleted["deleted_at"])
        restored = self.p.memory_restore(meeting_id=MID)
        self.assertTrue(restored["changed"], restored)
        self.assertTrue(retrieve_evidence(self.p, MID, "上次定了什么"))
        self.assertTrue(kb_memory.get_memory(target, self.db)["active"])

    def test_switch_off_stops_writes_and_recall_but_keeps_rows(self):
        self._ingest("run-1")
        before = kb_memory.counts(MID, self.db)
        self.assertEqual(before["active"], 4, before)
        with mock.patch.dict(os.environ, {"KB_MEMORY_INGEST": "0"}):
            # 同一 meeting_id 的第二场需要不同的 started_at（#511 按秒判重）。
            seed_run(self.db, "run-2", started="2026-12-14T11:00:00",
                     items=[_item("it9", "decision", "第二场的新结论")])
            result = self.p.build(MID, [], source="memory", meeting_key="run-2")
            self.assertEqual(result.get("skipped"), "disabled", result)
            self.assertEqual(kb_memory.counts(MID, self.db)["active"], 4)
            self.assertEqual(self.p._score(MID, "上次定了什么", 2, 600, None,
                                            sources=("memory",)), [])
            self.assertEqual(retrieve_evidence(self.p, MID, "上次定了什么"), [])
            self.assertEqual(self.p.status(MID)["memory_enabled"], False)
        after = kb_memory.counts(MID, self.db)
        self.assertEqual(after["active"], 4, "switch must not delete history")

    def test_switch_off_keeps_pack_route(self):
        doc = self.root / "pack.md"
        doc.write_text("# 排期\n\n评审时间定在十二月二十八日上午。\n", encoding="utf-8")
        self.p.build(MID, [str(doc)])
        self._ingest("run-1")
        with mock.patch.dict(os.environ, {"KB_MEMORY_INGEST": "0"}):
            hits = self.p.retrieve(MID, "评审时间", top_k=3)
        self.assertTrue(hits)
        self.assertTrue(all(h.source == "pack" for h in hits))

    def test_cross_project_isolation(self):
        self._ingest("run-1")
        seed_run(self.db, "run-b", meeting_id="client-b",
                 items=[_item("it1", "decision", "客户 B 采用方案 C。")])
        self.p.build("client-b", [], source="memory", meeting_key="run-b")
        b_hits = retrieve_evidence(self.p, "client-b", "上次定了什么")
        self.assertTrue(b_hits)
        self.assertNotIn("方案 B", b_hits[0].text)
        a_hits = retrieve_evidence(self.p, MID, "上次定了什么")
        self.assertIn("方案 B", a_hits[0].text)

    def test_pack_rebuild_preserves_memory_partition(self):
        self._ingest("run-1")
        doc = self.root / "pack.md"
        doc.write_text("# 排期\n\n评审时间定在十二月二十八日上午。\n", encoding="utf-8")
        self.p.build(MID, [str(doc)])
        self.assertTrue(retrieve_evidence(self.p, MID, "上次定了什么"))
        self.p.build(MID, [str(doc)])
        self.assertTrue(retrieve_evidence(self.p, MID, "上次定了什么"))

    def test_ingest_idempotent(self):
        self._ingest("run-1")
        self._ingest("run-1")
        self.assertEqual(kb_memory.counts(MID, self.db)["active"], 4)
        conn = sqlite3.connect(self.db)
        try:
            n = conn.execute("SELECT COUNT(*) FROM kb_memory_ingests").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(n, 1)

    def test_pack_build_does_not_deadlock_on_pending_memory(self):
        seed_run(self.db, "run-deadlock", items=[_item("it1", "decision", "构建后仍可沉淀")])
        doc = self.root / "pack2.md"
        doc.write_text("# 排期\n\n评审在周三。\n", encoding="utf-8")
        status = self.p.build(MID, [str(doc)])
        self.assertTrue(status["ready"], status)
        ingested = self.p.build(MID, [], source="memory", meeting_key="run-deadlock")
        self.assertTrue(ingested["ok"], ingested)
        self.assertTrue(retrieve_evidence(self.p, MID, "上次定了什么"))

    def test_status_hook_ingests_closed_run(self):
        seed_run(self.db, "run-hook", items=[_item("it1", "decision", "钩子写入的结论")])
        status = self.p.status(MID)
        self.assertEqual(status["memory_active"], 1, status)
        self.assertTrue(retrieve_evidence(self.p, MID, "上次定了什么"))

    def test_old_chunks_schema_migrates_additively(self):
        old = self.root / "old.db"
        conn = sqlite3.connect(old)
        try:
            conn.executescript("""
                CREATE TABLE kb_chunks (meeting_id TEXT NOT NULL, idx INTEGER NOT NULL,
                    chunk_id TEXT NOT NULL, doc_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '', section TEXT NOT NULL DEFAULT '',
                    page INTEGER NOT NULL DEFAULT 0, text TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (meeting_id, idx), UNIQUE (meeting_id, chunk_id));
                INSERT INTO kb_chunks (meeting_id, idx, chunk_id, doc_id, title, section, page, text)
                    VALUES ('old-m', 0, 'c0', 'd1', '旧资料', '', 0, '旧资料仍可检索');
            """)
            conn.commit()
        finally:
            conn.close()
        p = LocalPackProvider(root=self.root / "old-kb", enable_brief=False, db_path=old)
        p.status("old-m")  # triggers the additive migration
        conn = sqlite3.connect(old)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(kb_chunks)")}
        finally:
            conn.close()
        self.assertIn("source", cols)
        self.assertIn("meeting_key", cols)
        conn = sqlite3.connect(old)
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS kb_packs (meeting_id TEXT PRIMARY KEY, status TEXT)")
            conn.execute("INSERT OR REPLACE INTO kb_packs (meeting_id, status) VALUES ('old-m','ready')")
            conn.commit()
        finally:
            conn.close()
        self.assertTrue(p._score("old-m", "旧资料", 2, 600, None, sources=("pack",)))
