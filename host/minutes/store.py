"""SQLite persistence for meetings and minutes (L0-L3).

One database file holds every meeting run; JSON/JSONL side files are gone.

meeting_host/minutes/meetings.db
  meetings          # 会议信息: 一次运行一行（meeting_key=session 目录名）
  minutes_turns     # L0 append-only finals (one row per turn)
  minutes_items     # L1 decision/action/risk/issue/open_question
  minutes_summaries # L2 rolling per-agenda summaries
  minutes_docs      # L3 structured snapshot + rendered Markdown
  kb_queries        # in-meeting KB questions (keyed by client meeting_id)

Why two keys: `meeting_id` comes from the browser/localStorage and is reused
across every meeting of one client, while `meeting_key` is the session stamp
and identifies exactly one run. Minutes hang off `meeting_key`; the KB keeps
`meeting_id` so a client's资料 and 历史 questions stay together.

The rendered Markdown is still exported next to the database as a delivery
artifact; it is a projection of minutes_docs, not the source of truth.
"""
import json
import os
import re
import sqlite3
import tempfile
import threading
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from utils.logger import logger
from host.minutes.meeting_titles import agenda_titles, first_agenda_title, read_title
from host.minutes.timebase import (
    CST, UTC, meeting_now_iso, parse_stamp, sql_cst_date, sql_start_epoch,
    sql_stamp_epoch, utc_epoch,
)

DB_NAME = "meetings.db"
REASON_MAX = 300

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
    meeting_key     TEXT PRIMARY KEY,
    meeting_id      TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'live',
    started_at      TEXT,
    ended_at        TEXT,
    agenda_json     TEXT NOT NULL DEFAULT '[]',
    meta_json       TEXT NOT NULL DEFAULT '{}',
    processed_turns INTEGER NOT NULL DEFAULT 0,
    session_dir     TEXT NOT NULL DEFAULT '',
    created_at      TEXT,
    updated_at      TEXT
);
-- Director metadata is data, never a control lease or an instruction to replay.
CREATE TABLE IF NOT EXISTS meeting_director (
    meeting_key TEXT PRIMARY KEY REFERENCES meetings(meeting_key),
    version INTEGER NOT NULL DEFAULT 0,
    rundown_id TEXT NOT NULL DEFAULT '',
    plan_json TEXT,
    program_revision INTEGER NOT NULL DEFAULT -1,
    program_json TEXT,
    phase_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_meetings_client ON meetings(meeting_id, updated_at);
CREATE TABLE IF NOT EXISTS minutes_turns (
    meeting_key  TEXT NOT NULL,
    seq          INTEGER NOT NULL,
    turn_id      TEXT NOT NULL,
    t            REAL,
    text         TEXT NOT NULL DEFAULT '',
    agenda_index INTEGER NOT NULL DEFAULT 0,
    agenda_title TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (meeting_key, seq),
    UNIQUE (meeting_key, turn_id)
);
CREATE TABLE IF NOT EXISTS minutes_items (
    meeting_key   TEXT NOT NULL,
    item_id       TEXT NOT NULL,
    type          TEXT NOT NULL DEFAULT '',
    text          TEXT NOT NULL DEFAULT '',
    owner         TEXT NOT NULL DEFAULT '',
    due           TEXT NOT NULL DEFAULT '',
    due_iso       TEXT NOT NULL DEFAULT '',
    due_unparsed  INTEGER NOT NULL DEFAULT 0,
    agenda_index  INTEGER NOT NULL DEFAULT 0,
    evidence_json TEXT NOT NULL DEFAULT '[]',
    raw_json      TEXT NOT NULL DEFAULT '{}',
    updated_at    TEXT,
    PRIMARY KEY (meeting_key, item_id)
);
CREATE TABLE IF NOT EXISTS minutes_summaries (
    meeting_key  TEXT NOT NULL,
    agenda_index INTEGER NOT NULL,
    title        TEXT NOT NULL DEFAULT '',
    summary      TEXT NOT NULL DEFAULT '',
    counts_json  TEXT NOT NULL DEFAULT '{}',
    updated_at   TEXT,
    PRIMARY KEY (meeting_key, agenda_index)
);
CREATE TABLE IF NOT EXISTS minutes_docs (
    meeting_key  TEXT PRIMARY KEY,
    doc_json     TEXT NOT NULL DEFAULT '{}',
    markdown     TEXT NOT NULL DEFAULT '',
    md_name      TEXT NOT NULL DEFAULT '',
    generated_at TEXT
);
CREATE TABLE IF NOT EXISTS kb_queries (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id   TEXT NOT NULL,
    ts           TEXT,
    query        TEXT NOT NULL DEFAULT '',
    top_k        INTEGER NOT NULL DEFAULT 0,
    latency_ms   INTEGER NOT NULL DEFAULT 0,
    refused      INTEGER NOT NULL DEFAULT 0,
    record_json  TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_minutes_turns_key ON minutes_turns(meeting_key, seq);
CREATE INDEX IF NOT EXISTS idx_kb_queries_meeting ON kb_queries(meeting_id, id);
CREATE TRIGGER IF NOT EXISTS normalize_meeting_ended_at
AFTER UPDATE OF ended_at ON meetings
WHEN NEW.ended_at GLOB '[0-9]*' AND NEW.ended_at NOT LIKE '%-%'
BEGIN
    UPDATE meetings SET ended_at=strftime(
        '%Y-%m-%dT%H:%M:%S', CAST(NEW.ended_at AS REAL), 'unixepoch', 'localtime'
    ) WHERE meeting_key=NEW.meeting_key;
END;
"""


def meeting_db_path(root=None) -> Path:
    """`MEETING_DB` wins; otherwise <minutes root>/meetings.db."""
    env = os.getenv("MEETING_DB")
    if env:
        return Path(env)
    base = Path(root or os.getenv("HOST_MINUTES_DIR", "meeting_host/minutes"))
    return base / DB_NAME


def connect(db_path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db(db_path) -> None:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(_SCHEMA)
        # 旧版本把 ended_at 写成 Unix 时间戳字符串，和 ISO 时间混在一起后
        # 列表无法按时间排序，纪要抽屉会把新会议排到旧会议后面。
        conn.execute(
            "UPDATE meetings SET ended_at="
            "strftime('%Y-%m-%dT%H:%M:%S', CAST(ended_at AS REAL), 'unixepoch', 'localtime') "
            "WHERE ended_at GLOB '[0-9]*' AND ended_at NOT LIKE '%-%'"
        )
    finally:
        conn.close()


_INITED = set()
_INIT_LOCK = threading.Lock()


def resolve_db(db_path=None) -> Path:
    """Public alias for `_db`: resolve the path and ensure the schema exists."""
    return _db(db_path)


def _db(db_path=None) -> Path:
    """Resolve the database path and make sure its schema exists."""
    path = Path(db_path) if db_path else meeting_db_path()
    key = str(path)
    with _INIT_LOCK:
        if key not in _INITED:
            init_db(path)
            _INITED.add(key)
    return path


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as fh:
        tmp = Path(fh.name)
        try:
            fh.write(text)
            fh.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def now_iso():
    """辅助时间戳（纪要条目/文档等）：沿用本地墙钟，单表内始终同一口径。"""
    return datetime.now().isoformat(timespec="seconds")


def iso_time(value=None):
    """会议窗口写入：统一 UTC ISO 串（显式 ``+00:00``）。

    历史调用方可能传入旧服务的 CST naive 串或 Unix 时间戳；naive 一律按 CST
    解释。写入点因此只有一种基准（UTC），读侧用偏移是否存在区分新旧行。
    """
    if value is None or value == "":
        return meeting_now_iso()
    when = parse_stamp(value)
    if when is None:
        return meeting_now_iso()
    if when.tzinfo is None:
        when = when.replace(tzinfo=CST)
    return when.astimezone(UTC).isoformat(timespec="seconds")


def _json_load(value, default):
    try:
        data = json.loads(value or "")
    except (TypeError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


# ── meeting registry ─────────────────────────────────────────────

# #511: two engines/brains registering one meeting used to race into two rows
# with the same (meeting_id, started_at second) but different meeting_keys
# (measured 61-196 ms apart in production). `BEGIN IMMEDIATE` serialises the
# check-then-write across threads and processes; this in-process lock only
# avoids churn on the SQLite write lock.
_TOUCH_LOCK = threading.Lock()
_RUN_MATCH_TOLERANCE_SECONDS = 1.0


def _find_run_row(conn, meeting_id, started_iso, own_key):
    """A row already registered for this client meeting_id at the same start.

    Empty meeting_id carries no client identity (scripts/tests may share it),
    so it never matches. New rows store UTC offsets at second precision and
    hit by string equality; legacy CST naive strings are compared by epoch.
    Returns the earliest row (meeting_key sorts by start stamp).
    """
    if not meeting_id:
        return None
    rows = conn.execute(
        "SELECT meeting_key, started_at FROM meetings "
        "WHERE meeting_id=? AND started_at IS NOT NULL AND meeting_key<>? "
        "ORDER BY meeting_key",
        (meeting_id, own_key or ""),
    ).fetchall()
    for row in rows:
        if str(row["started_at"] or "").strip() == started_iso:
            return row
    target = utc_epoch(started_iso)
    if target is None:
        return None
    for row in rows:
        epoch = utc_epoch(row["started_at"])
        if epoch is not None and abs(epoch - target) < _RUN_MATCH_TOLERANCE_SECONDS:
            return row
    return None


def touch_meeting(meeting_key, meeting_id="", agenda=None, status="live",
                  started_at=None, db_path=None, session_dir=None,
                  title=None, registry_root=None):
    """Create the run's row on first use; never reopens or rewrites a finished run.

    #511 idempotency: a second registration for the same client meeting_id whose
    started_at lands in the same second (retry or brain rebuild) reuses the first
    row instead of inserting another meeting_key. Returns the key of the row
    that now represents the run; minutes must hang off that key. Existing
    duplicate rows are left for the #408 phase-2 migration.
    """
    started = iso_time(started_at)
    title_text = _meeting_title(title, meeting_id, registry_root)
    agenda_json = json.dumps(agenda or [], ensure_ascii=False)
    stamp = meeting_now_iso()
    chosen_key = meeting_key
    path = _db(db_path)
    with _TOUCH_LOCK:
        conn = connect(path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = _find_run_row(conn, meeting_id or "", started, meeting_key)
            if existing is not None:
                chosen_key = existing["meeting_key"]
                conn.execute(
                    "UPDATE meetings SET "
                    "status=CASE WHEN status='closed' THEN status ELSE ? END, "
                    "started_at=COALESCE(started_at, ?), "
                    "agenda_json=CASE WHEN ?<>'[]' THEN ? ELSE agenda_json END, "
                    "title=CASE WHEN title<>'' THEN title ELSE ? END, "
                    "updated_at=? WHERE meeting_key=?",
                    (status or "live", started, agenda_json, agenda_json,
                     title_text, stamp, chosen_key),
                )
            else:
                conn.execute(
                    "INSERT INTO meetings (meeting_key, meeting_id, title, status, started_at, "
                    "agenda_json, session_dir, created_at, updated_at) VALUES (?,?,?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(meeting_key) DO UPDATE SET "
                    "status=CASE WHEN meetings.status='closed' THEN meetings.status ELSE excluded.status END, "
                    "started_at=COALESCE(meetings.started_at, excluded.started_at), "
                    "meeting_id=CASE WHEN excluded.meeting_id<>'' THEN excluded.meeting_id "
                    "ELSE meetings.meeting_id END, "
                    "agenda_json=excluded.agenda_json, "
                    "title=CASE WHEN meetings.title<>'' THEN meetings.title ELSE excluded.title END, "
                    "session_dir=CASE WHEN excluded.session_dir<>'' THEN excluded.session_dir "
                    "ELSE meetings.session_dir END, "
                    "updated_at=excluded.updated_at",
                    (meeting_key, meeting_id or "", title_text, status or "live", started,
                     agenda_json, session_dir or "", stamp, stamp),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
    return chosen_key


def _meeting_title(title, meeting_id, registry_root=None):
    """会议标题：显式入参优先，缺省按 meeting_id 只读查注册表；都没有就空串。"""
    text = str(title or "").strip()
    if text:
        return text
    return read_title(meeting_id, registry_root)


def close_meeting(meeting_key, ended_at=None, title=None, db_path=None,
                  ended_reason=None):
    """Close one meeting row; an optional ended_reason goes into meta_json.

    Schema stays unchanged (#600): the reason rides in the existing meta_json,
    so a failed start reads the same from history and from close.
    """
    conn = connect(_db(db_path))
    try:
        if ended_reason is not None:
            row = conn.execute(
                "SELECT meta_json FROM meetings WHERE meeting_key=?",
                (meeting_key,),
            ).fetchone()
            if row is not None:
                meta = _json_load(row["meta_json"], {})
                if not isinstance(meta, dict):
                    meta = {}
                meta["ended_reason"] = str(ended_reason).strip()[:REASON_MAX]
                conn.execute(
                    "UPDATE meetings SET status='closed', ended_at=?, meta_json=?, "
                    "title=CASE WHEN ?<>'' THEN ? ELSE title END, updated_at=? "
                    "WHERE meeting_key=?",
                    (iso_time(ended_at), json.dumps(meta, ensure_ascii=False),
                     title or "", title or "", meeting_now_iso(), meeting_key),
                )
                return
        conn.execute(
            "UPDATE meetings SET status='closed', ended_at=?, "
            "title=CASE WHEN ?<>'' THEN ? ELSE title END, updated_at=? "
            "WHERE meeting_key=?",
            (iso_time(ended_at), title or "", title or "", meeting_now_iso(), meeting_key),
        )
    finally:
        conn.close()


_ROW_COLUMNS = "meeting_key, meeting_id, title, status, started_at, ended_at, meta_json"


def _row_view(row):
    return {key: row[key] for key in (
        "meeting_key", "meeting_id", "title", "status", "started_at",
        "ended_at", "meta_json")}


def close_meeting_row_by_ref(ref, *, ended_reason="manual_close", db_path=None):
    """Close a meeting row that has no registry instance (#600).

    Exact ``meeting_key`` wins. Otherwise a unique live row for ``meeting_id``
    is closed; several live rows for one id are reported as ambiguous. A row
    that is already closed comes back untouched (idempotent close).

    Returns ``{"row": {...}, "closed": bool}``, ``{"ambiguous": [meeting_key]}``
    when one id maps to several live runs, or ``None`` when no row exists.
    """
    ref = str(ref or "").strip()
    if not ref:
        return None
    path = _db(db_path)
    if not path.exists():
        return None
    conn = connect(path)
    try:
        row = conn.execute(
            f"SELECT {_ROW_COLUMNS} FROM meetings WHERE meeting_key=? LIMIT 1",
            (ref,),
        ).fetchone()
        if row is None:
            live = conn.execute(
                f"SELECT {_ROW_COLUMNS} FROM meetings "
                "WHERE meeting_id=? AND status='live'", (ref,)).fetchall()
            if len(live) > 1:
                return {"ambiguous": [item["meeting_key"] for item in live]}
            row = live[0] if live else conn.execute(
                f"SELECT {_ROW_COLUMNS} FROM meetings WHERE meeting_id=? "
                f"ORDER BY {sql_stamp_epoch('updated_at')} DESC, meeting_key DESC LIMIT 1",
                (ref,),
            ).fetchone()
        if row is None:
            return None
        if row["status"] == "closed":
            return {"row": _row_view(row), "closed": False}
        meta = _json_load(row["meta_json"], {})
        if not isinstance(meta, dict):
            meta = {}
        reason = str(ended_reason or "").strip()[:REASON_MAX]
        if reason:
            meta["ended_reason"] = reason
        stamp = meeting_now_iso()
        conn.execute(
            "UPDATE meetings SET status='closed', ended_at=COALESCE(ended_at, ?), "
            "meta_json=?, updated_at=? WHERE meeting_key=? AND status<>'closed'",
            (stamp, json.dumps(meta, ensure_ascii=False), stamp, row["meeting_key"]),
        )
        closed = conn.execute(
            f"SELECT {_ROW_COLUMNS} FROM meetings WHERE meeting_key=?",
            (row["meeting_key"],),
        ).fetchone()
        return {"row": _row_view(closed or row), "closed": True}
    finally:
        conn.close()


def reconcile_interrupted_meetings(db_path=None, cutoff=None):
    """收口上一个进程遗留的 live 行。

    会议状态在 SQLite 里是业务真身，但进程崩溃/重启后没人会把 status 从
    live 改成 closed，列表会永远显示“进行中”。启动时只处理本次进程启动
    之前更新的行，避免误伤另一个仍在运行的实例。

    旧行 updated_at 是 CST 墙钟、新行是 UTC+偏移，必须按时间戳语义比较；
    字符串比较在跨格式时会偏 8 小时。

    返回收口的行数。永不抛出到启动流程。
    """
    cutoff_dt = parse_stamp(cutoff) if cutoff else datetime.now(UTC)
    if cutoff_dt is None:
        cutoff_dt = datetime.now(UTC)
    if cutoff_dt.tzinfo is None:
        cutoff_dt = cutoff_dt.replace(tzinfo=CST)
    cutoff_ts = cutoff_dt.timestamp()
    count = 0
    try:
        conn = connect(_db(db_path))
        try:
            rows = conn.execute(
                "SELECT meeting_key, meta_json, updated_at FROM meetings "
                "WHERE status='live'"
            ).fetchall()
            ts = meeting_now_iso()
            for row in rows:
                updated = utc_epoch(row["updated_at"])
                if updated is not None and updated >= cutoff_ts:
                    continue
                meta = _json_load(row["meta_json"], {})
                meta["ended_reason"] = "process_restart"
                conn.execute(
                    "UPDATE meetings SET status='closed', "
                    "ended_at=COALESCE(ended_at, ?), meta_json=?, updated_at=? "
                    "WHERE meeting_key=? AND status='live'",
                    (ts, json.dumps(meta, ensure_ascii=False), ts, row["meeting_key"]),
                )
                count += 1
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("[MINUTES] reconcile live meetings failed: %s", exc)
    return count


def meeting_id_for_session(session_dir, db_path=None):
    """Resume helper: the client meeting_id recorded for this session dir."""
    if not session_dir:
        return ""
    try:
        conn = connect(_db(db_path))
    except Exception:
        return ""
    try:
        row = conn.execute(
            "SELECT meeting_id FROM meetings WHERE session_dir=? "
            f"ORDER BY {sql_stamp_epoch('updated_at')} DESC LIMIT 1", (str(session_dir),)
        ).fetchone()
        return row["meeting_id"] if row else ""
    finally:
        conn.close()


def list_meetings(limit=30, db_path=None):
    """Newest first; includes rendered markdown size and file name."""
    conn = connect(_db(db_path))
    try:
        rows = conn.execute(
            "SELECT m.meeting_key, m.meeting_id, m.title, m.status, m.started_at, "
            "m.ended_at, m.updated_at, m.agenda_json, d.md_name, length(d.markdown) AS size, "
            "d.generated_at FROM meetings m "
            "LEFT JOIN minutes_docs d ON d.meeting_key=m.meeting_key "
            "WHERE m.status='closed' OR d.md_name IS NOT NULL "
            f"ORDER BY COALESCE({sql_stamp_epoch('m.ended_at')}, "
            f"{sql_stamp_epoch('m.updated_at')}) DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


_MINUTES_DOC_COLUMNS = (
    "m.meeting_key, m.meeting_id, m.title, m.status, m.started_at, "
    "m.ended_at, m.updated_at, m.created_at, m.agenda_json, d.md_name, "
    "length(d.markdown) AS size, d.generated_at"
)
# 一份“真纪要”必须有文件名和正文。排序键必须与 host_routes._minutes_stamp 一致：
# 结束时间 → 纪要生成时间 → 开始时间 → 更新时间；否则目录的 latest 与正文接口会各说各话。
_MINUTES_DOC_EPOCH = (
    "COALESCE("
    f"{sql_stamp_epoch('m.ended_at')}, {sql_stamp_epoch('d.generated_at')},"
    f" {sql_start_epoch('m.started_at', 'm.ended_at', 'm.created_at')},"
    f" {sql_stamp_epoch('m.updated_at')})"
)
_MINUTES_DOC_FROM = "FROM meetings m JOIN minutes_docs d ON d.meeting_key=m.meeting_key"
_MINUTES_DOC_NAMED = "d.md_name IS NOT NULL AND d.md_name <> ''"
_MINUTES_DOC_BODY = "TRIM(d.markdown) <> ''"
_MINUTES_DOC_WHERE = f"WHERE {_MINUTES_DOC_NAMED} AND {_MINUTES_DOC_BODY}"
_MINUTES_DOC_ORDER = f"ORDER BY {_MINUTES_DOC_EPOCH} DESC, m.meeting_key DESC"
_MINUTES_DOC_SOURCE = f"{_MINUTES_DOC_FROM} {_MINUTES_DOC_WHERE} {_MINUTES_DOC_ORDER}"
# q 的日期口径与 _minutes_item 的 date 字段相同（CST 墙钟日期）。
_MINUTES_DOC_DATE = sql_cst_date(_MINUTES_DOC_EPOCH)
# 只查目录字段：%/_ 是字面值，不对正文或整段议程 JSON 做模糊匹配。
_MINUTES_Q_FILTER = (
    "instr(lower(m.title), ?) > 0"
    " OR instr(lower(m.meeting_id), ?) > 0"
    f" OR instr({_MINUTES_DOC_DATE}, ?) > 0"
    " OR minutes_title_match(m.title, m.meeting_id, m.agenda_json)"
)


def _minutes_date_needle(needle):
    """仅日期列把 YYYYMMDD / YYYY/MM/DD 转为展示格式，其余列保留字面值。"""
    if re.fullmatch(r"[0-9]{8}|[0-9]{4}/[0-9]{2}/[0-9]{2}", needle):
        digits = needle.replace("/", "")
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    return needle


def list_minutes_docs(limit=30, db_path=None):
    """只有真正生成了纪要的会议，按会议时间倒序。

    库里大量“关会但没有纪要”的测试/空场次行 updated_at 很新，如果先按
    meetings 取前 N 条再过滤，它们会把真正有纪要的会议挤出窗口。
    """
    conn = connect(_db(db_path))
    try:
        rows = conn.execute(
            f"SELECT {_MINUTES_DOC_COLUMNS} {_MINUTES_DOC_SOURCE} LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def minutes_title_matcher(needle, registry_root=None):
    """q 的标题口径（纪要目录与会议历史共用，见 #486/#491）。

    库标题为空时读注册表 title；议程只认各议程项的 ``title``，不拿嘉宾/备注等
    字段当标题。返回 ``(title_match, registry_title)``；``title_match(title,
    meeting_id, agenda_json)`` 可直接注册为 SQLite 函数。
    """
    needle = str(needle or "").strip().lower()

    @lru_cache(maxsize=4096)
    def registry_title(mid):
        # 沿用 #380 的 ID 校验和只读缓存；不按会议名或相邻场次猜测缺失的 ID。
        return read_title(mid, registry_root)

    def title_match(title, mid, raw):
        if not (title or "").strip() and needle in registry_title(mid).lower():
            return True
        return any(needle in t.lower() for t in agenda_titles(raw))

    return title_match, registry_title


def find_minutes_docs(query, db_path=None, *, registry_root=None):
    """先匹配整份目录，再由调用方按文件去重、截取；不预先限制为最近 30 份。"""
    needle = str(query or "").strip().lower()
    if not needle:
        return []

    title_match, registry_title = minutes_title_matcher(needle, registry_root)

    conn = connect(_db(db_path))
    try:
        conn.create_function("minutes_title_match", 3, title_match)
        # CASE 短路：只有目录命中才检查正文非空，避免搜不到词也扫描所有正文。
        rows = conn.execute(
            f"SELECT {_MINUTES_DOC_COLUMNS} {_MINUTES_DOC_FROM} "
            f"WHERE {_MINUTES_DOC_NAMED} AND CASE WHEN {_MINUTES_Q_FILTER} "
            f"THEN {_MINUTES_DOC_BODY} ELSE 0 END {_MINUTES_DOC_ORDER}",
            (needle, needle, _minutes_date_needle(needle)),
        )
        result = []
        for record in rows:
            row = dict(record)
            if not (row["title"] or "").strip():
                row["title"] = (registry_title(row["meeting_id"])
                                or first_agenda_title(row["agenda_json"]))
            result.append(row)
        return result
    finally:
        conn.close()


def count_minutes_docs(db_path=None):
    """真纪要份数（按文件名去重）；给列表页的“共 N 份”口径。"""
    conn = connect(_db(db_path))
    try:
        row = conn.execute(
            "SELECT COUNT(DISTINCT d.md_name) AS n "
            f"{_MINUTES_DOC_FROM} {_MINUTES_DOC_WHERE}"
        ).fetchone()
        return int((row["n"] if row else 0) or 0)
    finally:
        conn.close()


def latest_minutes_doc(db_path=None):
    """最新一份真纪要：与 list_minutes_docs 的首项同一查询、同一排序。

    GET /api/host/minutes 不带 file、或 meeting_id 为共享键 default 时只认这份；
    查不到就由调用方 404，绝不按 meeting_id 退回任意旧纪要。
    """
    conn = connect(_db(db_path))
    try:
        row = conn.execute(
            f"SELECT {_MINUTES_DOC_COLUMNS}, d.markdown {_MINUTES_DOC_SOURCE} LIMIT 1"
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


# ── KB question log ──────────────────────────────────────────────

def log_kb_query(meeting_id, record, db_path=None):
    conn = connect(_db(db_path))
    try:
        conn.execute(
            "INSERT INTO kb_queries (meeting_id, ts, query, top_k, latency_ms, refused, "
            "record_json) VALUES (?,?,?,?,?,?,?)",
            (
                meeting_id,
                str(record.get("ts") or record.get("time") or now_iso()),
                str(record.get("query") or record.get("question") or "")[:2000],
                int(record.get("top_k") or 0),
                int(record.get("latency_ms") or 0),
                1 if record.get("refused") else 0,
                json.dumps(record, ensure_ascii=False),
            ),
        )
    finally:
        conn.close()


def read_kb_queries(meeting_id, limit=200, db_path=None):
    conn = connect(_db(db_path))
    try:
        rows = conn.execute(
            "SELECT record_json FROM kb_queries WHERE meeting_id=? ORDER BY id DESC LIMIT ?",
            (meeting_id, int(limit)),
        ).fetchall()
        return [_json_load(r["record_json"], {}) for r in reversed(rows)]
    finally:
        conn.close()


class MinutesStore:
    def __init__(self, root, session_dir=None, meeting_id="default", db_path=None,
                 registry_root=None):
        self.root = Path(root)
        self.meeting_id = str(meeting_id or "default")
        # Meeting titles live in the instance registry, not in this db (read-only there).
        self.registry_root = registry_root
        self.session_dir = Path(session_dir) if session_dir else self.root / (
            datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-structured"
        )
        # One run per session dir: the client meeting_id is reused across meetings.
        self.meeting_key = self.session_dir.name
        self.db_path = Path(db_path) if db_path else meeting_db_path(self.root)
        self.markdown_path = self.session_dir / "minutes.md"
        self._lock = threading.Lock()
        self._inited = False

    # ── plumbing ─────────────────────────────────────────────
    def ensure(self):
        with self._lock:
            if not self._inited:
                init_db(self.db_path)
                _INITED.add(str(self.db_path))
                self._inited = True

    def touch_meeting(self, agenda=None, status="live", started_at=None, title=None):
        self.ensure()
        key = touch_meeting(
            self.meeting_key, self.meeting_id, agenda, status,
            started_at, str(self.db_path), str(self.session_dir),
            title=title, registry_root=self.registry_root,
        )
        # #511: a duplicate registration inside the same second reuses the row
        # that already exists; minutes must follow that key, not the fresh one.
        if key and key != self.meeting_key:
            self.meeting_key = key

    def key_for_meeting_id(self):
        """Latest run of this client's meeting_id (KB bridge helper)."""
        self.ensure()
        conn = connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT meeting_key FROM meetings WHERE meeting_id=? "
                f"ORDER BY {sql_stamp_epoch('updated_at')} DESC LIMIT 1", (self.meeting_id,)
            ).fetchone()
            return row["meeting_key"] if row else ""
        finally:
            conn.close()

    # ── L0 turns ─────────────────────────────────────────────
    def append_turn(self, turn):
        self.ensure()
        with self._lock:
            conn = connect(self.db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                exists = conn.execute(
                    "SELECT 1 FROM minutes_turns WHERE meeting_key=? AND turn_id=?",
                    (self.meeting_key, str(turn.get("turn_id"))),
                ).fetchone()
                if exists:
                    conn.execute("COMMIT")
                    return
                seq = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM minutes_turns WHERE meeting_key=?",
                    (self.meeting_key,),
                ).fetchone()[0]
                conn.execute(
                    "INSERT INTO minutes_turns "
                    "(meeting_key, seq, turn_id, t, text, agenda_index, agenda_title) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (
                        self.meeting_key, seq, str(turn.get("turn_id")),
                        float(turn.get("t") or 0), str(turn.get("text") or ""),
                        int(turn.get("agenda_index") or 0),
                        str(turn.get("agenda_title") or ""),
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def load_turns(self):
        self.ensure()
        conn = connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT turn_id, t, text, agenda_index, agenda_title FROM minutes_turns "
                "WHERE meeting_key=? ORDER BY seq",
                (self.meeting_key,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # ── L1 ledger ────────────────────────────────────────────
    def load_ledger(self):
        self.ensure()
        conn = connect(self.db_path)
        try:
            meeting = conn.execute(
                "SELECT processed_turns, updated_at FROM meetings WHERE meeting_key=?",
                (self.meeting_key,),
            ).fetchone()
            rows = conn.execute(
                "SELECT * FROM minutes_items WHERE meeting_key=? ORDER BY updated_at, item_id",
                (self.meeting_key,),
            ).fetchall()
            return {
                "version": 1,
                "meeting_id": self.meeting_id,
                "updated_at": meeting["updated_at"] if meeting else None,
                "processed_turns": meeting["processed_turns"] if meeting else 0,
                "items": [self._item_from_row(r) for r in rows],
            }
        finally:
            conn.close()

    @staticmethod
    def _item_from_row(row):
        item = {
            "id": row["item_id"],
            "type": row["type"],
            "text": row["text"],
            "owner": row["owner"],
            "due": row["due"],
            "due_iso": row["due_iso"],
            "due_unparsed": bool(row["due_unparsed"]),
            "agenda_index": row["agenda_index"],
            "evidence": _json_load(row["evidence_json"], []),
        }
        raw = _json_load(row["raw_json"], {})
        for key, value in raw.items():
            item.setdefault(key, value)
        return item

    def save_ledger(self, items, extra=None):
        self.ensure()
        extra = dict(extra or {})
        processed = int(extra.pop("processed_turns", 0) or 0)
        items = [x for x in (items or []) if isinstance(x, dict) and x.get("id")]
        meta = {k: v for k, v in extra.items() if k != "processed_turns"}
        with self._lock:
            conn = connect(self.db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM minutes_items WHERE meeting_key=?", (self.meeting_key,))
                for item in items:
                    raw = {k: v for k, v in item.items()
                           if k not in ("id", "type", "text", "owner", "due",
                                        "due_iso", "due_unparsed", "agenda_index", "evidence")}
                    conn.execute(
                        "INSERT INTO minutes_items (meeting_key, item_id, type, text, owner, "
                        "due, due_iso, due_unparsed, agenda_index, evidence_json, raw_json, "
                        "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            self.meeting_key, str(item.get("id")), str(item.get("type") or ""),
                            str(item.get("text") or ""), str(item.get("owner") or ""),
                            str(item.get("due") or ""), str(item.get("due_iso") or ""),
                            1 if item.get("due_unparsed") else 0,
                            int(item.get("agenda_index") or 0),
                            json.dumps(item.get("evidence") or [], ensure_ascii=False),
                            json.dumps(raw, ensure_ascii=False), now_iso(),
                        ),
                    )
                row = conn.execute(
                    "SELECT meta_json FROM meetings WHERE meeting_key=?",
                    (self.meeting_key,),
                ).fetchone()
                merged = _json_load(row["meta_json"], {}) if row else {}
                merged.update(meta)
                conn.execute(
                    "UPDATE meetings SET processed_turns=?, meta_json=?, updated_at=? "
                    "WHERE meeting_key=?",
                    (processed, json.dumps(merged, ensure_ascii=False), meeting_now_iso(),
                     self.meeting_key),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    # ── L2 summaries ─────────────────────────────────────────
    def load_summaries(self):
        self.ensure()
        conn = connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM minutes_summaries WHERE meeting_key=? ORDER BY agenda_index",
                (self.meeting_key,),
            ).fetchall()
            out = {}
            for row in rows:
                out[str(row["agenda_index"])] = {
                    "agenda_index": row["agenda_index"],
                    "title": row["title"],
                    "summary": row["summary"],
                    "counts": _json_load(row["counts_json"], {}),
                    "updated_at": row["updated_at"],
                }
            return out
        finally:
            conn.close()

    def save_summaries(self, summaries):
        self.ensure()
        with self._lock:
            conn = connect(self.db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM minutes_summaries WHERE meeting_key=?",
                             (self.meeting_key,))
                for key, entry in (summaries or {}).items():
                    entry = dict(entry or {})
                    try:
                        index = int(entry.get("agenda_index", key))
                    except (TypeError, ValueError):
                        index = 0
                    conn.execute(
                        "INSERT INTO minutes_summaries (meeting_key, agenda_index, title, "
                        "summary, counts_json, updated_at) VALUES (?,?,?,?,?,?)",
                        (
                            self.meeting_key, index, str(entry.get("title") or ""),
                            str(entry.get("summary") or ""),
                            json.dumps(entry.get("counts") or {}, ensure_ascii=False),
                            str(entry.get("updated_at") or now_iso()),
                        ),
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    # ── L3 snapshot + export ─────────────────────────────────
    def load_minutes(self):
        self.ensure()
        conn = connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT doc_json FROM minutes_docs WHERE meeting_key=?", (self.meeting_key,)
            ).fetchone()
            return _json_load(row["doc_json"], {}) if row else {}
        finally:
            conn.close()

    def save_minutes(self, doc):
        self.ensure()
        meeting = (doc or {}).get("meeting") or {}
        agenda = (doc or {}).get("agenda") or []
        ended = iso_time(meeting.get("closed_at") or meeting.get("ended_at")
                         or (doc or {}).get("generated_at"))
        # 标题来源：doc 自带 > 注册表（只读）；注册表只填空，不覆盖库里已有的非空值。
        doc_title = str(meeting.get("title") or "").strip()
        derived_title = "" if doc_title else read_title(self.meeting_id, self.registry_root)
        with self._lock:
            conn = connect(self.db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                # A retried "结束并出纪要" must not drop operator action edits
                # (#326): carry the overlay over when the new snapshot has none.
                new_doc = dict(doc or {})
                if "actions_json" not in new_doc:
                    prev = conn.execute(
                        "SELECT doc_json FROM minutes_docs WHERE meeting_key=?",
                        (self.meeting_key,),
                    ).fetchone()
                    old_doc = _json_load(prev["doc_json"], {}) if prev else {}
                    if isinstance(old_doc.get("actions_json"), dict):
                        new_doc["actions_json"] = old_doc["actions_json"]
                conn.execute(
                    "INSERT INTO minutes_docs (meeting_key, doc_json, generated_at) "
                    "VALUES (?,?,?) ON CONFLICT(meeting_key) DO UPDATE SET "
                    "doc_json=excluded.doc_json, generated_at=excluded.generated_at",
                    (self.meeting_key, json.dumps(new_doc, ensure_ascii=False),
                     str((doc or {}).get("generated_at") or now_iso())),
                )
                conn.execute(
                    "UPDATE meetings SET status='closed', ended_at=?, "
                    "title=CASE WHEN ?<>'' THEN ? "
                    "WHEN title<>'' THEN title ELSE ? END, agenda_json=?, "
                    "meeting_id=CASE WHEN ?<>'' THEN ? ELSE meeting_id END, updated_at=? "
                    "WHERE meeting_key=?",
                    (ended, doc_title, doc_title, derived_title,
                     json.dumps(agenda, ensure_ascii=False),
                     self.meeting_id, self.meeting_id, meeting_now_iso(), self.meeting_key),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def write_markdown(self, text, md_name=None):
        """Store rendered Markdown and export one copy into the session dir."""
        self.ensure()
        md_name = md_name or self.markdown_path.name
        atomic_write(self.markdown_path, text)
        with self._lock:
            conn = connect(self.db_path)
            try:
                conn.execute(
                    "INSERT INTO minutes_docs (meeting_key, markdown, md_name) VALUES (?,?,?) "
                    "ON CONFLICT(meeting_key) DO UPDATE SET markdown=excluded.markdown, "
                    "md_name=excluded.md_name",
                    (self.meeting_key, text, md_name),
                )
            finally:
                conn.close()
        return self.markdown_path

    def load_markdown(self, md_name=None):
        self.ensure()
        conn = connect(self.db_path)
        try:
            if md_name:
                row = conn.execute(
                    "SELECT markdown FROM minutes_docs WHERE md_name=? "
                    "ORDER BY generated_at DESC LIMIT 1", (md_name,)
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT markdown FROM minutes_docs WHERE meeting_key=?",
                    (self.meeting_key,),
                ).fetchone()
            return row["markdown"] if row else ""
        finally:
            conn.close()


def lookup_markdown(md_name=None, meeting_id=None, db_path=None):
    conn = connect(_db(db_path))
    try:
        if md_name:
            row = conn.execute(
                "SELECT markdown FROM minutes_docs WHERE md_name=? "
                "ORDER BY generated_at DESC LIMIT 1", (md_name,)
            ).fetchone()
        elif meeting_id:
            row = conn.execute(
                "SELECT d.markdown FROM minutes_docs d JOIN meetings m "
                "ON m.meeting_key=d.meeting_key WHERE m.meeting_id=? "
                "ORDER BY d.generated_at DESC LIMIT 1", (meeting_id,)
            ).fetchone()
        else:
            # 与 list_minutes_docs / latest_minutes_doc 同源；缺省也不能退回任意旧纪要。
            row = conn.execute(
                f"SELECT d.markdown {_MINUTES_DOC_SOURCE} LIMIT 1"
            ).fetchone()
        return row["markdown"] if row else ""
    finally:
        conn.close()


def new_session_paths(root, stamp=None):
    """Pick a non-colliding pair of root Markdown and structured session dir."""
    root = Path(root)
    stamp = stamp or datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    markdown = root / f"{stamp}.md"
    suffix = 2
    while markdown.exists():
        markdown = root / f"{stamp}-{suffix}.md"
        suffix += 1
    session = root / f"{stamp}-structured"
    suffix = 2
    while session.exists():
        session = root / f"{stamp}-structured-{suffix}"
        suffix += 1
    return markdown, session
