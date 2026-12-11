"""会议历史只读 API（``/api/history/*``）。

两件事：列出历史会议、按单场会议读纪要。数据只来自
``host/minutes/store.py`` 的 SQLite（``meetings`` + ``minutes_docs``），不依赖
内存里的 brain，也不触发主持/渲染/播报任何动作。

身份口径（关键）
----------------
``meetings`` 里有两个身份列，语义不同：

- ``meeting_key``：一次运行的 session 目录名（``YYYYMMDD-HHMMSS-micro-structured``），
  每次运行唯一，列表里的“一场”按它区分。
- ``meeting_id``：服务端权威 instance_id（brain 传入），同一客户端可能跨场复用。

对外 ``instance_id`` 取 ``meeting_id`` 优先、为空时回退 ``meeting_key``；列表同时
返回 ``meeting_key``，页面按行打开纪要时用它精确定位。详情
``GET /api/history/meetings/<id>`` 先按 ``meeting_key`` 精确命中；未命中时再按
``meeting_id``：恰好一场才返回，≥2 场返回 409 ``ambiguous_instance_id``（带候选
key），0 场 404。不做“取最近一场”的静默回落。

安全
----
- 只返回元信息、纪要正文与可再次查询的 ``minutes_ref``（文件名 basename）；
  不返回 ``session_dir``、服务器目录、绝对路径或磁盘路径。
- 配了控制令牌时与 ``/api/host/*`` 同源校验（复用
  ``server/show_routes._authorized``）；响应一律 ``Cache-Control: no-store``。
- 日志只记会议 id 与长度，不打印 markdown 正文。
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import re
import threading
from datetime import date as date_cls
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, List, Optional, Tuple

from aiohttp import web

from host.minutes.store import connect, init_db, meeting_db_path

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200             # 单页上限；limit=0 表示取上限（total 仍准确）
EXPORT_MAX_ROWS = 20_000    # CSV 单次导出硬上限；到限回 X-Kunyu-Export-Truncated: 1
MAX_MARKDOWN_CHARS = 200_000
MAX_QUERY_CHARS = 200
MAX_INSTANCE_ID_CHARS = 128
INSTANCE_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,%d}" % MAX_INSTANCE_ID_CHARS)
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

HISTORY_DB = web.AppKey("history_db", object)
HISTORY_AUTH = web.AppKey("history_authorized", object)

_NO_STORE = {"Cache-Control": "no-store"}

_INIT_LOCK = threading.Lock()
_INITED: set = set()


# ── 公共辅助 ────────────────────────────────────────────────
def _json(payload: Any, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers=_NO_STORE)


def _error(status: int, message: str, code: str = "") -> web.Response:
    body: Dict[str, Any] = {"message": message}
    if code:
        body["code"] = code
    return _json(body, status)


def _unauthorized() -> web.Response:
    return _error(401, "invalid control token", "unauthorized")


def _is_authorized(request: web.Request) -> bool:
    """默认开放（与 host 路由一致）；配了令牌时复用 show 路由的校验。"""
    checker = request.app.get(HISTORY_AUTH)
    if checker is not None:
        try:
            return bool(checker(request))
        except Exception:  # noqa: BLE001 - 校验器异常按未授权处理
            return False
    try:
        from server.show_routes import _authorized as show_checker  # noqa: PLC0415
    except Exception:  # 模块缺失不影响历史接口
        return True
    return bool(show_checker(request))


def _ensure_db(db_path: Path) -> Path:
    """确保 schema 存在；按路径缓存，避免每个请求都跑一遍 executescript。"""
    key = str(db_path)
    with _INIT_LOCK:
        if key not in _INITED:
            init_db(db_path)
            _INITED.add(key)
    return db_path


def _db_path(request: web.Request) -> Path:
    override = request.app.get(HISTORY_DB)
    if override is not None:
        return _ensure_db(Path(override))
    return _ensure_db(meeting_db_path())


# ── 字段容错 ────────────────────────────────────────────────
def _parse_when(raw: Any) -> Optional[datetime]:
    """ISO 串 / Unix 时间戳串 → naive datetime；解析不了返回 None。"""
    text = str(raw or "").strip()
    if not text:
        return None
    if text.replace(".", "", 1).isdigit():
        try:
            return datetime.fromtimestamp(float(text))
        except (TypeError, ValueError, OSError, OverflowError):
            return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        value = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if value.tzinfo is not None:
        value = value.astimezone().replace(tzinfo=None)
    return value


def _duration_seconds(started_at: Any, ended_at: Any) -> Optional[int]:
    started = _parse_when(started_at)
    ended = _parse_when(ended_at)
    if started is None or ended is None:
        return None
    return max(0, int((ended - started).total_seconds()))


def _doc_ref(md_name: Any) -> Optional[str]:
    """纪要标识只给 basename（不泄露 session 目录/相对路径）。"""
    text = str(md_name or "").strip().replace("\\", "/")
    if not text:
        return None
    name = PurePosixPath(text).name
    return name[:200] or None


def _first_agenda_title(agenda_json: Any) -> str:
    """称号补全：``meetings.title`` 为空时用议程第一项标题（不是另造标题）。"""
    import json  # noqa: PLC0415 - 仅此一处用到

    try:
        data = json.loads(str(agenda_json or ""))
    except (TypeError, ValueError):
        return ""
    if not isinstance(data, list):
        return ""
    for item in data:
        title = item.get("title") if isinstance(item, dict) else item
        text = str(title or "").strip()
        if text:
            return text[:120]
    return ""


_HOST_KEYS = ("host", "host_name", "presenter", "主持人")


def _host_recorded(conn) -> bool:
    """库里是否真的写过主持人字段：没有就不启用筛选（明确降级，不假造）。

    ``meetings.meta_json`` 是自由 JSON；用 LIKE 只做存在性探测，真正筛选在
    :func:`_where_clause` 里用 json_extract 精确比较。
    """
    patterns = [f'%"{key}":%' for key in _HOST_KEYS]
    sql = ("SELECT 1 FROM meetings WHERE "
           + " OR ".join(["meta_json LIKE ?"] * len(patterns)) + " LIMIT 1")
    return conn.execute(sql, patterns).fetchone() is not None


def _meeting_host(meta_json: Any) -> Optional[str]:
    """主持人：只认 ``meetings.meta_json`` 里显式写入的字段（当前没有写入口）。

    不拿 ``meeting_id``/议程发言人冒充主持人；没写入就返回 None，页面据此
    禁用筛选并标「主持人未记录」，报告记「需会议开始时写入 actor」。
    后续读取点：会议开始时写入 ``meeting_registry`` 的 host 字段（另一个会话
    正在接 prepare/start；registry 有字段后在这里加一条读取即可）。
    """
    import json  # noqa: PLC0415 - 仅此一处用到

    try:
        data = json.loads(str(meta_json or "{}"))
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    for key in _HOST_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:120]
    return None


def _meeting_item(row: Dict[str, Any]) -> Dict[str, Any]:
    meeting_key = str(row.get("meeting_key") or "")
    # 对外 instance_id：服务端权威 meeting_id 优先；历史/测试行可能为空，回退 key。
    instance_id = str(row.get("meeting_id") or "").strip() or meeting_key
    started_at = str(row.get("started_at") or "")
    ended_at = str(row.get("ended_at") or "")
    md_size = int(row.get("md_size") or 0)
    has_minutes = md_size > 0
    title = str(row.get("title") or "").strip() or _first_agenda_title(row.get("agenda_json"))
    minute_ref = _doc_ref(row.get("md_name"))
    if has_minutes and minute_ref is None:
        minute_ref = instance_id
    return {
        "instance_id": instance_id,
        "meeting_key": meeting_key,
        "title": title,
        "started_at": started_at,
        "ended_at": ended_at,
        "state": str(row.get("status") or ""),
        "duration_seconds": _duration_seconds(started_at, ended_at),
        "has_minutes": has_minutes,
        "minutes_ref": minute_ref if has_minutes else None,
        "host": _meeting_host(row.get("meta_json")),
    }


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _where_clause(q: str, day: str, host: str = "") -> Tuple[str, List[Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if host:
        # meta_json 是自由 JSON；CASE 先挡损坏行，避免一条坏数据让整表 500。
        expr = " OR ".join(
            "(CASE WHEN json_valid(m.meta_json) THEN"
            f" json_extract(m.meta_json, '$.\"{key}\"') END) = ?"
            for key in _HOST_KEYS
        )
        clauses.append("(" + expr + ")")
        params.extend([host] * len(_HOST_KEYS))
    if q:
        pattern = "%" + _escape_like(q) + "%"
        # 标题补全来自 agenda_json，所以搜索同时覆盖标题列与议程（否则界面
        # 显示了“议程标题”却搜不到，语义不一致）。
        clauses.append("(m.title LIKE ? ESCAPE '\\' OR m.agenda_json LIKE ? ESCAPE '\\')")
        params.extend([pattern, pattern])
    if day:
        clauses.append("substr(m.started_at, 1, 10) = ?")
        params.append(day)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _query_context(conn, q: str, day: str, host: str):
    """返回 (where, params, host_recorded, host_filter_applied)。

    库里没有主持人数据时，``host`` 筛选不生效（避免把“未记录”误报成“没有会议”），
    显式通过 ``host_recorded``/``host_filter_applied`` 告诉调用方。
    """
    recorded = _host_recorded(conn)
    applied = bool(host) and recorded
    where, params = _where_clause(q, day, host if applied else "")
    return where, params, recorded, applied


def _int_param(request: web.Request, name: str, default: int, low: int, high: int) -> int:
    raw = request.query.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"{name} 必须是整数") from exc
    return max(low, min(high, value))


def _valid_day(text: str) -> bool:
    if not DATE_RE.fullmatch(text):
        return False
    try:
        date_cls.fromisoformat(text)
    except ValueError:
        return False
    return True


# ── 查询（同步，一律放到线程里跑） ─────────────────────────────
_SELECT = (
    "SELECT m.meeting_id, m.meeting_key, m.title, m.status, m.started_at, m.ended_at,"
    " m.updated_at, m.agenda_json, m.meta_json, d.md_name, d.generated_at,"
    " length(d.markdown) AS md_size"
    " FROM meetings m LEFT JOIN minutes_docs d ON d.meeting_key = m.meeting_key"
)
_ORDER = (" ORDER BY COALESCE(NULLIF(m.started_at, ''), NULLIF(m.updated_at, ''),"
          " NULLIF(m.created_at, ''), '') DESC, m.meeting_key DESC")

# 详情：meeting_key 是运行唯一键，精确命中优先；meeting_id 可能跨场复用，
# 只在恰好一场时可用，多场由 handler 返回 409（不静默取最近一场）。
_DETAIL_SELECT = (
    "SELECT m.meeting_id, m.meeting_key, m.title, m.status, m.started_at, m.ended_at,"
    " m.updated_at, m.created_at, m.agenda_json, m.meta_json, d.md_name, d.generated_at,"
    " d.markdown, length(d.markdown) AS md_size"
    " FROM meetings m LEFT JOIN minutes_docs d ON d.meeting_key = m.meeting_key"
)
_DETAIL_BY_KEY = _DETAIL_SELECT + " WHERE m.meeting_key = ? LIMIT 1"
_DETAIL_BY_ID = _DETAIL_SELECT + " WHERE m.meeting_id = ?" + _ORDER


def _list_rows(db_path: Path, limit: int, offset: int, q: str, day: str, host: str = ""):
    conn = connect(db_path)
    try:
        where, params, recorded, applied = _query_context(conn, q, day, host)
        total_row = conn.execute("SELECT COUNT(*) AS n FROM meetings m" + where, params).fetchone()
        total = int((total_row["n"] if total_row else 0) or 0)
        rows = conn.execute(
            _SELECT + where + _ORDER + " LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        return [dict(row) for row in rows], total, recorded, applied
    finally:
        conn.close()


def _all_rows(db_path: Path, q: str, day: str, host: str = "",
              limit: int = 20_000, offset: int = 0):
    """CSV 导出用：同一过滤 + 分页参数（默认取全部，上限 EXPORT_MAX_ROWS）。"""
    conn = connect(db_path)
    try:
        where, params, recorded, applied = _query_context(conn, q, day, host)
        rows = conn.execute(
            _SELECT + where + _ORDER + " LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        return [dict(row) for row in rows], recorded, applied
    finally:
        conn.close()


def _detail_rows(db_path: Path, instance_id: str):
    """按 meeting_key 精确命中优先；否则返回同一 meeting_id 的全部场次。"""
    conn = connect(db_path)
    try:
        key_row = conn.execute(_DETAIL_BY_KEY, (instance_id,)).fetchone()
        if key_row is not None:
            return [dict(key_row)]
        rows = conn.execute(_DETAIL_BY_ID, (instance_id,)).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


_STATE_LABELS = {
    "starting": "准备中", "live": "进行中", "closing": "收尾中",
    "closed": "已结束", "failed": "失败",
}


def _duration_text(seconds: Optional[int]) -> str:
    if seconds is None:
        return "—"
    total = max(0, int(seconds))
    if total < 60:
        return f"{total} 秒"
    mins = total // 60
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours} 小时 {mins} 分" if mins else f"{hours} 小时"
    return f"{mins} 分"


def _csv_text(rows: List[Dict[str, Any]]) -> str:
    """UTF-8 BOM + CRLF，Excel 直接可读；只含列表元数据，不含 markdown/路径。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(["日期", "标题", "时长", "状态", "主持人", "纪要有无",
                     "meeting_key", "instance_id", "纪要文件名"])
    for row in rows:
        item = _meeting_item(row)
        writer.writerow([
            item["started_at"],
            _csv_safe(item["title"] or "未命名会议"),
            _duration_text(item["duration_seconds"]),
            _STATE_LABELS.get(item["state"], item["state"] or "未知"),
            _csv_safe(item["host"] or "未记录"),
            "有" if item["has_minutes"] else "无",
            _csv_safe(item["meeting_key"]),
            _csv_safe(item["instance_id"]),
            _csv_safe(item["minutes_ref"] or ""),
        ])
    return "\ufeff" + buf.getvalue()


def _csv_safe(text: Any) -> str:
    """Excel 公式注入防护：以 = + - @ 或制表符开头的单元格前置单引号。"""
    value = str(text or "")
    if value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _minutes_payload(row: Dict[str, Any], item: Dict[str, Any]):
    text = str(row.get("markdown") or "")
    if not text:
        return None
    truncated = len(text) > MAX_MARKDOWN_CHARS
    body = text[:MAX_MARKDOWN_CHARS] if truncated else text
    return {
        "markdown": body,
        "truncated": truncated,
        "updated_at": str(row.get("generated_at") or row.get("updated_at") or ""),
        "name": item.get("minutes_ref"),
    }


# ── handlers ────────────────────────────────────────────────
async def history_meetings(request: web.Request) -> web.Response:
    """``GET /api/history/meetings?limit=&offset=&q=&date=[&format=csv]``"""
    if not _is_authorized(request):
        return _unauthorized()
    q = str(request.query.get("q") or "").strip()[:MAX_QUERY_CHARS]
    day = str(request.query.get("date") or "").strip()
    host = str(request.query.get("host") or "").strip()[:MAX_QUERY_CHARS]
    if day and not _valid_day(day):
        return _error(400, "date 需为 YYYY-MM-DD", "invalid")
    fmt = str(request.query.get("format") or "").strip().lower()
    if fmt:
        if fmt != "csv":
            return _error(400, "format 仅支持 csv", "invalid")
        try:
            limit = _int_param(request, "limit", EXPORT_MAX_ROWS, 0, EXPORT_MAX_ROWS)
            offset = _int_param(request, "offset", 0, 0, 10_000_000)
        except ValueError as exc:
            return _error(400, str(exc), "invalid")
        try:
            rows, recorded, applied = await asyncio.to_thread(
                _all_rows, _db_path(request), q, day, host, limit, offset)
        except Exception:  # noqa: BLE001 - 数据库异常统一 500，不泄露路径
            logger.exception("[HISTORY] csv failed")
            return _error(500, "导出会议历史失败", "internal")
        body = _csv_text(rows)
        logger.info("[HISTORY] csv rows=%d host_recorded=%s", len(rows), recorded)
        stamp = day.replace("-", "") if day else datetime.now().strftime("%Y%m%d")
        headers = {
            **_NO_STORE,
            "Content-Disposition": f'attachment; filename="meeting-history-{stamp}.csv"',
            "X-Kunyu-Export-Rows": str(len(rows)),
            "X-Kunyu-Host-Recorded": "1" if recorded else "0",
            "X-Kunyu-Host-Filter-Applied": "1" if bool(host) and applied else "0",
        }
        if len(rows) >= limit and limit < EXPORT_MAX_ROWS:
            headers["X-Kunyu-Export-Partial"] = "1"
        if len(rows) >= EXPORT_MAX_ROWS:
            headers["X-Kunyu-Export-Truncated"] = "1"
        return web.Response(
            text=body,
            content_type="text/csv",
            charset="utf-8",
            headers=headers,
        )
    try:
        limit = _int_param(request, "limit", DEFAULT_LIMIT, 0, MAX_LIMIT) or MAX_LIMIT
        offset = _int_param(request, "offset", 0, 0, 10_000_000)
    except ValueError as exc:
        return _error(400, str(exc), "invalid")
    try:
        rows, total, recorded, applied = await asyncio.to_thread(
            _list_rows, _db_path(request), limit, offset, q, day, host)
    except Exception:  # noqa: BLE001 - 数据库异常统一 500，不泄露路径
        logger.exception("[HISTORY] list failed")
        return _error(500, "读取会议历史失败", "internal")
    meetings = [_meeting_item(row) for row in rows]
    logger.info("[HISTORY] list limit=%d offset=%d total=%d host_recorded=%s",
                limit, offset, total, recorded)
    return _json({
        "meetings": meetings,
        "total": total,
        "limit": limit,
        "offset": offset,
        "host_recorded": recorded,
        "host_filter_applied": bool(host) and applied,
        "filters": {"q": q, "date": day, "host": host},
    })


async def history_meeting(request: web.Request) -> web.Response:
    """``GET /api/history/meetings/<meeting_key|meeting_id>``"""
    if not _is_authorized(request):
        return _unauthorized()
    instance_id = str(request.match_info.get("instance_id") or "").strip()
    if not INSTANCE_ID_RE.fullmatch(instance_id):
        return _error(400, "instance_id 格式不正确", "invalid")
    try:
        rows = await asyncio.to_thread(_detail_rows, _db_path(request), instance_id)
    except Exception:  # noqa: BLE001
        logger.exception("[HISTORY] detail failed")
        return _error(500, "读取会议纪要失败", "internal")
    if not rows:
        return _error(404, "会议不存在", "not_found")
    if len(rows) > 1:
        # meeting_id 跨场复用：拒绝静默取最近一场，让调用方用唯一 meeting_key。
        candidates = [
            {
                "meeting_key": str(row.get("meeting_key") or ""),
                "instance_id": _meeting_item(row)["instance_id"],
                "title": _meeting_item(row)["title"],
                "started_at": str(row.get("started_at") or ""),
                "has_minutes": _meeting_item(row)["has_minutes"],
            }
            for row in rows
        ]
        logger.info("[HISTORY] detail ambiguous id=%s candidates=%d",
                    instance_id, len(candidates))
        return _json({
            "message": "该标识对应多场会议，请从列表选择",
            "code": "ambiguous_instance_id",
            "meeting_keys": [c["meeting_key"] for c in candidates],
            "candidates": candidates,
        }, 409)
    row = rows[0]
    item = _meeting_item(row)
    minutes = _minutes_payload(row, item)
    if minutes is None:
        # 有会议无纪要：404 + 会议元数据（页面据此显示空态），绝不返回别的场次。
        logger.info("[HISTORY] detail id=%s minutes_not_found", instance_id)
        return _json({
            "code": "minutes_not_found",
            "message": "本场会议暂无纪要",
            "meeting": item,
            "minutes": None,
        }, 404)
    logger.info("[HISTORY] detail id=%s minutes=%d", instance_id,
                len(minutes["markdown"]))
    return _json({"meeting": item, "minutes": minutes})


async def _meetings_entry(request: web.Request) -> web.Response:
    if request.method not in ("GET", "HEAD"):
        return _method_not_allowed(request)
    return await history_meetings(request)


async def _meeting_entry(request: web.Request) -> web.Response:
    if request.method not in ("GET", "HEAD"):
        return _method_not_allowed(request)
    return await history_meeting(request)


async def _history_not_found(request: web.Request) -> web.Response:
    return _error(404, "接口不存在", "not_found")


async def _method_not_allowed(request: web.Request) -> web.Response:
    resp = _error(405, "方法不允许", "method_not_allowed")
    resp.headers["Allow"] = "GET, HEAD"
    return resp


def setup_history_routes(app: web.Application, *,
                         db_path: Optional[str] = None,
                         authorized: Optional[Callable[[web.Request], bool]] = None) -> None:
    """注册历史接口；必须早于 ``add_static('/')``（根静态目录会吞掉路径）。

    * ``db_path``：测试/隔离实例可指定临时库；默认 ``meeting_db_path()``。
    * ``authorized``：测试注入；默认复用 ``server.show_routes._authorized``。
    """
    app[HISTORY_DB] = Path(db_path) if db_path else None
    app[HISTORY_AUTH] = authorized
    # 显式字面量路由（rules_gate 禁止非字面量注册；aiohttp_cors 也拒绝 "*"）。
    app.router.add_route("GET", "/api/history/meetings", _meetings_entry)
    app.router.add_route("POST", "/api/history/meetings", _method_not_allowed)
    app.router.add_route("PUT", "/api/history/meetings", _method_not_allowed)
    app.router.add_route("PATCH", "/api/history/meetings", _method_not_allowed)
    app.router.add_route("DELETE", "/api/history/meetings", _method_not_allowed)
    app.router.add_route("GET", "/api/history/meetings/{instance_id}", _meeting_entry)
    app.router.add_route("POST", "/api/history/meetings/{instance_id}", _method_not_allowed)
    app.router.add_route("PUT", "/api/history/meetings/{instance_id}", _method_not_allowed)
    app.router.add_route("PATCH", "/api/history/meetings/{instance_id}", _method_not_allowed)
    app.router.add_route("DELETE", "/api/history/meetings/{instance_id}", _method_not_allowed)
    # 命名空间兜底：未知 /api/history/* 一律 JSON 404，不交给静态目录。
    app.router.add_get("/api/history/{tail:.*}", _history_not_found)
    logger.info("[HISTORY] meeting history routes enabled at /api/history/*")
