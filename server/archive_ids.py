"""归档接口的 meeting_id 解析（纯逻辑，不依赖 aiohttp）。

归档接口必须能定位到「具体一场会」。#340 直接复用通用 `meeting_id`
净化，于是历史遗留的共享键 `default`（线上实测 8278 场会共用）被当成合法
场次，由 SQL 的 `ORDER BY … LIMIT 1` 静默挑了一场 —— 调用方拿到的是
另一场会的纪要（#427）。这里把它拆成两层：

- `normalize_meeting_id`：只看语法（非空、长度、路径字符、控制字符）。
- `archive_meeting_id`：语法 + 归档语义（拒绝 shared key）。

错误体沿用仓库既有的 `{"code","message"}`：`code` 稳定，供页面分支；
语法错误仍是 `invalid`，共享键是新的一类 `meeting_id_default`。
"""
from __future__ import annotations

import unicodedata

MEETING_ID_MAX = 200
SHARED_MEETING_ID = "default"


class ArchiveIdError(ValueError):
    """400：meeting_id 不能用于定位一场会；`code` 稳定。"""

    code = "invalid"


class SharedMeetingIdError(ArchiveIdError):
    """400：拒绝历史遗留的共享键（多场会共用一个 meeting_id）。"""

    code = "meeting_id_default"


def normalize_meeting_id(raw) -> str:
    """会议 id：非空、≤200 字符、不含路径分隔符/控制字符/`..`。"""
    if not isinstance(raw, str):
        raise ArchiveIdError("meeting_id 需为字符串")
    mid = raw.strip()
    if not mid:
        raise ArchiveIdError("meeting_id 不能为空")
    if len(mid) > MEETING_ID_MAX:
        raise ArchiveIdError(f"meeting_id 不能超过 {MEETING_ID_MAX} 字符")
    if "/" in mid or "\\" in mid or ".." in mid:
        raise ArchiveIdError("meeting_id 含非法路径字符")
    if any(unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in mid):
        raise ArchiveIdError("meeting_id 含控制字符")
    return mid


def archive_meeting_id(raw) -> str:
    """归档接口的 meeting_id：语法合法，且必须指向独立一场会。

    `default` 是早期客户端的缺省值，被成千上万场会共用，同一参数在不同
    接口指向不同的会。归档接口不猜「哪一场」：明确 400，让调用方传真实
    meeting_id（纪要接口的 `X-Minutes-Meeting-Id` 就是）。
    """
    mid = normalize_meeting_id(raw)
    if mid == SHARED_MEETING_ID:
        raise SharedMeetingIdError(
            "meeting_id 不能是 default：这是多场会共用的历史遗留键，"
            "无法定位到具体一场会；请传该场会自己的 meeting_id")
    return mid
