"""测试数据库隔离（#408）：测试进程默认不碰生产 meetings.db。

真正的路径来源是 `host.minutes.store.meeting_db_path()`：`MEETING_DB` 优先，
否则 `<HOST_MINUTES_DIR>/meetings.db`（默认 `meeting_host/minutes/meetings.db`，
相对当前工作目录）。这里在**导入任何应用模块之前**（`tests/__init__.py`）改掉
`MEETING_DB`：

- 外层已显式给了 `MEETING_DB`（例如只读副本）→ 守卫校验后沿用（生产路径默认抛错）；
- 否则指向本次运行独立的临时目录，进程退出时删除。

不改测试断言、不重写基类；只用标准库。
"""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from scripts.db_path_guard import assert_test_db

DB_ENV = "MEETING_DB"
DB_NAME = "meetings.db"
TMP_PREFIX = "kunyu-test-db-"

_db_path: Optional[Path] = None


def apply() -> Path:
    """把 `MEETING_DB` 定到安全路径；幂等（重复调用返回同一路径）。"""
    global _db_path
    if _db_path is not None:
        return _db_path
    explicit = os.environ.get(DB_ENV, "").strip()
    if explicit:
        resolved = assert_test_db(explicit)
        note = "沿用外层显式路径"
    else:
        tmp_dir = Path(tempfile.mkdtemp(prefix=TMP_PREFIX))
        resolved = assert_test_db(tmp_dir / DB_NAME)
        atexit.register(shutil.rmtree, tmp_dir, True)
        note = "本次运行独立临时目录"
    os.environ[DB_ENV] = str(resolved)
    _db_path = resolved
    print(f"[#408] 测试库隔离：{DB_ENV}={resolved}（{note}）", flush=True)
    return resolved


def db_path() -> Optional[Path]:
    """本次运行已生效的测试库路径（未调用 apply 时为 None）。"""
    return _db_path
