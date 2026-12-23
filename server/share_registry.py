"""单场纪要分享链接注册表：撤销 + 访问统计（SQLite，纯标准库）。

范围
----
只服务 ``/api/host/minutes/share`` 签发的链接：登记一条最小记录、按
``share_id`` 撤销、公开访问时精确计数。**不存明文 token**，只存它的
SHA-256（token 是带 128-bit HMAC 标签的 bearer 凭证，hash 不参与验签）。

存储
----
- 独立数据库文件，与 ``meetings.db`` 同目录（``MEETING_DB`` 指到哪就跟到
  哪；否则 ``<HOST_MINUTES_DIR>``，默认 ``meeting_host/minutes/share_links.db``）；
  ``KUNYU_SHARE_REGISTRY_DB`` 可覆盖。**不改** meetings.db / admin.db 的
  schema，因此没有对既有数据的结构迁移。
- 表 ``share_links``（见 ``_SCHEMA``）：share_id / token_hash / meeting_id /
  created_at_ms / expires_at_ms / created_by / origin / revoked_at_ms /
  visits / last_visit_at_ms；索引 ``idx_share_links_meeting_created``
  支撑“本场按创建时间倒序”的列表。
- ``origin='issued'``：本功能上线后签发的；``origin='adopted'``：升级前
  已发出、首次成功访问时补登记的老链接。老链接的语义统一为
  **“未登记即视为未撤销、仍可访问，首次成功访问补登记”**，不存在第二种
  解释；补登记的 ``created_at_ms`` 是补登记时间，不是真实签发时间。

并发与一致性
------------
每次操作一条短连接（与 admin_db/host.minutes.store 同风格）。访问计数与
撤销都是**单条 SQL**，由 SQLite（WAL + busy_timeout）串行化：

- 同一 token 的并发访问用 ``INSERT .. ON CONFLICT DO UPDATE SET visits+1``
  原子自增，不丢更新；
- 撤销是 ``UPDATE .. WHERE revoked_at_ms IS NULL``；
- 访问与撤销的先后由两条语句的提交顺序决定：先访问则计数 +1 且随后被
  撤销，先撤销则访问语句不命中（0 行）并回 410，不会出现“已撤销但本次
  仍计数”或“计数了却还在服务内容”的状态。

失败语义（不静默空表）
----------------------
任何 sqlite/IO/读写失败都抛 :class:`ShareRegistryError`；调用方必须显式
回 503（管理接口与公开访问都 fail closed），不得当成“没有链接”或
“未撤销”。注册表文件损坏时宁可暂时不服务分享，也不放行可能已撤销的
链接。

迁移与回滚
----------
- 升级：首次使用时 ``CREATE TABLE/INDEX IF NOT EXISTS``；无需搬运旧行。
- 回滚：``git revert`` 对应提交即可——旧版本根本不读这个文件；如需连同
  数据清理，停服后把 ``share_links.db`` / ``-wal`` / ``-shm`` 移到备份
  目录再启动。不删除其它数据库，也不删列/删数据。
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

DB_ENV = "KUNYU_SHARE_REGISTRY_DB"
DB_NAME = "share_links.db"
SHARE_ID_RE = re.compile(r"[0-9a-f]{16}")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS share_links (
    share_id         TEXT PRIMARY KEY,
    token_hash       TEXT NOT NULL UNIQUE,
    meeting_id       TEXT NOT NULL,
    created_at_ms    INTEGER NOT NULL,
    expires_at_ms    INTEGER NOT NULL,
    created_by       TEXT NOT NULL DEFAULT '',
    origin           TEXT NOT NULL DEFAULT 'issued',
    revoked_at_ms    INTEGER,
    visits           INTEGER NOT NULL DEFAULT 0,
    last_visit_at_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_share_links_meeting_created
    ON share_links(meeting_id, created_at_ms DESC);
"""

_VISIT_SQL = """
INSERT INTO share_links (
    share_id, token_hash, meeting_id, created_at_ms, expires_at_ms,
    created_by, origin, visits, last_visit_at_ms
) VALUES (?, ?, ?, ?, ?, '', 'adopted', 1, ?)
ON CONFLICT(token_hash) DO UPDATE SET
    visits = share_links.visits + 1,
    last_visit_at_ms = excluded.last_visit_at_ms
WHERE share_links.revoked_at_ms IS NULL
"""

_init_lock = threading.Lock()


class ShareRegistryError(RuntimeError):
    """注册表不可用（打开/读写/结构校验失败）；调用方不得降级为空表。"""


def db_path() -> Path:
    """注册表文件：显式 env > 与 meetings.db 同目录 > HOST_MINUTES_DIR。"""
    raw = (os.getenv(DB_ENV) or "").strip()
    if raw:
        return Path(raw).expanduser()
    meeting_db = (os.getenv("MEETING_DB") or "").strip()
    if meeting_db:
        return Path(meeting_db).expanduser().parent / DB_NAME
    base = Path(os.getenv("HOST_MINUTES_DIR") or "meeting_host/minutes")
    return base / DB_NAME


def _now_ms(now=None) -> int:
    return int(float(now if now is not None else time.time()) * 1000)


def hash_token(token) -> str:
    """token → 稳定 sha256（注册表唯一键；明文 token 永不落盘）。"""
    return hashlib.sha256(str(token or "").strip().encode("utf-8")).hexdigest()


def _connect() -> sqlite3.Connection:
    path = db_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None)
    except (sqlite3.Error, OSError) as exc:
        raise ShareRegistryError(
            f"分享注册表不可用（打开失败）：{type(exc).__name__}") from exc
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=NORMAL")
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='share_links'").fetchone()
        if table is None:
            # 首次使用/表被外部删除：建表建索引。并发进程同时建表时
            # IF NOT EXISTS + busy_timeout 处理，不会覆盖已有行；拿到锁后
            # 再查一次，避免每个并发请求都重复执行 DDL。
            with _init_lock:
                table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='share_links'").fetchone()
                if table is None:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.executescript(_SCHEMA)
        return conn
    except sqlite3.Error as exc:
        conn.close()
        raise ShareRegistryError(
            f"分享注册表不可用（结构校验失败）：{type(exc).__name__}") from exc


def _read(conn: sqlite3.Connection, token_hash: str):
    return conn.execute(
        "SELECT * FROM share_links WHERE token_hash=?", (token_hash,)
    ).fetchone()


def register(token, meeting_id: str, exp_ms: int, *, created_by: str = "",
             now=None) -> dict:
    """登记一条本次签发的链接；同一 token 重复登记返回已有行（幂等）。"""
    token_hash = hash_token(token)
    now_ms = _now_ms(now)
    conn = _connect()
    try:
        row = _read(conn, token_hash)
        if row is not None:
            return dict(row)
        conn.execute(
            "INSERT INTO share_links (share_id, token_hash, meeting_id, "
            "created_at_ms, expires_at_ms, created_by, origin) "
            "VALUES (?, ?, ?, ?, ?, ?, 'issued')",
            (secrets.token_hex(8), token_hash, meeting_id, now_ms,
             int(exp_ms), str(created_by or "")[:80]),
        )
        row = _read(conn, token_hash)
        if row is None:
            raise ShareRegistryError("登记后读回失败")
        return dict(row)
    except sqlite3.IntegrityError:
        # 并发登记同一 token：另一条连接先插入，读回它即可。
        row = _read(conn, token_hash)
        if row is not None:
            return dict(row)
        raise ShareRegistryError("登记冲突后读回失败")
    except sqlite3.Error as exc:
        raise ShareRegistryError(
            f"分享注册表不可用（登记失败）：{type(exc).__name__}") from exc
    finally:
        conn.close()


def record_visit(token, meeting_id: str, exp_ms: int, *, now=None) -> dict:
    """公开访问的原子“查撤销 + 计数”。

    返回 ``{"allowed": bool, "revoked": bool, "record": dict|None}``。
    未登记的 token（升级前已发出）按“未撤销”放行并补登记（origin='adopted'）。
    """
    token_hash = hash_token(token)
    now_ms = _now_ms(now)
    conn = _connect()
    try:
        # BEGIN IMMEDIATE makes the visit upsert and read-back one write
        # transaction: a concurrent revoke waits until commit, so the response
        # can never observe allowed=True together with revoked=True.
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            _VISIT_SQL,
            (secrets.token_hex(8), token_hash, meeting_id, now_ms,
             int(exp_ms), now_ms),
        )
        row = _read(conn, token_hash)
        if row is None:
            raise ShareRegistryError("访问计数后读回失败")
        record = dict(row)
        conn.execute("COMMIT")
        return {
            "allowed": cursor.rowcount == 1,
            "revoked": record["revoked_at_ms"] is not None,
            "record": record,
        }
    except ShareRegistryError:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    except sqlite3.Error as exc:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise ShareRegistryError(
            f"分享注册表不可用（计数失败）：{type(exc).__name__}") from exc
    finally:
        conn.close()


def is_revoked(token) -> bool:
    """是否已被单条撤销；未登记返回 False（未登记=未撤销）。"""
    token_hash = hash_token(token)
    conn = _connect()
    try:
        row = _read(conn, token_hash)
        return bool(row is not None and row["revoked_at_ms"] is not None)
    except sqlite3.Error as exc:
        raise ShareRegistryError(
            f"分享注册表不可用（撤销状态读取失败）：{type(exc).__name__}") from exc
    finally:
        conn.close()


def list_links(meeting_id: str, limit: int = 50) -> list[dict]:
    """本场已登记链接，按创建时间倒序；空表返回 []（真实空态）。"""
    try:
        limit = max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        limit = 50
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM share_links WHERE meeting_id=? "
            "ORDER BY created_at_ms DESC, share_id DESC LIMIT ?",
            (meeting_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error as exc:
        raise ShareRegistryError(
            f"分享注册表不可用（列表读取失败）：{type(exc).__name__}") from exc
    finally:
        conn.close()


def get_link(share_id: str) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM share_links WHERE share_id=?", (share_id,)
        ).fetchone()
        return dict(row) if row is not None else None
    except sqlite3.Error as exc:
        raise ShareRegistryError(
            f"分享注册表不可用（单条读取失败）：{type(exc).__name__}") from exc
    finally:
        conn.close()


def revoke(share_id: str, meeting_id: str, *, now=None) -> dict:
    """撤销一条链接；重复撤销幂等（保留第一次的 revoked_at）。

    返回 ``{"found", "revoked_now", "already_revoked", "record"}``；
    meeting_id 不匹配视为不存在（不允许跨会议撤销）。
    """
    now_ms = _now_ms(now)
    conn = _connect()
    try:
        cursor = conn.execute(
            "UPDATE share_links SET revoked_at_ms=? "
            "WHERE share_id=? AND meeting_id=? AND revoked_at_ms IS NULL",
            (now_ms, share_id, meeting_id),
        )
        row = conn.execute(
            "SELECT * FROM share_links WHERE share_id=? AND meeting_id=?",
            (share_id, meeting_id),
        ).fetchone()
        if row is None:
            return {"found": False, "revoked_now": False,
                    "already_revoked": False, "record": None}
        record = dict(row)
        revoked_now = cursor.rowcount == 1
        return {"found": True, "revoked_now": revoked_now,
                "already_revoked": not revoked_now, "record": record}
    except sqlite3.Error as exc:
        raise ShareRegistryError(
            f"分享注册表不可用（撤销失败）：{type(exc).__name__}") from exc
    finally:
        conn.close()
