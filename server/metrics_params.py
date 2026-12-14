"""GET /api/admin/metrics/history 的查询参数校验（纯标准库，可免服务单测）。

#262：以前 ``int(...)`` 失败就落回默认窗口，调用方拿到 ``code:0`` 却不知道
自己要求的区间没生效（``minutes=abc`` / ``hours=3`` / ``minutes=0`` 都是
静默 120 分钟）。这里改为：未知参数、非整数、超出范围一律报错，路由回 400；
合法参数的窗口原样生效，不再被存储层悄悄夹到别的值。
"""
from __future__ import annotations

from typing import Mapping, Tuple

DEFAULT_MINUTES = 120
DEFAULT_POINTS = 240
# 与 server.metrics_store.history() 实际接受的范围一致：窗口在范围内就原样
# 使用，越界直接 400，避免“请求 3 分钟、拿到 5 分钟”这种无声偏差。
MINUTES_RANGE = (5, 24 * 60)
POINTS_RANGE = (20, 1000)
ALLOWED_KEYS = ("minutes", "points")


class HistoryParamsError(ValueError):
    """查询参数非法；message 直接作为 400 的说明给调用方。"""


def _parse_int(name: str, raw, default: int, bounds: Tuple[int, int]) -> int:
    if raw is None:
        return default
    text = str(raw).strip()
    if not text:
        raise HistoryParamsError(f"{name} 不能为空（只接受整数，省略时用默认值）")
    try:
        value = int(text)
    except ValueError:
        raise HistoryParamsError(
            f"{name} 必须是整数，收到 {text!r}") from None
    lo, hi = bounds
    if not lo <= value <= hi:
        raise HistoryParamsError(
            f"{name} 超出范围 {lo}-{hi}，收到 {value}")
    return value


def parse_history_query(query: Mapping[str, str]) -> Tuple[int, int]:
    """校验并返回 (minutes, points)；非法输入抛 HistoryParamsError。"""
    keys = set(query)
    unknown = sorted(k for k in keys if k not in ALLOWED_KEYS)
    if unknown:
        raise HistoryParamsError(
            "未知参数 " + ", ".join(unknown) + "（只接受 minutes、points）")
    getall = getattr(query, "getall", None)
    if callable(getall):
        duplicated = sorted(k for k in keys if len(getall(k)) > 1)
        if duplicated:
            raise HistoryParamsError(
                "参数重复 " + ", ".join(duplicated) + "（每个参数只能出现一次）")
    return (
        _parse_int("minutes", query.get("minutes"), DEFAULT_MINUTES, MINUTES_RANGE),
        _parse_int("points", query.get("points"), DEFAULT_POINTS, POINTS_RANGE),
    )
