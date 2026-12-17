"""#439：测试产物（traces/events）默认写临时目录，生产树由守卫兜底。

静态门用例：只 import 标准库、本仓模块与 `scripts.db_path_guard`；生产默认值用
子进程（清空隔离环境变量）验证，不依赖 8010/8001/8002/18830/18010。
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from event_host import store
from scripts.db_path_guard import (
    ALLOW_ENV,
    ProdArtifactPathError,
    assert_test_artifact_root,
    prod_marker,
)
from utils import trace

REPO_ROOT = Path(__file__).resolve().parents[1]
PROD_ARTIFACTS = (
    "/root/kunyu-app/meeting_host/traces",
    "/root/kunyu-app/meeting_host/events",
    "/root/kunyu-backups/events",
    "/srv/kunyu-app/artifacts",
)
ARTIFACT_ROOT_ENV = "KUNYU_TEST_ARTIFACT_ROOT"
TRACE_ENV = "HOST_TRACE_DIR"
EVENTS_ENV = "EVENT_PACK_DIR"
ISOLATED_ENVS = (ARTIFACT_ROOT_ENV, TRACE_ENV, EVENTS_ENV)


class ArtifactGuardTest(unittest.TestCase):
    def test_production_artifact_paths_are_rejected(self):
        for path in PROD_ARTIFACTS:
            with mock.patch.dict(os.environ, {ALLOW_ENV: ""}, clear=False):
                with self.assertRaises(ProdArtifactPathError) as caught:
                    assert_test_artifact_root(path)
            message = str(caught.exception)
            self.assertIn("测试禁止把产物写进生产树", message)
            self.assertIn(prod_marker(path), message)

    def test_temp_artifact_path_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "traces"
            with mock.patch.dict(os.environ, {ALLOW_ENV: ""}, clear=False):
                self.assertEqual(assert_test_artifact_root(path), path.resolve())
            self.assertIsNone(prod_marker(path))

    def test_escape_switch_warns_and_allows(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {ALLOW_ENV: "1"}, clear=False):
            assert_test_artifact_root(PROD_ARTIFACTS[0], stream=out)
        self.assertIn("WARNING", out.getvalue())
        self.assertIn(ALLOW_ENV, out.getvalue())


class ArtifactIsolationTest(unittest.TestCase):
    def test_env_points_at_temp_root_outside_repo(self):
        root = Path(os.environ[ARTIFACT_ROOT_ENV]).resolve()
        self.assertNotIn(REPO_ROOT, root.parents)
        for path in (Path(trace.TRACE_DIR), Path(store.pack_dir())):
            self.assertIsNone(prod_marker(path), f"落在生产标记下: {path}")
            self.assertNotIn(REPO_ROOT, path.resolve().parents)
            self.assertEqual(path.resolve().parent, root)

    def test_trace_and_event_resolvers_agree(self):
        self.assertEqual(Path(trace.TRACE_DIR).resolve(),
                         Path(os.environ[TRACE_ENV]).resolve())
        self.assertEqual(Path(store.pack_dir()).resolve(),
                         Path(os.environ[EVENTS_ENV]).resolve())

    def test_repository_tree_has_no_artifact_dirs(self):
        for name in ("traces", "events"):
            path = REPO_ROOT / "meeting_host" / name
            self.assertFalse(path.exists(), f"测试产物落到仓库树：{path}")

    def test_explicit_production_root_is_rejected(self):
        with mock.patch.dict(os.environ, {
            ARTIFACT_ROOT_ENV: "/root/kunyu-app/artifacts", ALLOW_ENV: "",
        }, clear=False):
            with self.assertRaises(ProdArtifactPathError):
                assert_test_artifact_root(os.environ[ARTIFACT_ROOT_ENV])

    def test_runtime_defaults_unchanged(self):
        """运行时代码仍按原默认解析；隔离只来自环境变量。"""
        env = {key: value for key, value in os.environ.items() if key not in ISOLATED_ENVS}
        code = (
            "import json\n"
            "from utils import trace\n"
            "from event_host import store\n"
            "print(json.dumps({'trace': str(trace.TRACE_DIR), "
            "'events': str(store.pack_dir())}))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=REPO_ROOT, env=env,
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(Path(data["trace"]), Path("meeting_host/traces"))
        self.assertEqual(Path(data["events"]), REPO_ROOT / "meeting_host" / "events")


if __name__ == "__main__":
    unittest.main()
