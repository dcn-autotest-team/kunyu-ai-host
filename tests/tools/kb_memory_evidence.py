#!/usr/bin/env python3
"""Reproducible local evidence for #332 meeting memory (no 150 / no 8010 / no OpenViking).

Prints the actual rows and retrieval results for:
  A. one closed meeting -> memory rows (DB query output)
  B. second meeting asks 上次定了什么 -> hits the first conclusion + citation
  C. soft delete -> no hits on either recall route, row stays restorable
  D. KB_MEMORY_INGEST=0 -> no new rows, history kept, memory recall gone
  E. limits: 31 entries / 501 chars -> 30 stored, truncation counted

Run:
    python tests/tools/kb_memory_evidence.py
"""
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from unittest import mock
from host.kb import memory as kb_memory
from host.kb.answer import answer_with_kb
from host.kb.local_pack import LocalPackProvider
from host.kb.relevance import retrieve_evidence
from host.minutes.store import close_meeting, connect, init_db, touch_meeting

MID = "evidence-client"


def item(item_id, kind, text, owner="待确认", status="open", quote=""):
    return {"id": item_id, "type": kind, "text": text, "owner": owner,
            "status": status,
            "evidence": [{"turn_id": "t1", "t": 1.0, "quote": quote or text}]}


def seed(db, key, items, qa=(), mid=MID, title="季度评审会",
         started="2026-12-14T10:00:00", ended="2026-12-14T11:00:00"):
    init_db(db)
    touch_meeting(key, meeting_id=mid, status="live", started_at=started, db_path=db)
    close_meeting(key, ended_at=ended, title=title, db_path=db)
    conn = connect(db)
    try:
        doc = {"version": 1, "meeting_id": mid, "generated_at": ended,
               "meeting": {"closed_at": ended}, "items": items}
        conn.execute(
            "INSERT INTO minutes_docs (meeting_key, doc_json, markdown, md_name, generated_at) "
            "VALUES (?,?,?,?,?)",
            (key, json.dumps(doc, ensure_ascii=False), "# 纪要", "minutes.md", ended))
        for row in qa:
            conn.execute(
                "INSERT INTO kb_queries (meeting_id, ts, query, top_k, latency_ms, refused, "
                "record_json) VALUES (?,?,?,?,?,?,?)",
                (mid, row["ts"], row["question"], 4, 5, 0,
                 json.dumps(row, ensure_ascii=False)))
    finally:
        conn.close()


def dump(conn, sql):
    rows = conn.execute(sql).fetchall()
    for row in rows:
        print("  " + " | ".join("" if v is None else str(v) for v in row))
    return rows


def main():
    tmp = tempfile.TemporaryDirectory(prefix="kb-memory-evidence-")
    root = Path(tmp.name)
    db = root / "meetings.db"
    init_db(db)
    provider = LocalPackProvider(root=root / "kb", enable_brief=False, db_path=db)
    failures = []

    print("== A. 关闭一场会 -> 会议记忆落库 ==")
    seed(db, "run-20261214", [
        item("i1", "decision", "确定采用方案 B，十二月二十八日上线。", quote="我们确定采用方案 B"),
        item("i2", "action", "张工负责准备评审材料。", owner="张工"),
        item("i3", "risk", "接口联调可能延期两天。"),
        item("i4", "open_question", "是否追加一次彩排还未确认。"),
        item("i5", "decision", "方案 A 与方案 B 的取舍仍有冲突。", status="disputed"),
    ], qa=[{"ts": "2026-12-14T10:20:00", "question": "上线日期是哪天？",
            "answer": "十二月二十八日。", "verified": True, "refused": False,
            "citations": [{"title": "排期", "section": "上线"}]}])
    # This is the call brain.status() makes after write_minutes(); close hook.
    print("  brain.status() equivalent -> provider.status(%r)" % MID)
    status = provider.status(MID)
    print("  status: memory_active=%s memory_deleted=%s memory_enabled=%s" % (
        status["memory_active"], status["memory_deleted"], status["memory_enabled"]))
    conn = sqlite3.connect(db)
    rows = dump(conn, "SELECT meeting_key, kind, owner, substr(text,1,60), deleted_at "
                      "FROM kb_memories ORDER BY kind, text")
    print("  ingest state:")
    dump(conn, "SELECT meeting_key, status, entry_count, truncated_entries, qa_count "
               "FROM kb_memory_ingests")
    conn.close()
    if len(rows) != 5:  # 4 confirmed + 1 verified QA; disputed excluded
        failures.append("A: expected 5 rows, got %d" % len(rows))

    print("\n== B. 第二场问『上次定了什么』 ==")
    pack_hits = provider._score(MID, "上次定了什么", 4, 600, None, sources=("pack",))
    memory_hits = provider._score(MID, "上次定了什么", 2, 600, None, sources=("memory",))
    print("  pack 分区 hits=%d, memory BM25 hits=%d (recap route handles the wording)" % (
        len(pack_hits), len(memory_hits)))
    evidence = retrieve_evidence(provider, MID, "上次定了什么")
    print("  retrieve_evidence hits=%d" % len(evidence))
    for hit in evidence:
        print("  hit: source=%s title=%s" % (hit.source, hit.title))
        print("       text=%s" % hit.text.replace("\n", " / "))
    result = answer_with_kb(provider, MID, "上次定了什么", llm=False)
    print("  answer(llm=False): %s" % result.text)
    print("  citations: " + json.dumps(result.citations, ensure_ascii=False))
    if not evidence or evidence[0].source != "memory":
        failures.append("B: no memory evidence")
    elif "确定采用方案 B" not in evidence[0].text:
        failures.append("B: conclusion text missing")
    elif "2026-12-14" not in result.citations[0].get("title", ""):
        failures.append("B: citation does not name the meeting date")

    print("\n== C. 软删 -> 两路召回都查不到，数据仍可恢复 ==")
    deleted = provider.memory_delete(meeting_id=MID)
    print("  delete meeting: affected=%s changed=%s" % (deleted["affected"], deleted["changed"]))
    pack_hits = provider._score(MID, "上次定了什么", 4, 600, None, sources=("pack",))
    memory_hits = provider._score(MID, "上次定了什么", 2, 600, None, sources=("memory",))
    print("  删除后 pack 分区 hits=%d, memory 分区 hits=%d" % (len(pack_hits), len(memory_hits)))
    print("  删除后 retrieve_evidence hits=%d" % len(retrieve_evidence(provider, MID, "上次定了什么")))
    conn = sqlite3.connect(db)
    dump(conn, "SELECT COUNT(*) AS rows_kept, SUM(deleted_at IS NOT NULL) AS deleted FROM kb_memories")
    conn.close()
    if retrieve_evidence(provider, MID, "上次定了什么"):
        failures.append("C: soft-deleted memory still recalled")
    restored = provider.memory_restore(meeting_id=MID)
    print("  restore: affected=%s changed=%s; recall hits=%d" % (
        restored["affected"], restored["changed"],
        len(retrieve_evidence(provider, MID, "上次定了什么"))))

    print("\n== D. KB_MEMORY_INGEST=0：停写入、历史保留、不参与召回 ==")
    with mock.patch.dict(os.environ, {"KB_MEMORY_INGEST": "0"}):
        seed(db, "run-20261215", [
            item("i9", "decision", "第二场的新结论不应被写入。")],
            title="第二场会", started="2026-12-15T09:00:00", ended="2026-12-15T10:00:00")
        status = provider.status(MID)
        counts = kb_memory.counts(MID, db)
        print("  status(memory_enabled=%s, memory_active=%s)" % (
            status["memory_enabled"], status["memory_active"]))
        print("  rows kept: active=%s deleted=%s" % (counts["active"], counts["deleted"]))
        print("  memory 分区 hits=%d" % len(
            provider._score(MID, "上次定了什么", 2, 600, None, sources=("memory",))))
        print("  retrieve_evidence hits=%d" % len(retrieve_evidence(provider, MID, "上次定了什么")))
        if provider._score(MID, "上次定了什么", 2, 600, None, sources=("memory",)):
            failures.append("D: memory recalled while switch off")
        conn = sqlite3.connect(db)
        dump(conn, "SELECT COUNT(*) FROM kb_memories WHERE meeting_key='run-20261215'")
        conn.close()
        if counts["active"] != 5:
            failures.append("D: switch deleted history")

    print("\n== E. 限流：31 条 / 501 字 ==")
    long_item = item("i-long", "action", "长" * 501)
    items = [long_item] + [item("i-%d" % i, "action", "待办 %d" % i) for i in range(30)]
    seed(db, "run-limit", items, mid="limit-client", title="限流会")
    result = provider.build("limit-client", [], source="memory", meeting_key="run-limit")
    list_rows = provider.memory_list("limit-client", True, 100)
    print("  written=%s truncated_entries=%s truncated_chars=%s stored=%d max_len=%d" % (
        result["written"], result["truncated_entries"], result["truncated_chars"],
        len(list_rows), max(len(r["text"]) for r in list_rows)))
    if len(list_rows) != 30 or max(len(r["text"]) for r in list_rows) > 500:
        failures.append("E: limits not enforced")

    print("\nopenviking 路径：未验证（本机只跑 KB_PROVIDER=local；未连接 127.0.0.1:1933/远端）")
    print("live ASR 问答对：未沉淀（host_log 只存答复、不存问题；本工具只写 /api/kb/ask 的 verified 记录）")
    print("\nRESULT: %s" % ("PASS" if not failures else "FAIL " + "; ".join(failures)))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
