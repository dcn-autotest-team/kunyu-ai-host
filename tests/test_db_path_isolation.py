"""#408：测试库隔离 + 生产路径守卫。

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
PROD_DB = "/root/kunyu-app/data/meetings.db"


class GuardTest(unittest.TestCase):
    def test_production_paths_are_rejected(self):
        for prod_db in (PROD_DB, "/root/kunyu-backups/meetings.db"):
            with mock.patch.dict(os.environ, {ALLOW_ENV: ""}, clear=False):
                with self.assertRaises(ProdDbPathError) as caught:
                    assert_test_db(prod_db)
            message = str(caught.exception)
            self.assertIn("测试禁止连生产库", message)
            self.assertIn(ALLOW_ENV, message)
            self.assertIn(prod_marker(prod_db), message)

    def test_temp_path_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "meetings.db"
            with mock.patch.dict(os.environ, {ALLOW_ENV: ""}, clear=False):
                self.assertEqual(assert_test_db(path), path.resolve())
            self.assertIsNone(prod_marker(path))

    def test_escape_switch_is_off_by_default(self):
        with mock.patch.dict(os.environ, {ALLOW_ENV: ""}, clear=False):
            self.assertFalse(allow_prod_db())

    def test_escape_switch_warns_and_allows(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {ALLOW_ENV: "1"}, clear=False):
            assert_test_db(PROD_DB, stream=out)
        self.assertIn("WARNING", out.getvalue())
        self.assertIn(ALLOW_ENV, out.getvalue())


class SuiteIsolationTest(unittest.TestCase):
    def test_test_run_resolves_to_non_production_db(self):
        from host.minutes.store import meeting_db_path

        path = Path(meeting_db_path())
        print(f"\n[#408] 测试进程解析到的 MEETING_DB = {path}")
        self.assertEqual(path.resolve(), Path(os.environ["MEETING_DB"]).resolve())
        self.assertIsNone(prod_marker(path), f"测试库落在生产标记下: {path}")
        self.assertNotIn(REPO_ROOT, path.resolve().parents, f"测试库落在仓库工作区: {path}")
