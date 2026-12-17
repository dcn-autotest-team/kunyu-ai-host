"""会议时间口径（#435）：库内 UTC，历史行读侧一次性推断，从不写回。

``meetings`` 的时间列（started_at / ended_at / created_at / updated_at）自本模块起
由 :func:`meeting_now_iso` 统一写成 **UTC 且带显式偏移**
（``2026-12-15T08:00:00+00:00``）。历史行是旧服务（TZ=Asia/Shanghai）写下的 CST
墙钟，没有偏移；另有一类混排行：测试进程按 UTC 墙钟写 started_at/created_at，
服务重启收口又按 CST 墙钟写 ended_at，于是 ``ended_at - started_at`` 比真实时长
系统性多 8 小时（#408 实测 ``05:11:51`` / ``13:16:21``，真实 270s、接口算出 29070s）。

读侧规则（纯函数；只读不写回，所以同一行读多少次结果都恒定）：

1. 带偏移的时间戳 = 修复后的新写入，权威，不再推断（绝不再减 8 小时）；
2. 无偏移的旧行两列同源（服务 CST）→ 都按 CST 解释，时长不变；
3. 无偏移的混排行：``ended_at`` 比 ``created_at`` 晚 ≥ 7h55m，且 ``started_at``
   与 ``created_at`` 相差 ≤ 5 分钟 → ``started_at`` 按 UTC、``ended_at`` 按 CST。

已知边界：旧行若真实会议时长 ≥ 7h55m，会命中规则 3 被缩短 8 小时；会议主持场景
不存在这种时长，且修复后的写入都带偏移，不再进入推断分支。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Tuple

UTC = timezone.utc
# 中国无夏令时；固定 +08:00，不依赖系统时区或 tzdata。
CST = timezone(timedelta(hours=8), "CST")

LEGACY_SHIFT_SECONDS = 8 * 3600                      # 旧服务 CST 墙钟 → UTC
LEGACY_INSERT_WINDOW_SECONDS = 5 * 60                # 同一次 INSERT：started_at ≈ created_at
LEGACY_MIX_THRESHOLD_SECONDS = 8 * 3600 - LEGACY_INSERT_WINDOW_SECONDS  # 7h55m
LEGACY_INSERT_WINDOW = timedelta(seconds=LEGACY_INSERT_WINDOW_SECONDS)
LEGACY_MIX_THRESHOLD = timedelta(seconds=LEGACY_MIX_THRESHOLD_SECONDS)


def meeting_now_iso() -> str:
    """新写入的会议时间：UTC + 显式偏移（读侧据此判定“已修复行”）。"""
    return datetime.now(UTC).isoformat(timespec="seconds")


def parse_stamp(raw: Any) -> Optional[datetime]:
    """ISO 串 / Unix 时间戳 / datetime → datetime。

    带偏移的保留 tzinfo，无偏移的保持 naive；解析失败返回 None。
    Unix 时间戳是绝对时刻，统一按 UTC 解析（不依赖进程本地时区）。
    """
    if isinstance(raw, datetime):
        return raw
    text = str(raw or "").strip()
    if not text:
        return None
    if text.replace(".", "", 1).isdigit():
        try:
            return datetime.fromtimestamp(float(text), tz=UTC)
        except (TypeError, ValueError, OSError, OverflowError):
            return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def _naive(value: Optional[datetime]) -> bool:
    return value is not None and value.tzinfo is None


def legacy_mixed(started_at: Any, ended_at: Any, created_at: Any = None) -> bool:
    """是否为“UTC 墙钟 started_at + CST 墙钟 ended_at”的旧混排行。"""
    start, end = parse_stamp(started_at), parse_stamp(ended_at)
    created = parse_stamp(created_at)
    if not (_naive(start) and _naive(end) and _naive(created)):
        return False
    if abs(start - created) > LEGACY_INSERT_WINDOW:
        return False
    return (end - created) >= LEGACY_MIX_THRESHOLD


def normalize_window(started_at: Any, ended_at: Any,
                     created_at: Any = None) -> Tuple[Optional[datetime], Optional[datetime]]:
    """会议起止 → UTC aware。历史混排行按证据一次性解释，不写回。"""
    start, end = parse_stamp(started_at), parse_stamp(ended_at)
    mixed = legacy_mixed(started_at, ended_at, created_at)
    if start is not None:
        if start.tzinfo is None:
            start = start.replace(tzinfo=UTC if mixed else CST)
        start = start.astimezone(UTC)
    if end is not None:
        if end.tzinfo is None:
            # 旧 ended_at 一律由服务（CST）在收口时写入。
            end = end.replace(tzinfo=CST)
        end = end.astimezone(UTC)
    return start, end


def seconds_between(start: Optional[datetime], end: Optional[datetime]) -> Optional[int]:
    if start is None or end is None:
        return None
    return max(0, int((end - start).total_seconds()))


def duration_seconds(started_at: Any, ended_at: Any, created_at: Any = None) -> Optional[int]:
    """会议时长（秒）；缺时间/解析失败返回 None。"""
    return seconds_between(*normalize_window(started_at, ended_at, created_at))


def utc_epoch(value: Any) -> Optional[float]:
    """单值 UTC epoch：带偏移按原文；无偏移按旧服务 CST（用于 updated_at/生成时间排序）。"""
    when = parse_stamp(value)
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=CST)
    return when.timestamp()


def display_cst(value: Any) -> str:
    """CST 墙钟展示串，保持接口原格式 ``YYYY-MM-DDTHH:MM:SS``（无偏移）。"""
    when = value if isinstance(value, datetime) else parse_stamp(value)
    if when is None:
        return str(value or "")
    if when.tzinfo is None:
        when = when.replace(tzinfo=CST)
    return when.astimezone(CST).strftime("%Y-%m-%dT%H:%M:%S")


# ── SQL 侧同一口径（历史行排序/筛选用；常量与上面的推断规则保持一致） ──
def sql_stamp_epoch(column: str) -> str:
    """单列 SQLite 表达式：UTC epoch 秒；19 字符旧 CST 墙钟减 8h，带偏移按原文。"""
    return (
        f"CASE WHEN {column} IS NULL OR {column} = '' THEN NULL "
        f"WHEN length({column}) <= 19 "
        f"THEN strftime('%s', {column}) - {LEGACY_SHIFT_SECONDS} "
        f"ELSE strftime('%s', {column}) END"
    )


def sql_start_epoch(start: str, end: str, created: str) -> str:
    """会议开始的 SQLite UTC epoch；旧混排行的 started_at 本身是 UTC 墙钟。"""
    mixed = (
        f"(length({start}) <= 19 AND length({end}) <= 19 AND length({created}) <= 19"
        f" AND abs(strftime('%s', {created}) - strftime('%s', {start}))"
        f" <= {LEGACY_INSERT_WINDOW_SECONDS}"
        f" AND strftime('%s', {end}) - strftime('%s', {created})"
        f" >= {LEGACY_MIX_THRESHOLD_SECONDS})"
    )
    return (
        f"CASE WHEN {start} IS NULL OR {start} = '' THEN NULL "
        f"WHEN length({start}) <= 19 AND NOT {mixed} "
        f"THEN strftime('%s', {start}) - {LEGACY_SHIFT_SECONDS} "
        f"ELSE strftime('%s', {start}) END"
    )


def sql_cst_date(epoch_expr: str) -> str:
    """UTC epoch 表达式 → CST 日期 ``YYYY-MM-DD``（与展示层/日期筛选同口径）。"""
    return f"date({epoch_expr}, 'unixepoch', '+8 hours')"
