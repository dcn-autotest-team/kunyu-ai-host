"""测试包入口：先把测试库隔离到临时目录，再导入任何应用模块（#408）。

覆盖三个库：`meetings.db`（`MEETING_DB`）、`admin.db`（`KUNYU_DATA_ROOT`）、
`metrics.db`（`HOST_METRICS_DB`）。`python -m unittest tests.test_x` /
`unittest discover` 都会先导入本包，所以这里是最早、且对所有测试生效的钩子；
pytest 走 `tests/conftest.py`，最终也落到同一个 `tests/_db_isolation.py`。
"""

from ._db_isolation import apply as _apply_test_db_isolation

_apply_test_db_isolation()
