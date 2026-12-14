"""SQLite persistence for the local KB pack (replaces meta.json / chunks.jsonl).

Shares the meetings database (`meeting_db_path`) but owns its tables.

kb_packs   # one row per meeting_id: status, docs metadata, raw file map, brief
kb_chunks  # BM25 corpus, ordered by idx

Raw uploads and the rendered brief.md stay on disk as source/export artifacts.
"""
import json
import sqlite3
import threading
import time
from pathlib import Path

from host.minutes.store import connect, meeting_db_path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kb_packs (
    meeting_id   TEXT PRIMARY KEY,
    provider     TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT '',
    error        TEXT NOT NULL DEFAULT '',
    docs_json    TEXT NOT NULL DEFAULT '[]',
    raw_json     TEXT NOT NULL DEFAULT '{}',
    manual_md    TEXT NOT NULL DEFAULT '',
    chunk_count  INTEGER NOT NULL DEFAULT 0,
    brief_ready  INTEGER NOT NULL DEFAULT 0,
    brief_md     TEXT NOT NULL DEFAULT '',
    started_at   REAL,
    queue_at     REAL,
    updated_at   REAL
);
CREATE TABLE IF NOT EXISTS kb_chunks (
    meeting_id TEXT NOT NULL,
    idx        INTEGER NOT NULL,
    chunk_id   TEXT NOT NULL,
    doc_id     TEXT NOT NULL DEFAULT '',
    title      TEXT NOT NULL DEFAULT '',
    section    TEXT NOT NULL DEFAULT '',
    page       INTEGER NOT NULL DEFAULT 0,
    text       TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (meeting_id, idx),
    UNIQUE (meeting_id, chunk_id)
);
"""

_INITED = set()
_LOCK = threading.Lock()


def _db(db_path=None) -> Path:
    path = Path(db_path) if db_path else meeting_db_path()
    key = str(path)
    with _LOCK:
        if key not in _INITED:
            path.parent.mkdir(parents=True, exist_ok=True)
            conn = connect(path)
            try:
                conn.executescript(_SCHEMA)
            finally:
                conn.close()
            _INITED.add(key)
    return path


def _jload(value, default):
    try:
        data = json.loads(value or "")
    except (TypeError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


def probe_pack(meeting_id, db_path=None):
    """Read just readiness from one snapshot. Never initialize or migrate a KB."""
    path = Path(db_path) if db_path else meeting_db_path()
    if not path.is_file():
        return {}
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)
    conn.row_factory = sqlite3.Row
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='kb_packs'").fetchone():
            return {}
        # Metadata can be written before chunks (e.g. while cloning for a new
        # meeting). Never accept an empty corpus, nor look at another meeting.
        row = conn.execute("""
            SELECT status, chunk_count, started_at, queue_at, error != '' AS error,
                   EXISTS(SELECT 1 FROM kb_chunks AS c WHERE c.meeting_id=p.meeting_id
                          AND trim(c.text, char(9,10,13,32,12288)) != '') AS has_text
            FROM kb_packs AS p WHERE p.meeting_id=?
        """, (meeting_id,)).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def get_pack(meeting_id, db_path=None):
    """Pack row as a plain dict (docs/raw decoded); {} when absent."""
    conn = connect(_db(db_path))
    try:
        row = conn.execute(
            "SELECT * FROM kb_packs WHERE meeting_id=?", (meeting_id,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return {}
    data = dict(row)
    data["docs"] = _jload(data.get("docs_json"), [])
    data["raw"] = _jload(data.get("raw_json"), {})
    data["brief_ready"] = bool(data.get("brief_ready"))
    return data


def upsert_pack(meeting_id, db_path=None, **fields):
    """Insert/update only the given columns."""
    if "docs" in fields:
        fields["docs_json"] = json.dumps(fields.pop("docs") or [], ensure_ascii=False)
    if "raw" in fields:
        fields["raw_json"] = json.dumps(fields.pop("raw") or {}, ensure_ascii=False)
    if "brief_ready" in fields:
        fields["brief_ready"] = 1 if fields["brief_ready"] else 0
    fields.setdefault("updated_at", time.time())
    allowed = {"provider", "status", "error", "docs_json", "raw_json", "manual_md",
               "chunk_count", "brief_ready", "brief_md", "started_at", "queue_at",
               "updated_at"}
    cols = [k for k in fields if k in allowed]
    conn = connect(_db(db_path))
    try:
        if cols:
            conn.execute(
                "INSERT INTO kb_packs (meeting_id, " + ", ".join(cols) + ") VALUES (?, "
                + ", ".join("?" for _ in cols) + ") "
                "ON CONFLICT(meeting_id) DO UPDATE SET "
                + ", ".join(f"{c}=excluded.{c}" for c in cols),
                (meeting_id, *(fields[c] for c in cols)),
            )
    finally:
        conn.close()


def save_chunks(meeting_id, chunks, db_path=None):
    """Replace the meeting's corpus in one transaction."""
    conn = connect(_db(db_path))
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM kb_chunks WHERE meeting_id=?", (meeting_id,))
        for idx, chunk in enumerate(chunks or []):
            conn.execute(
                "INSERT INTO kb_chunks (meeting_id, idx, chunk_id, doc_id, title, "
                "section, page, text) VALUES (?,?,?,?,?,?,?,?)",
                (
                    meeting_id, idx, str(chunk.get("chunk_id") or ""),
                    str(chunk.get("doc_id") or ""), str(chunk.get("title") or ""),
                    str(chunk.get("section") or ""), int(chunk.get("page") or 0),
                    str(chunk.get("text") or ""),
                ),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def load_chunks(meeting_id, db_path=None):
    conn = connect(_db(db_path))
    try:
        rows = conn.execute(
            "SELECT chunk_id, doc_id, title, section, page, text FROM kb_chunks "
            "WHERE meeting_id=? ORDER BY idx", (meeting_id,)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def clone_pack(source_id, target_id, db_path=None):
    """把一个会议/事件包的 KB 复制到新会议实例命名空间。

    事件包资料按业务 ``event_id`` 上传；每场会议用唯一 ``instance_id``。开场时
    把事件包资料复制到实例命名空间，既保留每场隔离，又不用现场重新上传。
    返回复制的 chunk 数；源包不存在时返回 0。
    """
    source_id = str(source_id or "").strip()
    target_id = str(target_id or "").strip()
    if not source_id or not target_id or source_id == target_id:
        return 0
    source = get_pack(source_id, db_path=db_path)
    if not source:
        return 0
    fields = {key: source.get(key) for key in (
        "provider", "status", "error", "manual_md", "chunk_count",
        "brief_ready", "brief_md", "started_at", "queue_at")}
    upsert_pack(target_id, docs=source.get("docs") or [],
                raw=source.get("raw") or {}, db_path=db_path, **fields)
    chunks = load_chunks(source_id, db_path=db_path)
    save_chunks(target_id, chunks, db_path=db_path)
    return len(chunks)


def delete_pack(meeting_id, db_path=None):
    conn = connect(_db(db_path))
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM kb_chunks WHERE meeting_id=?", (meeting_id,))
        conn.execute("DELETE FROM kb_packs WHERE meeting_id=?", (meeting_id,))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
