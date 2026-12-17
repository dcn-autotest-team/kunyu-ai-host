"""Explicit minutes-session reference for #390 (stdlib only).

`minutes_docs.md_name` is the rendered Markdown basename of exactly one
session (`20261212-102255-426573.md`); it maps 1:1 to `meeting_key`. The
`/api/host/minutes` endpoint already accepts it as `file=`, so the actions
endpoints reuse that name instead of inventing a second selector.

`None` means "no explicit session" and is rejected here: callers keep their
legacy latest-document path only when the parameter is absent, never when it
is explicitly empty.
"""
import unicodedata
from pathlib import PurePosixPath

MAX_FILENAME_BYTES = 255


def normalize_minutes_file(value):
    """Return a safe Markdown basename; raise ``ValueError`` on invalid input."""
    if not isinstance(value, str):
        raise ValueError("file 需为字符串")
    name = value.strip()
    if not name:
        raise ValueError("file 不能为空")
    if any(unicodedata.category(ch) in {"Cc", "Cs"} for ch in name):
        raise ValueError("file 含非法字符")
    if "\\" in name or PurePosixPath(name).name != name:
        raise ValueError("file 只能是纪要文件名")
    if not name.lower().endswith(".md"):
        raise ValueError("file 需为 .md 纪要文件名")
    if len(name.encode("utf-8")) > MAX_FILENAME_BYTES:
        raise ValueError(f"file 不能超过 {MAX_FILENAME_BYTES} 字节")
    return name
