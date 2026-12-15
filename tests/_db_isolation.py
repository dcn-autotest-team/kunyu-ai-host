"""测试数据库隔离（#408）：测试进程默认不碰生产库（meetings / admin / metrics）。

三个库的实际来源（都在 `tests/__init__.py` 导入任何应用模块之前改掉）：

| 库 | 解析代码 | 环境变量 |
|---|---|---|
| `meetings.db` | `host.minutes.store.meeting_db_path()` | `MEETING_DB` |
| `admin.db` | `utils.storage.data_root(opt.data_path) / "admin.db"`（`app.py`） | `KUNYU_DATA_ROOT` |
| `metrics.db` | `server.monitor_routes._on_startup` 的 `os.getenv(...)` | `HOST_METRICS_DB` |

规则一致：外层已显式给了对应环境变量（例如只读副本）→ 守卫校验后沿用（生产路径默认抛错）；
否则指向本次运行独立的临时目录，进程退出时删除。

`KUNYU_DATA_ROOT` 有一个额外注意：它优先于调用方显式传入的 `--data_path`/测试临时目录，
直接设上会改变那些用例的语义（实测 `tests.test_avatar_admin_api` 3 条失败）。所以这里
装一层最小的 `utils.storage.data_root` 适配：**注入的根只作用于隐式默认（`"data"`/`"./data"`/
仓库 `data/`），显式传入的 default 原样返回**；外层自己设置的 `KUNYU_DATA_ROOT` 仍按原语义生效。

不改测试断言、不重写基类；只用标准库。
"""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path
from typing import Dict, Optional

from scripts.db_path_guard import assert_test_db

DB_ENV = "MEETING_DB"
METRICS_ENV = "HOST_METRICS_DB"
DATA_ROOT_ENV = "KUNYU_DATA_ROOT"

MEETINGS_NAME = "meetings.db"
ADMIN_NAME = "admin.db"
METRICS_NAME = "metrics.db"
TMP_PREFIX = "kunyu-test-db-"

_REPO_ROOT = Path(__file__).resolve().parents[1]
_IMPLICIT_DATA_DEFAULTS = ("data", "./data")

_paths: Dict[str, Path] = {}
_tmp_dir: Optional[Path] = None
_injected_data_root: Optional[Path] = None


def _run_dir() -> Path:
    global _tmp_dir
    if _tmp_dir is None:
        _tmp_dir = Path(tempfile.mkdtemp(prefix=TMP_PREFIX))
        atexit.register(shutil.rmtree, _tmp_dir, True)
    return _tmp_dir


def _resolve_file(env: str, name: str, note: str) -> tuple[Path, str]:
    explicit = os.environ.get(env, "").strip()
    resolved = assert_test_db(explicit) if explicit else assert_test_db(_run_dir() / name)
    os.environ[env] = str(resolved)
    return resolved, ("沿用外层显式路径" if explicit else note)


def _install_data_root_shim(injected_root: Path) -> None:
    from utils import storage

    original = storage.data_root

    def data_root(default="data"):  # noqa: D401 - 与 utils.storage.data_root 同签名
        configured = os.environ.get(DATA_ROOT_ENV, "").strip()
        if configured == str(injected_root):
            return injected_root if _is_implicit(default) else Path(default)
        return original(default)

    storage.data_root = data_root


def _is_implicit(default) -> bool:
    if str(default) in _IMPLICIT_DATA_DEFAULTS:
        return True
    try:
        return Path(default).resolve() == _REPO_ROOT / "data"
    except OSError:
        return False


def apply() -> Path:
    """隔离三个测试库；幂等（重复调用返回 meetings 路径）。"""
    global _injected_data_root
    if _paths:
        return _paths[MEETINGS_NAME]

    meetings, meetings_note = _resolve_file(DB_ENV, MEETINGS_NAME, "本次运行独立临时目录")
    metrics, metrics_note = _resolve_file(METRICS_ENV, METRICS_NAME, "本次运行独立临时目录")

    explicit_root = os.environ.get(DATA_ROOT_ENV, "").strip()
    if explicit_root:
        data_root = Path(assert_test_db(explicit_root))
        data_root_note = "沿用外层显式路径"
    else:
        data_root = assert_test_db(_run_dir() / "data")
        data_root.mkdir(parents=True, exist_ok=True)
        os.environ[DATA_ROOT_ENV] = str(data_root)
        data_root_note = "本次运行独立临时目录"
        _injected_data_root = data_root
        _install_data_root_shim(data_root)
    assert_test_db(data_root / ADMIN_NAME)

    _paths[MEETINGS_NAME] = meetings
    _paths[ADMIN_NAME] = data_root / ADMIN_NAME
    _paths[METRICS_NAME] = metrics
    print(
        f"[#408] 测试库隔离：{DB_ENV}={meetings}（{meetings_note}）；"
        f"{METRICS_ENV}={metrics}（{metrics_note}）；"
        f"{DATA_ROOT_ENV}={data_root}（{data_root_note}）",
        flush=True,
    )
    return meetings


def db_path() -> Optional[Path]:
    """本次运行已生效的 meetings.db 路径（未调用 apply 时为 None）。"""
    return _paths.get(MEETINGS_NAME)


def applied_paths() -> Dict[str, Path]:
    """本次运行已生效的三个库路径（未调用 apply 时为空）。"""
    return dict(_paths)
