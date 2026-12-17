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

主持人
------
取值顺序：``meetings.meta_json`` 显式 host 键（兼容旧写入）→
``app["meeting_registry"]`` 按 ``meeting_id`` → 按 ``meeting_key`` → null；
**绝不拿 meeting_id/议程发言人冒充**。registry 索引只读（``list()`` 读
``meeting_host/meetings/*.json``，坏 JSON 由注册表跳过），不写 registry、不启动会议。
host 不在 SQLite，筛选在 Python 侧：带 ``host`` 时先按 q/date 取全部 → enrich →
子串过滤（输入「张」命中「张三」）→ 再 offset/limit 切片；不带时保持 SQL 分页。
registry/meta 都没有非空 host → ``host_recorded:false``，``host`` 筛选不生效并在响应
标 ``host_filter_applied:false``，页面降级为「主持人未记录」。

导出
----
``GET /api/history/meetings?format=csv``：与列表同筛选（q/date/host）与分页参数
（limit/offset，默认导出全部、上限 20000），UTF-8 BOM + CRLF 便于 Excel 打开；
只含列表元数据，不含 markdown 或任何路径。

去重（#408，默认开）
-----------------
列表把同一场运行的多行注册（同一 ``meeting_id``、同一开始秒）折叠成一行，
代表行按「有纪要 → turns → items → summaries → director → session_dir →
updated_at → rowid」选；每条可带 ``duplicate_rows``/``alternate_title``。
只读、不删数据、不改表；``KUNYU_HISTORY_DEDUPE=0`` 回退旧行为。深链详情按
``meeting_key`` 取单行，逐字节不变。契约见 ``docs/HISTORY-DEDUPE.md``。
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import re
import threading
from datetime import date as date_cls
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, List, Optional, Tuple

from aiohttp import web

from host.minutes.meeting_titles import first_agenda_title, read_title
from host.minutes.store import (
    _minutes_date_needle, connect, init_db, meeting_db_path, minutes_title_matcher,
)
from host.minutes.timebase import (
    display_cst, normalize_window, seconds_between, sql_cst_date, sql_start_epoch,
    sql_stamp_epoch, utc_epoch,
)

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200             # 单页上限；limit=0 表示取上限（total 仍准确）
EXPORT_MAX_ROWS = 20_000    # CSV 单次导出硬上限；到限回 X-Kunyu-Export-Truncated: 1
MAX_MARKDOWN_CHARS = 200_000
MAX_QUERY_CHARS = 200
MAX_INSTANCE_ID_CHARS = 128
INSTANCE_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,%d}" % MAX_INSTANCE_ID_CHARS)
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

# 「测试」分类口径（#494）：来源/命名里的明确测试痕迹，或批量脚本默认标题
# （且注册表没有会议名）。只认明确信号，不按时长/纪要有无猜测。
KINDS = ("all", "official", "test")
_TEST_MARK = re.compile(
    r"host-baseline|m-test|baseline|\btest\b|冒烟|测试|qa|smoke|e2e|verify", re.I)
_BATCH_TITLES = frozenset({"a", "开场与议程说明"})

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


# ── 时间口径（#435：库内 UTC，历史 CST/UTC 混排一次性推断） ──────
# 排序/日期筛选与 Python 推断共用 host/minutes/timebase.py 的同一套常量与规则。
_START_EPOCH = sql_start_epoch("m.started_at", "m.ended_at", "m.created_at")


def _doc_ref(md_name: Any) -> Optional[str]:
    """纪要标识只给 basename（不泄露 session 目录/相对路径）。"""
    text = str(md_name or "").strip().replace("\\", "/")
    if not text:
        return None
    name = PurePosixPath(text).name
    return name[:200] or None


_HOST_KEYS = ("host", "host_name", "presenter", "主持人")
REGISTRY_APP_KEY = "meeting_registry"
HOST_INDEX_LIMIT = 10_000


def _host_recorded(conn) -> bool:
    """``meetings.meta_json`` 里是否显式写过主持人字段（兼容旧写入）。

    真实库当前没有 host 列；registry 索引为空时用它判断是否降级。用 LIKE 只做
    存在性探测，不参与过滤（过滤已改为 Python 侧按 registry 索引 enrich）。
    """
    patterns = [f'%"{key}":%' for key in _HOST_KEYS]
    sql = ("SELECT 1 FROM meetings WHERE "
           + " OR ".join(["meta_json LIKE ?"] * len(patterns)) + " LIMIT 1")
    return conn.execute(sql, patterns).fetchone() is not None


def _meeting_host(meta_json: Any) -> Optional[str]:
    """旧写入兼容：只认 ``meetings.meta_json`` 里显式写入的 host 字段。

    不拿 ``meeting_id``/议程发言人冒充主持人。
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


def _host_index(request: web.Request) -> Dict[str, str]:
    """从 ``app["meeting_registry"]`` 建只读索引：instance_id/program_session_id → host。

    只读、不写 registry、不启动会议；registry 缺失或异常时返回空表（页面降级）。
    坏 JSON 由 ``MeetingRegistry.list`` 内部跳过，不会 500。
    """
    registry = request.app.get(REGISTRY_APP_KEY)
    if registry is None:
        return {}
    try:
        records = registry.list(limit=HOST_INDEX_LIMIT)
    except Exception:  # noqa: BLE001 - 注册表异常不影响历史列表
        logger.warning("[HISTORY] host index read failed", exc_info=True)
        return {}
    index: Dict[str, str] = {}
    for record in records or []:
        if not isinstance(record, dict):
            continue
        host = record.get("host")
        if not isinstance(host, str):
            continue
        host = host.strip()[:120]
        if not host:
            continue
        for key in ("instance_id", "program_session_id"):
            value = record.get(key)
            if isinstance(value, str) and value.strip():
                index[value.strip()] = host
    return index


def _lookup_host(index: Dict[str, str], row: Dict[str, Any]) -> Optional[str]:
    """按新流程实例 id 优先、再按运行 key 查 registry 索引。"""
    if not index:
        return None
    for key in ("meeting_id", "meeting_key"):
        value = str(row.get(key) or "").strip()
        if value and value in index:
            return index[value]
    return None


def _host_matches(query: str, host: Optional[str]) -> bool:
    """host 筛选是子串匹配（输入「张」命中「张三」），空值不命中。"""
    if not host:
        return False
    return query.casefold() in host.casefold()

def _registry_root(request: web.Request) -> Optional[Path]:
    """注册表根：app 注入的 registry 优先，否则留给 read_title 的默认根。"""
    registry = request.app.get(REGISTRY_APP_KEY)
    return getattr(registry, "root", None)


def _title_reader(registry_root: Optional[Path]) -> Callable[[Any], str]:
    return lambda mid: read_title(mid, registry_root)


def _display_title(row: Dict[str, Any], title_of: Callable[[Any], str]) -> str:
    """会议名口径（#491）：库标题 → 注册表标题 → 议程首项，与纪要页一致。"""
    title = str(row.get("title") or "").strip()
    if title:
        return title
    return title_of(row.get("meeting_id")) or first_agenda_title(row.get("agenda_json"))


def _is_test_row(row: Dict[str, Any], title_of: Callable[[Any], str]) -> bool:
    """#494 分类：明确测试痕迹，或批量脚本默认标题且注册表没有会议名。"""
    registered = title_of(row.get("meeting_id"))
    markers = " ".join([
        str(row.get("meeting_id") or ""), str(row.get("meeting_key") or ""),
        _display_title(row, title_of)])
    if _TEST_MARK.search(markers):
        return True
    return _display_title(row, title_of) in _BATCH_TITLES and not registered


# ── #408 读侧去重（只读；不删行、不改表） ──────────────────────────
DEDUPE_ENV = "KUNYU_HISTORY_DEDUPE"
_DEDUPE_OFF = frozenset({"0", "false", "no", "off"})
_SQL_IN_CHUNK = 900
_STAT_TABLES = (("turns", "minutes_turns"), ("items", "minutes_items"),
                ("summaries", "minutes_summaries"))


def _dedupe_enabled() -> bool:
    """默认折叠；``KUNYU_HISTORY_DEDUPE=0``（兼容 false/no/off）回退旧行为。"""
    raw = str(os.environ.get(DEDUPE_ENV, "")).strip().lower()
    return raw not in _DEDUPE_OFF


# #408 二修（2026-12-17）：同一 meeting_id 被拆成 1–29s 漂移的连场行也按一场展示；
# 聚类必须带保护，避免把「同 id 的先后两场」并掉（口径见 docs/HISTORY-DEDUPE.md）。
FOLD_TOLERANCE_SECONDS = 30
DURATION_TOLERANCE_SECONDS = 5
UNNAMED_TITLE = "未命名测试会议"
_UUID_TITLE = re.compile(r"^[0-9a-f-]{32,}$", re.IGNORECASE)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _run_window(row: Dict[str, Any]
                ) -> Optional[Tuple[str, datetime, Optional[datetime]]]:
    """折叠候选：(``meeting_id``, UTC 开始, UTC 结束)。

    空 ``meeting_id`` 不携带客户端身份（脚本/测试会共用），``started_at`` 缺失
    或不可解析的行也按独立场次返回，不误合并。
    """
    meeting_id = str(row.get("meeting_id") or "").strip()
    if not meeting_id:
        return None
    start_utc, end_utc = normalize_window(
        row.get("started_at"), row.get("ended_at"), row.get("created_at"))
    if start_utc is None:
        return None
    return (meeting_id, start_utc, end_utc)


def _run_duration(window: Tuple[str, datetime, Optional[datetime]]) -> Optional[int]:
    return seconds_between(window[1], window[2])


def _mergeable(a: Tuple[str, datetime, Optional[datetime]],
               b: Tuple[str, datetime, Optional[datetime]]) -> bool:
    """两条同 ``meeting_id`` 的行能否算同一场。

    都未结束（``ended_at`` 空）、时长差 ≤5s、或任一 duration=0 → 同一场；
    唯一排除「两条都有非零时长且相差 >5s」的先后两场会议。
    """
    if a[2] is None and b[2] is None:
        return True
    left, right = _run_duration(a), _run_duration(b)
    if left is None or right is None:
        return True
    if left == 0 or right == 0:
        return True
    return abs(left - right) <= DURATION_TOLERANCE_SECONDS


def _run_clusters(rows: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """同一 ``meeting_id`` 按开始时间 ±30s 聚类（保护见 :func:`_mergeable`）。

    只并入「锚点（最早行）30s 内且与本簇每一行都 ``_mergeable``」的簇，防止
    20s 一步的连场行被链式漂移一路并成一场。返回的每簇行按开始时间升序。
    """
    windows: Dict[int, Tuple[str, datetime, Optional[datetime]]] = {}
    for row in rows:
        window = _run_window(row)
        if window is not None:
            windows[id(row)] = window
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        window = windows.get(id(row))
        if window is not None:
            buckets.setdefault(window[0], []).append(row)
    clusters: List[List[Dict[str, Any]]] = []
    for bucket in buckets.values():
        bucket.sort(key=lambda item: (
            windows[id(item)][1], int(item.get("row_id") or 0)))
        open_clusters: List[List[Dict[str, Any]]] = []
        for row in bucket:
            window = windows[id(row)]
            # 输入按开始时间升序：锚点超过 30s 的簇不会再收新行，先关掉。
            open_clusters = [
                cluster for cluster in open_clusters
                if (window[1] - windows[id(cluster[0])][1]).total_seconds()
                <= FOLD_TOLERANCE_SECONDS]
            for cluster in open_clusters:
                if all(_mergeable(window, windows[id(member)])
                       for member in cluster):
                    cluster.append(row)
                    break
            else:
                clusters.append([row])
                open_clusters.append(clusters[-1])
    return clusters


def _group_stats(db_path: Path,
                 meeting_keys: List[str]) -> Dict[str, Dict[str, int]]:
    """代表行评选用的每场产物计数；只对重复组的行查询。"""
    stats: Dict[str, Dict[str, int]] = {
        key: {"turns": 0, "items": 0, "summaries": 0, "director": 0}
        for key in meeting_keys
    }
    if not meeting_keys:
        return stats
    conn = connect(db_path)
    try:
        for field, table in _STAT_TABLES:
            for offset in range(0, len(meeting_keys), _SQL_IN_CHUNK):
                chunk = meeting_keys[offset:offset + _SQL_IN_CHUNK]
                marks = ",".join("?" * len(chunk))
                for row in conn.execute(
                        f"SELECT meeting_key, COUNT(*) AS n FROM {table}"
                        f" WHERE meeting_key IN ({marks}) GROUP BY meeting_key",
                        chunk):
                    entry = stats.get(row["meeting_key"])
                    if entry is not None:
                        entry[field] = int(row["n"] or 0)
        for offset in range(0, len(meeting_keys), _SQL_IN_CHUNK):
            chunk = meeting_keys[offset:offset + _SQL_IN_CHUNK]
            marks = ",".join("?" * len(chunk))
            for row in conn.execute(
                    "SELECT meeting_key FROM meeting_director"
                    f" WHERE meeting_key IN ({marks})", chunk):
                entry = stats.get(row["meeting_key"])
                if entry is not None:
                    entry["director"] = 1
    finally:
        conn.close()
    return stats


def _keeper_score(row: Dict[str, Any],
                  stats: Dict[str, Dict[str, int]]) -> Tuple:
    """代表行优先级：有纪要 > turns > items > summaries > director > 有目录
    > updated_at（新者）> rowid（小者）。"""
    meeting_key = str(row.get("meeting_key") or "")
    stat = stats.get(meeting_key, {})
    return (
        1 if int(row.get("md_size") or 0) > 0 else 0,
        int(stat.get("turns", 0)),
        int(stat.get("items", 0)),
        int(stat.get("summaries", 0)),
        int(stat.get("director", 0)),
        1 if str(row.get("session_dir") or "").strip() else 0,
        utc_epoch(row.get("updated_at")) or -1.0,
        -int(row.get("row_id") or 0),
    )


def _alternate_titles(group: List[Dict[str, Any]], keeper: Dict[str, Any],
                      title_of: Callable[[Any], str]) -> List[str]:
    """同组其它行的展示标题差异（去重、去空）；不暴露 meeting_key/内部 id。"""
    keeper_title = _display_title(keeper, title_of)
    titles: List[str] = []
    for row in group:
        if row is keeper:
            continue
        title = _display_title(row, title_of)
        if title and title != keeper_title and title not in titles:
            titles.append(title)
    return titles


def _fold_rows(db_path: Path, rows: List[Dict[str, Any]]
               ) -> List[Tuple[Dict[str, Any], Optional[List[Dict[str, Any]]]]]:
    """按聚类合并同一场的多行，保持原始顺序；返回（代表行, 组内行）。

    独立行（空 meeting_id/无开始时间/只命中一行）第二项为 None。代表行
    只在这里选；异文标题留给条目构建，避免为整库重复组读注册表。
    """
    clusters = _run_clusters(rows)
    membership = {id(row): index
                  for index, cluster in enumerate(clusters)
                  for row in cluster}
    stats = _group_stats(db_path, [
        str(row.get("meeting_key") or "")
        for cluster in clusters if len(cluster) > 1
        for row in cluster])
    folded: List[Tuple[Dict[str, Any], Optional[List[Dict[str, Any]]]]] = []
    emitted: set = set()
    for row in rows:
        index = membership.get(id(row))
        if index is None:
            folded.append((row, None))
            continue
        if index in emitted:
            continue
        emitted.add(index)
        group = clusters[index]
        keeper = max(group, key=lambda item: _keeper_score(item, stats))
        folded.append((keeper, group if len(group) > 1 else None))
    return folded


def _merged_rows(group: List[Dict[str, Any]], keeper: Dict[str, Any],
                 title_of: Callable[[Any], str]) -> List[Dict[str, Any]]:
    """被并入行的可见信息（不含 meeting_key/instance_id 与毫秒差）。"""
    entries: List[Dict[str, Any]] = []
    for row in group:
        if row is keeper:
            continue
        start_utc, end_utc = normalize_window(
            row.get("started_at"), row.get("ended_at"), row.get("created_at"))
        entries.append({
            "title": _display_title(row, title_of),
            "started_at": (display_cst(start_utc) if start_utc
                           else str(row.get("started_at") or "")),
            "ended_at": (display_cst(end_utc) if end_utc
                         else str(row.get("ended_at") or "")),
            "duration_seconds": seconds_between(start_utc, end_utc),
            "state": str(row.get("status") or ""),
        })
    return entries


def _dedupe_item(row: Dict[str, Any], group: Optional[List[Dict[str, Any]]],
                 host_index: Optional[Dict[str, str]],
                 title_of: Callable[[Any], str]) -> Dict[str, Any]:
    size = len(group) if group is not None else 1
    item = _meeting_item(row, host_index, title_of, list_view=True,
                         group_size=size)
    if group is not None:
        item["duplicate_rows"] = len(group)
        alternates = _alternate_titles(group, row, title_of)
        if alternates:
            item["alternate_title"] = alternates
        item["merged_into"] = _merged_rows(group, row, title_of)
    return item


def _dedupe_items(db_path: Path, q: str, day: str,
                  registry_root: Optional[Path],
                  host_index: Optional[Dict[str, str]],
                  title_of: Callable[[Any], str], host: str, applied: bool,
                  kind: str, limit: Optional[int] = None,
                  offset: int = 0
                  ) -> Tuple[List[Dict[str, Any]], int]:
    """列表/CSV 共用：全量取 q/date 命中行 → 折叠 → 过滤。

    返回（本页条目, 折叠后总数）。无 host/kind 过滤时只构建请求页，不为前
    50 行解析全部场次；有过滤时分类依赖展示字段，必须逐场判定。
    """
    rows = _all_rows(db_path, q, day, registry_root)
    folded = _fold_rows(db_path, rows)
    if not (applied or kind != "all"):
        total = len(folded)
        page = folded if limit is None else folded[offset:offset + limit]
        return [
            _dedupe_item(row, group, host_index, title_of)
            for row, group in page
        ], total
    want_test = kind == "test"
    items: List[Dict[str, Any]] = []
    for row, group in folded:
        item = _dedupe_item(row, group, host_index, title_of)
        if applied and not _host_matches(host, item["host"]):
            continue
        if kind != "all" and _is_test_row(row, title_of) != want_test:
            continue
        items.append(item)
    total = len(items)
    if limit is None:
        return items, total
    return items[offset:offset + limit], total


def _fallback_title(title: str, start_utc: Optional[datetime],
                    group_size: int) -> str:
    """列表展示兜底：空/UUID 形/≤2 字符非中文/纯 a 的标题合成可辨识名。

    只改列表与 CSV 的展示串（带折叠行数），不改库里 title，也不影响深链。
    """
    text = str(title or "").strip()
    if (text and not (len(text) <= 2 and not _CJK_RE.search(text))
            and not _UUID_TITLE.fullmatch(text)
            and set(text.lower()) != {"a"}):
        return title
    stamp = display_cst(start_utc)[5:16].replace("T", " ") if start_utc else ""
    label = f"{UNNAMED_TITLE} · {stamp}" if stamp else UNNAMED_TITLE
    return f"{label}（{max(1, group_size)} 行）"


def _meeting_item(row: Dict[str, Any],
                  host_index: Optional[Dict[str, str]] = None,
                  title_of: Optional[Callable[[Any], str]] = None, *,
                  list_view: bool = False,
                  group_size: int = 1) -> Dict[str, Any]:
    meeting_key = str(row.get("meeting_key") or "")
    # 对外 instance_id：服务端权威 meeting_id 优先；历史/测试行可能为空，回退 key。
    instance_id = str(row.get("meeting_id") or "").strip() or meeting_key
    start_utc, end_utc = normalize_window(
        row.get("started_at"), row.get("ended_at"), row.get("created_at"))
    # 展示保持 CST 墙钟原格式；历史混排行的 started_at 会被一次性前移 8h。
    started_at = display_cst(start_utc) if start_utc else str(row.get("started_at") or "")
    ended_at = display_cst(end_utc) if end_utc else str(row.get("ended_at") or "")
    md_size = int(row.get("md_size") or 0)
    has_minutes = md_size > 0
    title = _display_title(row, title_of or _title_reader(None))
    if list_view:
        title = _fallback_title(title, start_utc, group_size)
    minute_ref = _doc_ref(row.get("md_name"))
    if has_minutes and minute_ref is None:
        minute_ref = instance_id
    # meta_json 旧写入优先；否则 registry（instance_id / program_session_id）→ null。
    host = _meeting_host(row.get("meta_json")) or _lookup_host(host_index or {}, row)
    return {
        "instance_id": instance_id,
        "meeting_key": meeting_key,
        "title": title,
        "started_at": started_at,
        "ended_at": ended_at,
        "state": str(row.get("status") or ""),
        "duration_seconds": seconds_between(start_utc, end_utc),
        "has_minutes": has_minutes,
        "minutes_ref": minute_ref if has_minutes else None,
        "host": host,
    }


def _query_conn(db_path: Path, q: str, registry_root: Optional[Path]):
    """打开只读连接；q 非空时注册 ``history_title_match``（覆盖注册表标题）。"""
    conn = connect(db_path)
    if q:
        title_match, _ = minutes_title_matcher(q.lower(), registry_root)
        conn.create_function("history_title_match", 3, title_match)
    return conn


def _where_clause(q: str, day: str) -> Tuple[str, List[Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if q:
        # #491：q 覆盖会议名（库标题/注册表/议程标题）、会议编号与 CST 日期；
        # 日期复用纪要目录的归一（20261208 / 2026/12/08 → 2026-12-08）。
        needle = q.lower()
        clauses.append(
            "(instr(lower(COALESCE(m.title, '')), ?) > 0"
            " OR instr(lower(COALESCE(m.meeting_id, '')), ?) > 0"
            " OR instr(lower(m.meeting_key), ?) > 0"
            f" OR instr({sql_cst_date(_START_EPOCH)}, ?) > 0"
            " OR history_title_match(m.title, m.meeting_id, m.agenda_json))")
        params.extend([needle, needle, needle, _minutes_date_needle(needle)])
    if day:
        clauses.append(f"{sql_cst_date(_START_EPOCH)} = ?")
        params.append(day)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _filtered_items(rows: List[Dict[str, Any]],
                    host_index: Optional[Dict[str, str]],
                    title_of: Callable[[Any], str], host: str, applied: bool,
                    kind: str) -> List[Dict[str, Any]]:
    """host/kind 都依赖 SQLite 外的数据（注册表/分类规则），内存里同一套过滤。"""
    items: List[Dict[str, Any]] = []
    want_test = kind == "test"
    for row in rows:
        item = _meeting_item(row, host_index, title_of)
        if applied and not _host_matches(host, item["host"]):
            continue
        if kind != "all" and _is_test_row(row, title_of) != want_test:
            continue
        items.append(item)
    return items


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
    " m.updated_at, m.created_at, m.agenda_json, m.meta_json, d.md_name, d.generated_at,"
    " m.session_dir, m.rowid AS row_id, length(d.markdown) AS md_size"
    " FROM meetings m LEFT JOIN minutes_docs d ON d.meeting_key = m.meeting_key"
)
_ORDER = (f" ORDER BY COALESCE({_START_EPOCH}, {sql_stamp_epoch('m.updated_at')},"
          f" {sql_stamp_epoch('m.created_at')}) DESC, m.meeting_key DESC")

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


def _list_rows(db_path: Path, limit: int, offset: int, q: str, day: str,
               registry_root: Optional[Path]):
    """SQL 侧分页（不按 host/kind 过滤；它们依赖注册表，全量后 Python 过滤）。"""
    conn = _query_conn(db_path, q, registry_root)
    try:
        where, params = _where_clause(q, day)
        total_row = conn.execute("SELECT COUNT(*) AS n FROM meetings m" + where, params).fetchone()
        total = int((total_row["n"] if total_row else 0) or 0)
        rows = conn.execute(
            _SELECT + where + _ORDER + " LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        return [dict(row) for row in rows], total
    finally:
        conn.close()


def _probe_meta_host(db_path: Path) -> bool:
    """meta_json 旧写入的 host 是否存在（registry 索引为空时才需要）。"""
    conn = connect(db_path)
    try:
        return _host_recorded(conn)
    finally:
        conn.close()


def _all_rows(db_path: Path, q: str, day: str, registry_root: Optional[Path]):
    """q/date 命中的全部行（host/kind 过滤与 CSV 导出用）。"""
    conn = _query_conn(db_path, q, registry_root)
    try:
        where, params = _where_clause(q, day)
        rows = conn.execute(_SELECT + where + _ORDER, params).fetchall()
        return [dict(row) for row in rows]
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


def _csv_text(items: List[Dict[str, Any]]) -> str:
    """UTF-8 BOM + CRLF，Excel 直接可读；只含列表元数据，不含 markdown/路径。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(["日期", "标题", "时长", "状态", "主持人", "纪要有无",
                     "meeting_key", "instance_id", "纪要文件名"])
    for item in items:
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
    """``GET /api/history/meetings?limit=&offset=&q=&date=&host=&kind=[&format=csv]``"""
    if not _is_authorized(request):
        return _unauthorized()
    q = str(request.query.get("q") or "").strip()[:MAX_QUERY_CHARS]
    day = str(request.query.get("date") or "").strip()
    host = str(request.query.get("host") or "").strip()[:MAX_QUERY_CHARS]
    raw_kind = str(request.query.get("kind") or "").strip().lower()
    kind = raw_kind or "all"
    if day and not _valid_day(day):
        return _error(400, "date 需为 YYYY-MM-DD", "invalid")
    if kind not in KINDS:
        return _error(400, "kind 仅支持 all/official/test", "invalid")
    db_path = _db_path(request)
    registry_root = _registry_root(request)
    title_of = _title_reader(registry_root)
    dedupe = _dedupe_enabled()
    host_index = _host_index(request)
    recorded = bool(host_index)
    if not recorded:
        try:
            recorded = await asyncio.to_thread(_probe_meta_host, db_path)
        except Exception:  # noqa: BLE001 - 数据库异常统一 500，不泄露路径
            logger.exception("[HISTORY] host probe failed")
            return _error(500, "读取会议历史失败", "internal")
    applied = bool(host) and recorded
    filtered = applied or kind != "all"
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
            if dedupe:
                items, total_items = await asyncio.to_thread(
                    _dedupe_items, db_path, q, day, registry_root,
                    host_index, title_of, host, applied, kind)
            else:
                rows = await asyncio.to_thread(
                    _all_rows, db_path, q, day, registry_root)
                items = _filtered_items(rows, host_index, title_of, host,
                                        applied, kind)
                total_items = len(items)
        except Exception:  # noqa: BLE001 - 数据库异常统一 500，不泄露路径
            logger.exception("[HISTORY] csv failed")
            return _error(500, "导出会议历史失败", "internal")
        sliced = items[offset:offset + limit]
        body = _csv_text(sliced)
        logger.info("[HISTORY] csv rows=%d total=%d kind=%s host_recorded=%s",
                    len(sliced), total_items, kind, recorded)
        stamp = day.replace("-", "") if day else datetime.now().strftime("%Y%m%d")
        headers = {
            **_NO_STORE,
            "Content-Disposition": f'attachment; filename="meeting-history-{stamp}.csv"',
            "X-Kunyu-Export-Rows": str(len(sliced)),
            "X-Kunyu-Host-Recorded": "1" if recorded else "0",
            "X-Kunyu-Host-Filter-Applied": "1" if applied else "0",
        }
        if offset + len(sliced) < total_items:
            headers["X-Kunyu-Export-Partial"] = "1"
        if total_items > EXPORT_MAX_ROWS:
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
        if dedupe:
            # #408：先折叠再过滤/分页，total 与分页都按折叠后的场次数。
            meetings, total = await asyncio.to_thread(
                _dedupe_items, db_path, q, day, registry_root,
                host_index, title_of, host, applied, kind, limit, offset)
        elif filtered:
            # host 在注册表、kind 依赖注册表标题（都不在 SQLite）：
            # 先按 q/date 取全部 → enrich → 过滤 → 切片。
            rows = await asyncio.to_thread(_all_rows, db_path, q, day, registry_root)
            items = _filtered_items(rows, host_index, title_of, host, applied, kind)
            total = len(items)
            meetings = items[offset:offset + limit]
        else:
            rows, total = await asyncio.to_thread(
                _list_rows, db_path, limit, offset, q, day, registry_root)
            meetings = [_meeting_item(row, host_index, title_of) for row in rows]
    except Exception:  # noqa: BLE001 - 数据库异常统一 500，不泄露路径
        logger.exception("[HISTORY] list failed")
        return _error(500, "读取会议历史失败", "internal")
    logger.info("[HISTORY] list limit=%d offset=%d total=%d kind=%s host_recorded=%s"
                " applied=%s dedupe=%s",
                limit, offset, total, kind, recorded, applied, dedupe)
    filters = {"q": q, "date": day, "host": host}
    if raw_kind:
        # 无 kind 参数时保持原响应形状；显式传参才回显分类。
        filters["kind"] = kind
    return _json({
        "meetings": meetings,
        "total": total,
        "limit": limit,
        "offset": offset,
        "host_recorded": recorded,
        "host_filter_applied": applied,
        "filters": filters,
    })


async def history_meeting(request: web.Request) -> web.Response:
    """``GET /api/history/meetings/<meeting_key|meeting_id>``"""
    if not _is_authorized(request):
        return _unauthorized()
    instance_id = str(request.match_info.get("instance_id") or "").strip()
    if not INSTANCE_ID_RE.fullmatch(instance_id):
        return _error(400, "instance_id 格式不正确", "invalid")
    host_index = _host_index(request)
    title_of = _title_reader(_registry_root(request))
    try:
        rows = await asyncio.to_thread(_detail_rows, _db_path(request), instance_id)
    except Exception:  # noqa: BLE001
        logger.exception("[HISTORY] detail failed")
        return _error(500, "读取会议纪要失败", "internal")
    if not rows:
        return _error(404, "会议不存在", "not_found")
    if len(rows) > 1:
        # meeting_id 跨场复用：拒绝静默取最近一场，让调用方用唯一 meeting_key。
        candidates = []
        for row in rows:
            item = _meeting_item(row, host_index, title_of)
            candidates.append({
                "meeting_key": item["meeting_key"],
                "instance_id": item["instance_id"],
                "title": item["title"],
                "started_at": item["started_at"],
                "has_minutes": item["has_minutes"],
                "host": item["host"],
            })
        logger.info("[HISTORY] detail ambiguous id=%s candidates=%d",
                    instance_id, len(candidates))
        return _json({
            "message": "该标识对应多场会议，请从列表选择",
            "code": "ambiguous_instance_id",
            "meeting_keys": [c["meeting_key"] for c in candidates],
            "candidates": candidates,
        }, 409)
    row = rows[0]
    item = _meeting_item(row, host_index, title_of)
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
