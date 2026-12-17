"""Server-side persistence for meeting voiceprints and speaker labels.

Uses the same SQLite database as the meeting minutes
(``meeting_host/minutes/meetings.db``), so a meeting's speaker labels live
next to its transcript and voiceprints are shared by every browser/operator.

Tables
------
voiceprints
    id, name, role, color, avatar, embedding_json (192 floats), timestamps.
speaker_labels
    (meeting_key, turn_id) -> speaker_json. Kept even when minutes are
    disabled; when the corresponding ``minutes_turns`` row exists it is also
    updated so minutes/replay can show the speaker.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path

from host.minutes.store import connect, init_db, meeting_db_path, now_iso
from host.minutes.timebase import sql_stamp_epoch
from utils.logger import logger

EMBEDDING_DIM = 192

_SCHEMA = """
CREATE TABLE IF NOT EXISTS voiceprints (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    role           TEXT NOT NULL DEFAULT '',
    color          TEXT NOT NULL DEFAULT '',
    avatar         TEXT NOT NULL DEFAULT '',
    embedding_json TEXT NOT NULL,
    sample_count   INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT,
    updated_at     TEXT
);
CREATE TABLE IF NOT EXISTS speaker_labels (
    meeting_key   TEXT NOT NULL,
    turn_id       TEXT NOT NULL,
    meeting_id    TEXT NOT NULL DEFAULT '',
    speaker_json  TEXT NOT NULL,
    updated_at    TEXT,
    PRIMARY KEY (meeting_key, turn_id)
);
CREATE INDEX IF NOT EXISTS idx_speaker_labels_meeting
    ON speaker_labels(meeting_id, updated_at);
"""

_TURN_SPEAKER_COLUMNS = (
    ("speaker_id", "TEXT NOT NULL DEFAULT ''"),
    ("speaker_name", "TEXT NOT NULL DEFAULT ''"),
    ("speaker_color", "TEXT NOT NULL DEFAULT ''"),
    ("speaker_score", "REAL"),
    ("speaker_source", "TEXT NOT NULL DEFAULT ''"),
)


def _db_path() -> Path:
    return meeting_db_path()


def init_schema(db_path=None) -> Path:
    """Create voiceprint tables and add speaker columns to minutes_turns."""
    path = Path(db_path) if db_path else _db_path()
    # minutes tables are created by the minutes store; make sure they exist
    # before ALTER TABLE on a fresh database.
    init_db(path)
    conn = connect(path)
    try:
        conn.executescript(_SCHEMA)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(minutes_turns)")}
        for name, ddl in _TURN_SPEAKER_COLUMNS:
            if name not in cols:
                conn.execute(f"ALTER TABLE minutes_turns ADD COLUMN {name} {ddl}")
    finally:
        conn.close()
    logger.info("[voiceprint] db ready: %s", path)
    return path


def _norm_embedding(value) -> list[float]:
    if not isinstance(value, (list, tuple)):
        raise ValueError("embedding must be a list of 192 numbers")
    if len(value) != EMBEDDING_DIM:
        raise ValueError(f"embedding must have {EMBEDDING_DIM} values")
    out = []
    for item in value:
        try:
            number = float(item)
        except (TypeError, ValueError) as exc:
            raise ValueError("embedding contains a non-numeric value") from exc
        if number != number or number in (float("inf"), float("-inf")):
            raise ValueError("embedding contains a non-finite value")
        out.append(number)
    return out


def _record_from_row(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "role": row["role"] or "",
        "color": row["color"] or "",
        "avatar": row["avatar"] or "",
        "embedding": json.loads(row["embedding_json"]),
        "sampleCount": int(row["sample_count"] or 1),
        "createdAt": row["created_at"] or "",
        "updatedAt": row["updated_at"] or "",
    }


def list_voiceprints(db_path=None) -> list[dict]:
    path = Path(db_path) if db_path else _db_path()
    conn = connect(path)
    try:
        rows = conn.execute(
            "SELECT * FROM voiceprints ORDER BY created_at ASC, id ASC"
        ).fetchall()
        return [_record_from_row(row) for row in rows]
    finally:
        conn.close()


def get_voiceprint(voiceprint_id: str, db_path=None) -> dict | None:
    path = Path(db_path) if db_path else _db_path()
    conn = connect(path)
    try:
        row = conn.execute(
            "SELECT * FROM voiceprints WHERE id=?", (str(voiceprint_id),)
        ).fetchone()
        return _record_from_row(row) if row else None
    finally:
        conn.close()


def upsert_voiceprint(payload: dict, db_path=None) -> dict:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("name is required")
    embedding = _norm_embedding(payload.get("embedding"))
    role = str(payload.get("role") or "").strip()
    color = str(payload.get("color") or "").strip()
    avatar = str(payload.get("avatar") or "").strip() or name[:1]
    sample_count = int(payload.get("sampleCount") or 1)
    now = now_iso()
    voiceprint_id = str(payload.get("id") or "").strip() or f"vp_{uuid.uuid4().hex[:12]}"
    path = Path(db_path) if db_path else _db_path()
    conn = connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT created_at FROM voiceprints WHERE id=?", (voiceprint_id,)
        ).fetchone()
        created_at = existing["created_at"] if existing else now
        conn.execute(
            "INSERT INTO voiceprints "
            "(id, name, role, color, avatar, embedding_json, sample_count, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, role=excluded.role, "
            "color=excluded.color, avatar=excluded.avatar, "
            "embedding_json=excluded.embedding_json, sample_count=excluded.sample_count, "
            "updated_at=excluded.updated_at",
            (
                voiceprint_id, name, role, color, avatar,
                json.dumps(embedding), sample_count, created_at, now,
            ),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return get_voiceprint(voiceprint_id, db_path=path)


def delete_voiceprint(voiceprint_id: str, db_path=None) -> bool:
    path = Path(db_path) if db_path else _db_path()
    conn = connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("DELETE FROM voiceprints WHERE id=?", (str(voiceprint_id),))
        conn.execute("COMMIT")
        return cur.rowcount > 0
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def _resolve_meeting_key(conn, meeting_key: str, meeting_id: str) -> str:
    if meeting_key:
        return str(meeting_key)
    if meeting_id:
        row = conn.execute(
            f"SELECT meeting_key FROM meetings WHERE meeting_id=? "
            f"ORDER BY {sql_stamp_epoch('updated_at')} DESC LIMIT 1",
            (str(meeting_id),),
        ).fetchone()
        if row:
            return row["meeting_key"]
    return ""


def upsert_speaker_label(payload: dict, db_path=None) -> dict:
    """Persist one identified turn and mirror it into minutes_turns."""
    if not isinstance(payload, dict):
        raise ValueError("expected a JSON object")
    meeting_key = str(payload.get("meeting_key") or "").strip()
    meeting_id = str(payload.get("meeting_id") or "").strip()
    turn_id = str(payload.get("turn_id") or "").strip()
    speaker = payload.get("speaker") or {}
    if not isinstance(speaker, dict):
        raise ValueError("speaker must be an object")
    if not turn_id:
        raise ValueError("turn_id is required")
    name = str(speaker.get("name") or "").strip()
    if not name:
        raise ValueError("speaker.name is required")
    speaker = {
        "id": str(speaker.get("id") or ""),
        "name": name,
        "role": str(speaker.get("role") or ""),
        "color": str(speaker.get("color") or ""),
        "avatar": str(speaker.get("avatar") or name[:1]),
        "matched": bool(speaker.get("matched")),
        "score": float(speaker["score"]) if speaker.get("score") is not None else None,
        "source": str(speaker.get("source") or "voiceprint"),
    }
    now = now_iso()
    path = Path(db_path) if db_path else _db_path()
    conn = connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        key = _resolve_meeting_key(conn, meeting_key, meeting_id)
        if not key:
            raise ValueError("meeting_key or a known meeting_id is required")
        conn.execute(
            "INSERT INTO speaker_labels "
            "(meeting_key, turn_id, meeting_id, speaker_json, updated_at) "
            "VALUES (?,?,?,?,?) "
            "ON CONFLICT(meeting_key, turn_id) DO UPDATE SET "
            "meeting_id=excluded.meeting_id, speaker_json=excluded.speaker_json, "
            "updated_at=excluded.updated_at",
            (key, turn_id, meeting_id, json.dumps(speaker, ensure_ascii=False), now),
        )
        # Keep the transcript row in sync when minutes are enabled.
        conn.execute(
            "UPDATE minutes_turns SET speaker_id=?, speaker_name=?, speaker_color=?, "
            "speaker_score=?, speaker_source=? WHERE meeting_key=? AND turn_id=?",
            (
                str(speaker.get("id") or ""), name, speaker.get("color") or "",
                speaker.get("score"), speaker.get("source") or "voiceprint",
                key, turn_id,
            ),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return {"meeting_key": key, "turn_id": turn_id, "speaker": speaker,
            "updated_at": now}


def list_speaker_labels(meeting_key: str = "", meeting_id: str = "",
                        db_path=None) -> list[dict]:
    path = Path(db_path) if db_path else _db_path()
    conn = connect(path)
    try:
        if meeting_key:
            rows = conn.execute(
                "SELECT * FROM speaker_labels WHERE meeting_key=? ORDER BY updated_at ASC",
                (str(meeting_key),),
            ).fetchall()
        elif meeting_id:
            rows = conn.execute(
                "SELECT * FROM speaker_labels WHERE meeting_id=? ORDER BY updated_at ASC",
                (str(meeting_id),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM speaker_labels ORDER BY updated_at ASC"
            ).fetchall()
        out = []
        for row in rows:
            out.append({
                "meeting_key": row["meeting_key"],
                "turn_id": row["turn_id"],
                "meeting_id": row["meeting_id"] or "",
                "speaker": json.loads(row["speaker_json"]),
                "updated_at": row["updated_at"] or "",
            })
        return out
    finally:
        conn.close()
