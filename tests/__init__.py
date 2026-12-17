"""测试包入口：先把测试库与测试产物隔离到临时目录，再导入任何应用模块（#408/#439）。

三个库：`meetings.db`（`MEETING_DB`）、`admin.db`（`KUNYU_DATA_ROOT`）、
`metrics.db`（`HOST_METRICS_DB`）。产物根：`HOST_TRACE_DIR` / `EVENT_PACK_DIR`
落到 `KUNYU_TEST_ARTIFACT_ROOT`（本次运行独立临时目录），运行时代码默认值不变。
`python -m unittest tests.test_x` / `unittest discover` 都会先导入本包，所以这里
是最早、且对所有测试生效的钩子；pytest 走 `tests/conftest.py`，最终也落到同一个
`tests/_db_isolation.py`。
"""

from ._db_isolation import apply as _apply_test_db_isolation

_apply_test_db_isolation()
