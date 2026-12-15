"""会议记忆（#332）：会后把已确认的结构化产出写进知识库的 memory 分区。

Write side reads the finished minutes document (minutes_docs.doc_json) and the
verified Q&A log (kb_queries, written by /api/kb/ask). Drafts never enter:
items marked `disputed` are skipped, and Q&A rows must be `verified` and not
`refused`. Transcript text is never copied wholesale; each entry keeps at most
one quoted source sentence (`source_quote`).

Both partitions live in one BM25 index (kb_chunks.source = 'pack' | 'memory')
so retrieval stays on the existing queue_build pipeline:
    build(..., source="memory", meeting_key=<one closed run>)

Recall is scoped by the client meeting_id (the reusable per-client/project key)
and never crosses to another meeting_id. Soft delete (`deleted_at`) removes the
entry from BOTH retrieval routes (the memory chunks are rebuilt without it);
the row stays in kb_memories for restore and for the management list.

`KB_MEMORY_INGEST=0` stops ingestion and recall at read time. It never deletes
rows: existing entries stay in kb_memories, only the memory route returns [].
"""
import hashlib
import json
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from utils.logger import logger

from host.kb.pack_db import db_file, save_chunks, upsert_pack
from host.minutes.store import connect, meeting_db_path, now_iso

KINDS = ("conclusion", "todo", "risk", "unconfirmed", "qa")
KIND_LABELS = {
    "conclusion": "结论",
    "todo": "待办",
    "risk": "风险",
    "unconfirmed": "待确认",
    "qa": "问答",
}
# minutes_docs items → memory kinds. `issue` is an already-happened problem,
# so it joins the risk family; `open_question` is explicitly unconfirmed.
TYPE_TO_KIND = {
    "decision": "conclusion",
    "action": "todo",
    "risk": "risk",
    "issue": "risk",
    "open_question": "unconfirmed",
}
MAX_ENTRIES = 30       # 单场会最多沉淀条数（issue #332 验收口径）
MAX_CHARS = 500        # 单条正文上限（问题/答复各自也按此截断）
PENDING_OWNER = "待确认"

_MEMORY_PREFIX = "mem-"


class MemoryValidationError(ValueError):
    """A client-visible memory failure: message goes into a 400 body."""


class MemoryDisabled(RuntimeError):
    """KB_MEMORY_INGEST=0 while a write was requested."""


def enabled() -> bool:
    """Read at call time so tests/ops can flip the switch without a restart."""
    value = os.getenv("KB_MEMORY_INGEST")
    if value is None:
        return True
    return value.strip().lower() not in ("0", "false", "off", "no", "disabled")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _clean(value, limit=MAX_CHARS) -> Tuple[str, bool]:
    # Keep original punctuation (citations must read like the minutes); only
    # collapse whitespace for one-line storage.
    text = str(value or "")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        return text[:limit - 1].rstrip() + "…", True
    return text, False


def _clean_owner(value) -> str:
    owner, _ = _clean(value, 64)
    return "" if owner == PENDING_OWNER else owner


def _citations(value) -> List[Dict]:
    out = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:120]
        section = str(item.get("section") or "").strip()[:120]
        if title or section:
            out.append({"title": title, "section": section})
    return out[:10]


def _date_label(created_at: str) -> str:
    created_at = str(created_at or "")
    return created_at[:10] if re.match(r"\d{4}-\d{2}-\d{2}", created_at) else (created_at or "上一场")


def memory_id(meeting_key: str, kind: str, text: str, question: str = "") -> str:
    raw = "\u0001".join((str(meeting_key), str(kind), str(text), str(question)))
    return _MEMORY_PREFIX + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def normalize_entry(raw, meeting_id: str, meeting_key: str,
                    created_at: str = "", meeting_title: str = "") -> Dict:
    """Validate one structured entry. Raises MemoryValidationError (HTTP 400)."""
    if not isinstance(raw, dict):
        raise MemoryValidationError("条目必须是对象")
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in KINDS:
        raise MemoryValidationError("kind 仅支持 " + "/".join(KINDS))
    text, _ = _clean(raw.get("text") or raw.get("answer") or "")
    question, _ = _clean(raw.get("question") or "")
    answer = ""
    if kind == "qa":
        answer, _ = _clean(raw.get("answer") or raw.get("text") or "")
        if not question or not answer:
            raise MemoryValidationError("提问条目需要 question 和 answer")
        text = answer
    else:
        if not text:
            raise MemoryValidationError("text 不能为空")
    quote, _ = _clean(raw.get("source_quote") or (question if kind == "qa" else ""))
    owner = _clean_owner(raw.get("owner"))
    cut_chars = 0
    for value, cleaned in ((raw.get("text") or raw.get("answer"), text),
                           (raw.get("question"), question),
                           (raw.get("answer"), answer),
                           (raw.get("source_quote") or (question if kind == "qa" else ""), quote)):
        if value is not None and len(str(value)) > len(cleaned):
            cut_chars += len(str(value)) - len(cleaned)
    cited = _citations(raw.get("cited_docs"))
    stamp = str(raw.get("created_at") or created_at or _now())[:40]
    return {
        "id": memory_id(meeting_key, kind, text, question),
        "meeting_id": meeting_id,
        "meeting_key": meeting_key,
        "meeting_title": str(meeting_title or "")[:120],
        "created_at": stamp,
        "kind": kind,
        "owner": owner,
        "source_quote": quote,
        "text": text,
        "question": question,
        "answer": text if kind == "qa" else "",
        "cited_docs": cited,
        "truncated_chars": cut_chars,
    }


def normalize_entries(raw_entries, meeting_id: str, meeting_key: str,
                      created_at: str = "", meeting_title: str = "") -> Dict:
    """Validate a batch, dedupe, and enforce the 30-entry cap.

    Returns {entries, dropped, truncated_entries, truncated_chars}. Dropped
    entries are counted, never silently lost from the ingest report.
    """
    entries: List[Dict] = []
    seen = set()
    dropped = 0
    truncated_entries = 0
    truncated_chars = 0
    if isinstance(raw_entries, list) and len(raw_entries) > 200:
        raise MemoryValidationError("entries 一次最多 200 条")
    for raw in raw_entries if isinstance(raw_entries, list) else []:
        entry = normalize_entry(raw, meeting_id, meeting_key, created_at, meeting_title)
        if entry["id"] in seen:
            continue
        if len(entries) >= MAX_ENTRIES:
            dropped += 1
            truncated_chars += len(entry["text"])
            continue
        cut = entry.pop("truncated_chars", 0)
        if cut:
            truncated_entries += 1
            truncated_chars += cut
        seen.add(entry["id"])
        entries.append(entry)
    return {
        "entries": entries,
        "dropped": dropped,
        "truncated_entries": truncated_entries,
        "truncated_chars": truncated_chars,
    }


def _chunk(row: Dict) -> Dict:
    kind = row.get("kind") or ""
    label = KIND_LABELS.get(kind, kind)
    if kind == "qa":
        body = f"问：{row.get('question') or ''}\n答：{row.get('answer') or ''}"
        cited = row.get("cited_docs") or []
        if cited:
            refs = "；".join(
                (f"{x.get('title') or ''} › {x.get('section') or ''}".strip(" ›"))
                for x in cited if isinstance(x, dict) and (x.get("title") or x.get("section")))
            if refs:
                body += f"\n引用：{refs}"
    else:
        body = f"{label}：{row.get('text') or ''}"
        if row.get("owner"):
            body += f"（负责人：{row.get('owner')}）"
        quote = row.get("source_quote") or ""
        if quote and quote != row.get("text"):
            body += f"\n原句：{quote}"
    date = _date_label(row.get("created_at") or "")
    title = f"会议记忆 · {date} · {row.get('meeting_title') or '上一场会议'}"
    return {
        "chunk_id": str(row.get("id") or ""),
        "doc_id": "memory",
        "title": title,
        "section": label,
        "page": 0,
        "text": body[:2000],
        "meeting_key": row.get("meeting_key") or "",
        "source": "memory",
        "memory_id": row.get("id") or "",
        "created_at": row.get("created_at") or "",
        "meeting_title": row.get("meeting_title") or "",
        "source_quote": row.get("source_quote") or "",
    }


def _row(row: sqlite3.Row) -> Dict:
    data = dict(row)
    try:
        data["cited_docs"] = json.loads(data.get("cited_docs") or "[]")
    except (TypeError, ValueError):
        data["cited_docs"] = []
    data["active"] = not data.get("deleted_at")
    data["status"] = "active" if data["active"] else "deleted"
    return data


def list_memories(meeting_id: Optional[str] = None, include_deleted: bool = True,
                  limit: int = 200, db_path=None) -> List[Dict]:
    limit = max(1, min(500, int(limit or 200)))
    conn = connect(db_file(db_path))
    try:
        sql = "SELECT * FROM kb_memories "
        params: List = []
        clauses = []
        if meeting_id:
            clauses.append("meeting_id=?")
            params.append(meeting_id)
        if not include_deleted:
            clauses.append("deleted_at IS NULL")
        if clauses:
            sql += "WHERE " + " AND ".join(clauses) + " "
        sql += "ORDER BY created_at DESC, id LIMIT ?"
        params.append(limit)
        return [_row(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def get_memory(memory_id: str, db_path=None) -> Optional[Dict]:
    if not memory_id:
        return None
    conn = connect(db_file(db_path))
    try:
        row = conn.execute("SELECT * FROM kb_memories WHERE id=?",
                           (memory_id,)).fetchone()
        return _row(row) if row else None
    finally:
        conn.close()


def counts(meeting_id: Optional[str] = None, db_path=None) -> Dict:
    conn = connect(db_file(db_path))
    try:
        if meeting_id:
            rows = conn.execute(
                "SELECT deleted_at IS NULL AS live, COUNT(*) AS n FROM kb_memories "
                "WHERE meeting_id=? GROUP BY live", (meeting_id,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT deleted_at IS NULL AS live, COUNT(*) AS n FROM kb_memories "
                "GROUP BY live").fetchall()
        data = {"active": 0, "deleted": 0}
        for row in rows:
            data["active" if row["live"] else "deleted"] = int(row["n"])
        return data
    finally:
        conn.close()


def active_count(meeting_id: str, db_path=None) -> int:
    conn = connect(db_file(db_path))
    try:
        return int(conn.execute(
            "SELECT COUNT(*) FROM kb_memories WHERE meeting_id=? AND deleted_at IS NULL",
            (meeting_id,)).fetchone()[0])
    finally:
        conn.close()


def _rebuild_chunks(meeting_id: str, db_path=None) -> int:
    """Rewrite the meeting_id's memory partition from all active rows."""
    rows = []
    conn = connect(db_file(db_path))
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM kb_memories WHERE meeting_id=? AND deleted_at IS NULL "
            "ORDER BY created_at, id", (meeting_id,)).fetchall()]
    finally:
        conn.close()
    save_chunks(meeting_id, [_chunk(r) for r in rows], db_path=db_path, source="memory")
    return len(rows)


def _bump(meeting_id: str, db_path=None) -> None:
    upsert_pack(meeting_id, db_path, updated_at=time.time())


def set_deleted(memory_id: Optional[str] = None, meeting_id: Optional[str] = None,
                deleted: bool = True, db_path=None) -> Optional[Dict]:
    """Soft delete/restore by id, or all rows of one meeting_id (batch).

    Returns {changed, affected, meeting_ids, id?, row?}; None when neither the
    id nor the meeting_id exists (HTTP 404). Already in the target state is a
    successful no-op (idempotent).
    """
    if not memory_id and not meeting_id:
        raise MemoryValidationError("需要 id 或 meeting_id")
    stamp = _now() if deleted else None
    conn = connect(db_file(db_path))
    try:
        conn.execute("BEGIN IMMEDIATE")
        if memory_id:
            row = conn.execute("SELECT * FROM kb_memories WHERE id=?",
                               (memory_id,)).fetchone()
            if not row:
                conn.execute("ROLLBACK")
                return None
            changed = int(bool(row["deleted_at"]) != bool(deleted))
            if changed:
                conn.execute(
                    "UPDATE kb_memories SET deleted_at=?, updated_at=? WHERE id=?",
                    (stamp, _now(), memory_id))
            conn.execute("COMMIT")
            current = conn.execute("SELECT * FROM kb_memories WHERE id=?",
                                   (memory_id,)).fetchone()
            return {"changed": bool(changed), "affected": 1 if changed else 0,
                    "meeting_ids": [row["meeting_id"]], "id": memory_id,
                    "row": _row(current) if current else None}
        rows = conn.execute(
            "SELECT DISTINCT meeting_id FROM kb_memories WHERE meeting_id=?",
            (meeting_id,)).fetchall()
        if not rows:
            conn.execute("ROLLBACK")
            return None
        affected = conn.execute(
            "UPDATE kb_memories SET deleted_at=?, updated_at=? "
            "WHERE meeting_id=? AND (deleted_at IS NULL) = ?",
            (stamp, _now(), meeting_id, 1 if deleted else 0)).rowcount
        conn.execute("COMMIT")
        return {"changed": bool(affected), "affected": int(affected or 0),
                "meeting_ids": [meeting_id]}
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def refresh_scope(meeting_ids, db_path=None) -> None:
    for meeting_id in meeting_ids or []:
        _rebuild_chunks(meeting_id, db_path)
        _bump(meeting_id, db_path)


def upsert_entries(entries: List[Dict], db_path=None) -> int:
    """Insert entries idempotently; a previously deleted id stays deleted."""
    if not entries:
        return 0
    cols = ("id", "meeting_id", "meeting_key", "meeting_title", "created_at",
            "kind", "owner", "source_quote", "text", "question", "answer",
            "cited_docs", "created_ts", "updated_at")
    conn = connect(db_file(db_path))
    try:
        conn.execute("BEGIN IMMEDIATE")
        for entry in entries:
            conn.execute(
                "INSERT INTO kb_memories (" + ", ".join(cols) + ") VALUES ("
                + ", ".join("?" for _ in cols) + ") ON CONFLICT(id) DO NOTHING",
                (entry["id"], entry["meeting_id"], entry["meeting_key"],
                 entry.get("meeting_title") or "", entry.get("created_at") or "",
                 entry["kind"], entry.get("owner") or "",
                 entry.get("source_quote") or "", entry.get("text") or "",
                 entry.get("question") or "", entry.get("answer") or "",
                 json.dumps(entry.get("cited_docs") or [], ensure_ascii=False),
                 time.time(), _now()),
            )
        conn.execute("COMMIT")
        return len(entries)
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def _table_exists(conn, name: str) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone())


def pending_meetings(meeting_id: str, db_path=None, limit: int = 3) -> List[Dict]:
    """Closed meetings of this client scope without a successful ingest row."""
    path = db_file(db_path)
    if not path.is_file():
        return []
    conn = connect(path)
    try:
        if not _table_exists(conn, "meetings"):
            return []
        rows = conn.execute(
            "SELECT m.meeting_key, m.meeting_id FROM meetings AS m "
            "LEFT JOIN kb_memory_ingests AS i ON i.meeting_key=m.meeting_key "
            "WHERE m.meeting_id=? AND m.status='closed' AND ("
            "  i.meeting_key IS NULL OR (i.status='error' AND i.attempts<3)) "
            "ORDER BY m.ended_at, m.updated_at LIMIT ?",
            (meeting_id, max(1, int(limit or 1))),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def mark_ingest(meeting_key: str, meeting_id: str, status: str, db_path=None,
                entry_count: int = 0, truncated_entries: int = 0,
                truncated_chars: int = 0, qa_count: int = 0, error: str = "") -> None:
    conn = connect(db_file(db_path))
    try:
        conn.execute(
            "INSERT INTO kb_memory_ingests (meeting_key, meeting_id, status, ingested_at, "
            "entry_count, truncated_entries, truncated_chars, qa_count, attempts, error) "
            "VALUES (?,?,?,?,?,?,?,?,1,?) "
            "ON CONFLICT(meeting_key) DO UPDATE SET meeting_id=excluded.meeting_id, "
            "status=excluded.status, ingested_at=excluded.ingested_at, "
            "entry_count=excluded.entry_count, truncated_entries=excluded.truncated_entries, "
            "truncated_chars=excluded.truncated_chars, qa_count=excluded.qa_count, "
            "attempts=kb_memory_ingests.attempts+1, error=excluded.error",
            (meeting_key, meeting_id, status, _now(), int(entry_count),
             int(truncated_entries), int(truncated_chars), int(qa_count), str(error)[:500]),
        )
    finally:
        conn.close()


def ingest_state(meeting_id: Optional[str] = None, db_path=None, limit: int = 50) -> List[Dict]:
    conn = connect(db_file(db_path))
    try:
        sql = "SELECT * FROM kb_memory_ingests "
        params: List = []
        if meeting_id:
            sql += "WHERE meeting_id=? "
            params.append(meeting_id)
        sql += "ORDER BY ingested_at DESC LIMIT ?"
        params.append(max(1, min(200, int(limit or 50))))
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _qa_records(meeting_id: str, started_at: str, ended_at: str, db_path=None) -> List[Dict]:
    """Verified, non-refused Q&A from /api/kb/ask inside this run's window.

    Live ASR questions answered by the host are not logged with their question
    anywhere (host_log stores only the answer), so they are not invented here.
    A missing started_at means the window is unknown: ingest no Q&A rather than
    attribute another run's questions to this meeting.
    """
    if not started_at or not ended_at:
        return []
    conn = connect(db_file(db_path))
    try:
        if not _table_exists(conn, "kb_queries"):
            return []
        rows = conn.execute(
            "SELECT ts, record_json FROM kb_queries WHERE meeting_id=? AND ts>=? AND ts<=? "
            "ORDER BY id", (meeting_id, started_at, ended_at)).fetchall()
        out = []
        for row in rows:
            try:
                rec = json.loads(row["record_json"] or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(rec, dict) or rec.get("refused") or not rec.get("verified"):
                continue
            question = str(rec.get("question") or "").strip()
            answer = str(rec.get("answer") or "").strip()
            if question and answer:
                out.append({"question": question, "answer": answer,
                            "cited_docs": _citations(rec.get("citations"))})
        return out
    finally:
        conn.close()


def _meeting(meeting_key: str, db_path=None) -> Optional[Dict]:
    conn = connect(db_file(db_path))
    try:
        if not _table_exists(conn, "meetings"):
            return None
        row = conn.execute("SELECT * FROM meetings WHERE meeting_key=?",
                           (meeting_key,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _minutes_doc(meeting_key: str, db_path=None) -> Dict:
    conn = connect(db_file(db_path))
    try:
        if not _table_exists(conn, "minutes_docs"):
            return {}
        row = conn.execute("SELECT doc_json, generated_at FROM minutes_docs "
                           "WHERE meeting_key=?", (meeting_key,)).fetchone()
        if not row:
            return {}
        try:
            doc = json.loads(row["doc_json"] or "{}")
        except (TypeError, ValueError):
            return {}
        doc.setdefault("generated_at", row["generated_at"])
        return doc if isinstance(doc, dict) else {}
    finally:
        conn.close()

def probe_counts(meeting_id: str, db_path=None) -> Dict:
    """Read-only counts for preflight; never initializes or migrates a DB."""
    path = Path(db_path) if db_path else meeting_db_path()
    if not path.is_file():
        return {"active": 0, "deleted": 0}
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)
    conn.row_factory = sqlite3.Row
    try:
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kb_memories'"
        ).fetchone():
            return {"active": 0, "deleted": 0}
        rows = conn.execute(
            "SELECT deleted_at IS NULL AS live, COUNT(*) AS n FROM kb_memories "
            "WHERE meeting_id=? GROUP BY live", (meeting_id,)).fetchall()
        data = {"active": 0, "deleted": 0}
        for row in rows:
            data["active" if row["live"] else "deleted"] = int(row["n"])
        return data
    finally:
        conn.close()


def entries_from_minutes(doc: Dict, meeting: Dict, qa_records: List[Dict]) -> Dict:
    created_at = meeting.get("ended_at") or doc.get("generated_at") or _now()
    meeting_id = meeting.get("meeting_id") or ""
    meeting_key = meeting.get("meeting_key") or ""
    title = meeting.get("title") or ""
    raw: List[Dict] = []
    for item in doc.get("items") or []:
        if not isinstance(item, dict):
            continue
        kind = TYPE_TO_KIND.get(item.get("type") or "")
        if not kind or item.get("status") == "disputed":
            continue
        evidence = item.get("evidence") if isinstance(item.get("evidence"), list) else []
        quote = ""
        for ev in evidence:
            if isinstance(ev, dict) and ev.get("quote"):
                quote = str(ev["quote"])
                break
        raw.append({
            "kind": kind,
            "text": item.get("text") or "",
            "owner": item.get("owner") or "",
            "source_quote": quote,
        })
    for qa in qa_records or []:
        raw.append({
            "kind": "qa",
            "text": qa.get("answer") or "",
            "question": qa.get("question") or "",
            "answer": qa.get("answer") or "",
            "source_quote": qa.get("question") or "",
            "cited_docs": qa.get("cited_docs") or [],
        })
    return normalize_entries(raw, meeting_id, meeting_key, created_at, title)


def ingest_meeting(meeting_id: str, meeting_key: str, db_path=None) -> Dict:
    """Write one closed meeting's memory partition. Idempotent."""
    meeting = _meeting(meeting_key, db_path)
    if not meeting:
        raise MemoryValidationError(f"会议不存在: {meeting_key}")
    if meeting.get("status") != "closed":
        raise MemoryValidationError("只沉淀已关闭的会议")
    if (meeting.get("meeting_id") or "") != meeting_id:
        raise MemoryValidationError("会议与会话作用域不一致")
    doc = _minutes_doc(meeting_key, db_path)
    if not doc:
        mark_ingest(meeting_key, meeting_id, "skipped", db_path, error="no_minutes")
        _bump(meeting_id, db_path)
        return {"ok": True, "status": "skipped", "reason": "no_minutes",
                "meeting_id": meeting_id, "meeting_key": meeting_key, "written": 0}
    qa = _qa_records(meeting_id, meeting.get("started_at"), meeting.get("ended_at"), db_path)
    normalized = entries_from_minutes(doc, meeting, qa)
    written = upsert_entries(normalized["entries"], db_path)
    chunks = _rebuild_chunks(meeting_id, db_path)
    _bump(meeting_id, db_path)
    mark_ingest(meeting_key, meeting_id, "ok", db_path,
                entry_count=written,
                truncated_entries=normalized["truncated_entries"] + normalized["dropped"],
                truncated_chars=normalized["truncated_chars"],
                qa_count=sum(1 for x in normalized["entries"] if x["kind"] == "qa"))
    logger.info("[KB] memory ingested %s/%s entries=%d chunks=%d qa=%d truncated=%d",
                meeting_id, meeting_key, written, chunks,
                sum(1 for x in normalized["entries"] if x["kind"] == "qa"),
                normalized["truncated_entries"] + normalized["dropped"])
    return {"ok": True, "status": "ok", "meeting_id": meeting_id,
            "meeting_key": meeting_key, "written": written, "chunks": chunks,
            "qa_count": sum(1 for x in normalized["entries"] if x["kind"] == "qa"),
            "truncated_entries": normalized["truncated_entries"] + normalized["dropped"],
            "truncated_chars": normalized["truncated_chars"]}


def write_entries(meeting_id: str, entries: List[Dict], meeting_key: str = "",
                  meeting_title: str = "", db_path=None) -> Dict:
    """Manual/API write path; same limits and idempotency as the automatic one."""
    if not enabled():
        raise MemoryDisabled("KB_MEMORY_INGEST=0")
    meeting_key = str(meeting_key or f"manual-{meeting_id}")[:120]
    normalized = normalize_entries(entries, meeting_id, meeting_key,
                                   _now(), meeting_title)
    if not normalized["entries"]:
        raise MemoryValidationError("没有可写入的条目")
    written = upsert_entries(normalized["entries"], db_path)
    chunks = _rebuild_chunks(meeting_id, db_path)
    _bump(meeting_id, db_path)
    return {"meeting_id": meeting_id, "meeting_key": meeting_key,
            "written": written, "chunks": chunks,
            "truncated_entries": normalized["truncated_entries"] + normalized["dropped"],
            "truncated_chars": normalized["truncated_chars"]}


# ── recall helpers ───────────────────────────────────────────────

_RECAP_RE = re.compile(r"上次|上一次|上一场|上个会|上次会|之前|以前|历史|过往|回顾|前面的?会")
_KIND_CUES = (
    ("conclusion", re.compile(r"定了|决定|确定|结论|拍板|决议")),
    ("todo", re.compile(r"待办|谁负责|负责人|跟进|要做|任务")),
    ("risk", re.compile(r"风险|隐患|问题|故障")),
    ("unconfirmed", re.compile(r"待确认|没定|未定|悬而未决")),
    ("qa", re.compile(r"问过|提问|问答")),
)


def has_recap_cue(query: str) -> bool:
    return bool(_RECAP_RE.search(str(query or "")))


def _kind_filter(query: str):
    text = str(query or "")
    for kind, pattern in _KIND_CUES:
        if pattern.search(text):
            return {kind}
    return set()


def recap_rows(meeting_id: str, query: str, top_k: int, db_path=None) -> List[Dict]:
    """Deterministic 'what did we decide last time' recall.

    BM25 cannot bridge 上次定了什么 → 上周确定采用方案B (zero shared bigrams).
    For an explicit recap cue, return the latest previous meeting's active
    entries of the requested kind, so the answer still cites a real entry.
    """
    if not enabled() or not has_recap_cue(query):
        return []
    kinds = _kind_filter(query)
    conn = connect(db_file(db_path))
    try:
        latest = conn.execute(
            "SELECT meeting_key FROM kb_memories WHERE meeting_id=? AND deleted_at IS NULL "
            "GROUP BY meeting_key ORDER BY MAX(created_at) DESC, MAX(created_ts) DESC LIMIT 1",
            (meeting_id,)).fetchone()
        if not latest:
            return []
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM kb_memories WHERE meeting_id=? AND meeting_key=? "
            "AND deleted_at IS NULL ORDER BY created_at, id",
            (meeting_id, latest["meeting_key"])).fetchall()]
    finally:
        conn.close()
    picked = [r for r in rows if not kinds or r.get("kind") in kinds]
    if not picked and kinds:
        picked = rows
    order = {kind: i for i, kind in enumerate(KINDS)}
    picked.sort(key=lambda r: (order.get(r.get("kind"), 99), r.get("created_at") or ""))
    out = []
    for row in picked[:max(1, int(top_k or 1))]:
        chunk = _chunk(row)
        out.append({
            **chunk,
            "score": 1.0,
            "uri": "",
        })
    return out
