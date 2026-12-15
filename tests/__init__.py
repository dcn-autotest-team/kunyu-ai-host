"""测试包入口：先隔离数据库路径，再导入任何应用模块（#408）。

`python -m unittest tests.test_x` / `unittest discover` 都会先导入本包，
所以这里是最早、且对所有测试生效的钩子；pytest 走 `tests/conftest.py`，
最终也落到同一个 `tests/_db_isolation.py`。
"""

from ._db_isolation import apply as _apply_test_db_isolation

_apply_test_db_isolation()
