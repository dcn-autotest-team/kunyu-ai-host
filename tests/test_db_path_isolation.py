"""#408：测试库隔离（meetings / admin / metrics）+ 生产路径守卫。

只做路径字符串判断，不连库、不在生产目录建文件；守卫命中即抛
`ProdDbPathError`，逃生开关 `KUNYU_TEST_ALLOW_PROD_DB=1` 默认关闭。
"""
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.db_path_guard import (
    ALLOW_ENV,
    ProdDbPathError,
    allow_prod_db,
    assert_test_db,
    prod_marker,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PROD_DBS = (
    "/root/kunyu-app/data/meetings.db",
    "/root/kunyu-app/data/admin.db",
    "/root/kunyu-app/data/metrics.db",
    "/root/kunyu-backups/metrics.db",
)


class GuardTest(unittest.TestCase):
    def test_production_paths_are_rejected(self):
        for prod_db in PROD_DBS:
            with mock.patch.dict(os.environ, {ALLOW_ENV: ""}, clear=False):
                with self.assertRaises(ProdDbPathError) as caught:
                    assert_test_db(prod_db)
            message = str(caught.exception)
            self.assertIn("测试禁止连生产库", message)
            self.assertIn(ALLOW_ENV, message)
            self.assertIn(prod_marker(prod_db), message)

    def test_temp_path_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("meetings.db", "admin.db", "metrics.db"):
                path = Path(tmp) / name
                with mock.patch.dict(os.environ, {ALLOW_ENV: ""}, clear=False):
                    self.assertEqual(assert_test_db(path), path.resolve())
                self.assertIsNone(prod_marker(path))

    def test_escape_switch_is_off_by_default(self):
        with mock.patch.dict(os.environ, {ALLOW_ENV: ""}, clear=False):
            self.assertFalse(allow_prod_db())

    def test_escape_switch_warns_and_allows(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {ALLOW_ENV: "1"}, clear=False):
            assert_test_db(PROD_DBS[1], stream=out)
        self.assertIn("WARNING", out.getvalue())
        self.assertIn(ALLOW_ENV, out.getvalue())


class SuiteIsolationTest(unittest.TestCase):
    def test_three_test_dbs_resolve_outside_production(self):
        from host.minutes.store import meeting_db_path
        from utils.storage import data_root

        resolved = {
            "meetings.db": Path(meeting_db_path()),
            "admin.db": Path(data_root("./data")) / "admin.db",
            # server/monitor_routes.py 的取法：os.getenv("HOST_METRICS_DB", "meeting_host/metrics.db")
            "metrics.db": Path(os.environ["HOST_METRICS_DB"]),
        }
        for name, path in resolved.items():
            print(f"\n[#408] {name} -> {path}")
            self.assertIsNone(prod_marker(path), f"{name} 落在生产标记下: {path}")
            self.assertNotIn(REPO_ROOT, path.resolve().parents, f"{name} 落在仓库工作区: {path}")
