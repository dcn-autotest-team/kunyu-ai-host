#!/usr/bin/env python3
"""测试数据库路径守卫（#408）：测试进程不得落到生产库。

背景：`tests.test_brain_rules` 会在没有任何环境变量时按默认值解析到
`meeting_host/minutes/meetings.db`（生产机上即 `/root/kunyu-app/meeting_host/minutes/meetings.db`）
并写入 `meetings` 表。本模块只做**路径字符串**判断：`resolve()` 后命中生产数据目录标记
就抛 `ProdDbPathError`，不会连接、创建或删除任何数据库文件。

逃生开关 `KUNYU_TEST_ALLOW_PROD_DB=1` 默认关闭，仅限受控演练；打开时会在 stdout
打印醒目警告后放行。

同类守卫 `assert_test_artifact_root`（#439）：测试产物根（`meeting_host/traces`、
`meeting_host/events` 等）同样不得落到生产树；错误类型为 `ProdArtifactPathError`
（`ProdDbPathError` 子类），逃生开关沿用 `KUNYU_TEST_ALLOW_PROD_DB`。

纯标准库，可进 `scripts/ci_static_modules.txt` 的免服务静态门。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional, TextIO

ALLOW_ENV = "KUNYU_TEST_ALLOW_PROD_DB"
# 生产数据目录（POSIX 侧）：/root/kunyu-app 及其 data、/root/kunyu-backups。
PROD_PREFIXES = ("/root/kunyu-app", "/root/kunyu-backups")
# Windows 侧没有 POSIX 前缀可倚，改按路径段判断：`\\kunyu-app\\data`、`\\kunyu-backups\\` 等。
PROD_SEGMENTS = ("kunyu-app", "kunyu-backups")
ALLOW_VALUES = ("1", "true", "yes", "on")


class ProdDbPathError(RuntimeError):
    """路径落在生产数据目录标记下。"""


class ProdArtifactPathError(ProdDbPathError):
    """测试产物根路径落在生产树标记下。"""


def _resolved(path) -> Path:
    return Path(path).expanduser().resolve()


def prod_marker(path) -> Optional[str]:
    """命中生产标记时返回标记（前缀或路径段），否则 ``None``。"""
    resolved = _resolved(path)
    posix = resolved.as_posix()
    for prefix in PROD_PREFIXES:
        if posix == prefix or posix.startswith(prefix + "/"):
            return prefix
    for part in resolved.parts:
        if part.lower() in PROD_SEGMENTS:
            return part
    return None


def allow_prod_db() -> bool:
    """逃生开关是否打开（每次调用现读环境变量，便于测试）。"""
    return os.getenv(ALLOW_ENV, "").strip().lower() in ALLOW_VALUES


def assert_test_db(path, stream: Optional[TextIO] = None) -> Path:
    """校验测试库路径；命中生产标记就抛错，逃生开关打开时告警放行。"""
    resolved = _resolved(path)
    marker = prod_marker(resolved)
    if marker is None:
        return resolved
    if allow_prod_db():
        print(
            f"!! WARNING 测试正在使用生产数据库路径：{resolved}（标记 {marker}）。"
            f"仅限受控演练；{ALLOW_ENV}=1 默认关闭，演练结束请立即取消。",
            file=stream or sys.stdout,
            flush=True,
        )
        return resolved
    raise ProdDbPathError(
        f"测试禁止连生产库：{resolved} 落在生产数据目录（标记 {marker}）。"
        "请用临时库（tests/__init__.py 已把 MEETING_DB / HOST_METRICS_DB / KUNYU_DATA_ROOT 指向本次运行独立临时目录），"
        f"或显式 {ALLOW_ENV}=1（仅限受控演练）。"
    )


def assert_test_artifact_root(path, stream: Optional[TextIO] = None) -> Path:
    """校验测试产物根（traces/events 等）；命中生产标记就抛错。

    只做路径字符串判断，不创建、不删除任何文件。逃生开关与三库守卫共用
    `KUNYU_TEST_ALLOW_PROD_DB`，打开时告警放行。
    """
    resolved = _resolved(path)
    marker = prod_marker(resolved)
    if marker is None:
        return resolved
    if allow_prod_db():
        print(
            f"!! WARNING 测试正在把产物写进生产树：{resolved}（标记 {marker}）。"
            f"仅限受控演练；{ALLOW_ENV}=1 默认关闭，演练结束请立即取消。",
            file=stream or sys.stdout,
            flush=True,
        )
        return resolved
    raise ProdArtifactPathError(
        f"测试禁止把产物写进生产树：{resolved} 落在生产目录（标记 {marker}）。"
        "请用临时产物根（tests/__init__.py 已把 HOST_TRACE_DIR / EVENT_PACK_DIR 指向本次运行独立临时目录），"
        f"或显式 {ALLOW_ENV}=1（仅限受控演练）。"
    )
