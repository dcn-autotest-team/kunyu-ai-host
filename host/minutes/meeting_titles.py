"""只读读取会议注册表里的会议标题（#380）。

会议注册表（``server/meeting_registry.py``）一场会一个
``<root>/<instance_id>.json``；纪要库 ``meetings.meeting_id`` 存的就是这个
``instance_id``，两边按它对应。纪要行里的 ``title`` 是历史空值（上线前
从未落库），所以列表/分享读侧按 meeting_id 读注册表合成标题。

这里只做只读批量读取：按 id 直接拼文件名读单个 JSON，不扫整个目录、
不写盘、不发明标题（注册表没标题就返回空串）。id 形状与注册表一致
（8–64 位字母数字-_），非法 id 直接忽略，不进入路径。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable

DEFAULT_REGISTRY_ROOT = "meeting_host/meetings"
REGISTRY_ROOT_ENV = "KUNYU_MEETINGS_ROOT"
# 与 server/meeting_routes.py 的 TITLE_MAX 一致；超长标题按 API 契约截断。
TITLE_MAX = 300
ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")


def registry_root(root: Any = None) -> Path:
    """注册表根：显式传入 > KUNYU_MEETINGS_ROOT > 默认 meeting_host/meetings。"""
    if root is not None:
        return Path(root)
    env = os.getenv(REGISTRY_ROOT_ENV)
    if env:
        return Path(env)
    return Path(DEFAULT_REGISTRY_ROOT)


def _record_title(path: Path) -> str:
    """读一条注册表记录里的 title；缺失/损坏/非字符串一律空串。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    title = data.get("title")
    return title.strip()[:TITLE_MAX] if isinstance(title, str) and title.strip() else ""


def read_title(meeting_id: Any, root: Any = None) -> str:
    """单个 meeting_id 的注册表标题；取不到返回空串。"""
    mid = str(meeting_id or "").strip()
    if not ID_RE.fullmatch(mid):
        return ""
    return _record_title(registry_root(root) / (mid + ".json"))


def read_titles(meeting_ids: Iterable[Any], root: Any = None) -> Dict[str, str]:
    """一条命令批量取多个 meeting_id 的标题；同一 id 只读一次。

    返回 ``{meeting_id: title}``，只含有标题的条目；不存在/无标题/非法 id
    不进结果（调用方保留原空串）。
    """
    base = registry_root(root)
    out: Dict[str, str] = {}
    seen = set()
    for raw in meeting_ids or ():
        mid = str(raw or "").strip()
        if mid in seen or not ID_RE.fullmatch(mid):
            continue
        seen.add(mid)
        title = _record_title(base / (mid + ".json"))
        if title:
            out[mid] = title
    return out
