"""pytest 入口（本仓默认 runner 是 `unittest`，见 tests/README.md）。

pytest 不导入 `tests/__init__.py` 的常规路径也可能先加载 conftest，所以这里显式
再做一次与 unittest 相同的库隔离（`apply()` 幂等，重复调用无副作用）。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tests._db_isolation import apply  # noqa: E402

apply()
