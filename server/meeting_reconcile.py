"""#261 登记记录的孤儿对账：runner 没了、记录还挂着 live 时自动收盘。

为什么要它
----------
`MeetingRegistry.active()` 只按 `state in (starting, live, closing)` 挑最新一条，
**没有任何对账**。只要有一条记录停在 `live/closing` 而行已经没有 runner，这台
机器就永久开不了会：`/api/meeting/prepare|start` 一律 409 `meeting already live`，
`/api/host/close` 又因 `host is not running` 直接 400，页面没有任何入口自救，
只能上服务器手改 `meeting_host/meetings/<instance_id>.json`。

典型触发（2026-12-14 实测）：收尾阶段再点一次「推进」→ runner 被停、brain 置
closed，但登记记录没写 `close()`。#243 已经把这条误触堵住，但这个「runner 与
记录不同步就永久卡死」的结构问题还在，进程重启、崩溃、runner 线程异常退出
都会留下同样的孤儿记录。

三种对账入口（都由本模块提供同一个判据）
----------------------------------
1. 进程启动：本进程还没有任何 runner，上一进程留下的 `live/closing` 一定是孤儿。
2. `close()` 前置：host 已停但记录未闭 → 允许把记录补闭，返回成功而不是 400。
3. `prepare/start` 闸门：记录是 `live/closing`，而 brain 已 `closed/idle` 或已换成
   另一场 → 先收盘再继续，不让 409 永久卡住。

判据刻意保守：**brain 为 None 不算孤儿**（start 正在起、或工具直接写记录时都无法
证明 runner 已死）。那种情况交给启动对账，不在运行期误收盘别人的会。

`starting` 记录不算孤儿（预约本来就还没有 runner）。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

#: 需要 runner 活着的状态；`starting` 是预约，不算。
RUNNER_STATES = ("live", "closing")
#: brain 处于这两个状态才说明这一场真的还在跑。
ALIVE_BRAIN_STATES = ("discussing", "closing")
#: 只有明确处于这些终态的 brain 才判定「runner 已停」；未知/瞬态一律不判，
#: 避免把正在 start 的会（或被测试替身成 Mock 的 brain）误收盘。
STOPPED_BRAIN_STATES = ("closed", "idle")


def _brain_state(brain: Any) -> Optional[str]:
    return getattr(brain, "state", None) if brain is not None else None


def stale_reason(record: Optional[Dict[str, Any]], *, brain: Any = None) -> Optional[str]:
    """记录是否已成孤儿；返回原因（人话），None 表示仍然有效。"""
    if not record:
        return None
    state = record.get("state")
    if state not in RUNNER_STATES:
        return None
    if brain is None:
        # 没有 brain 不能证明 runner 已死（start 正在起、或测试/工具直接写了记录）。
        # 这种情况只由进程启动对账收盘：新进程里不可能有活 runner。
        return None
    bstate = _brain_state(brain)
    brain_id = getattr(brain, "meeting_id", None)
    rid = record.get("instance_id")
    if isinstance(brain_id, str) and brain_id and rid and brain_id != rid:
        # runner 已经是另一场：旧记录不可能再收尾。
        return f"runner 已换成另一场（{brain_id}）"
    if bstate in ALIVE_BRAIN_STATES:
        return None
    if bstate in STOPPED_BRAIN_STATES:
        return f"runner 已停止（brain={bstate}）"
    return None


def reconcile(registry: Any, *, brain: Any = None) -> Optional[Dict[str, Any]]:
    """收盘当前 active 的孤儿记录；返回收盘后的记录，没有孤儿则 None。"""
    record = registry.active()
    reason = stale_reason(record, brain=brain)
    if not reason:
        return None
    instance_id = record.get("instance_id")
    try:
        closed = registry.close(instance_id)
    except ValueError:
        # 记录在并发里已被别人收掉/不存在：对账本身不需要重试。
        return None
    logger.warning("[MEETING] 收盘孤儿记录 instance=%s reason=%s", instance_id, reason)
    closed = dict(closed or {})
    closed["reconciled_reason"] = reason
    return closed


def close_orphans(registry: Any, *, limit: int = 2000) -> List[Dict[str, Any]]:
    """进程启动对账：本进程没有任何 runner，所有 live/closing 都是上一进程遗留的。"""
    closed: List[Dict[str, Any]] = []
    for record in registry.list(limit) or []:
        if record.get("state") not in RUNNER_STATES:
            continue
        instance_id = record.get("instance_id")
        try:
            done = registry.close(instance_id)
        except ValueError:
            continue
        done = dict(done or {})
        done["reconciled_reason"] = "进程启动对账：上一进程遗留的 live 记录"
        closed.append(done)
        logger.warning("[MEETING] 启动对账收盘 instance=%s", instance_id)
    return closed
