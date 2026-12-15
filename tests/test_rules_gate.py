"""rules_gate 的静态判据回归（免服务、无网络）。"""
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("rules_gate", ROOT / "scripts" / "rules_gate.py")
GATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GATE)


class HelperTest(unittest.TestCase):
    def test_env_file_ignores_comments_and_quotes(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / ".env"
            p.write_text("# c\nA=1\nexport B='x'\nC=\"y\"\n", encoding="utf-8")
            vals = GATE.env_file(p)
            self.assertEqual(vals, {"A": "1", "B": "x", "C": "y"})

    def test_compose_default(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "compose.yaml"
            p.write_text("V: ${V:-delay}\n", encoding="utf-8")
            self.assertEqual(GATE.compose_default(p, "V"), "delay")

    def test_yaml_scalar(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.yaml"
            p.write_text("omni_tts_prebuffer_sec: 1.92\nREF_FILE: 'zh_meet_m01'\n",
                         encoding="utf-8")
            self.assertEqual(GATE.yaml_scalar(p, "omni_tts_prebuffer_sec"), "1.92")
            self.assertEqual(GATE.yaml_scalar(p, "REF_FILE"), "zh_meet_m01")


class EntryTest(unittest.TestCase):
    def test_materials_tab_is_pinned(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "web").mkdir()
            (root / "tests").mkdir()
            (root / "web/console.html").write_text(
                "location.replace('/console-next.html');"
                "params.set('rehearsal','1');params.set('remote','1')", encoding="utf-8")
            (root / "web/console-legacy.html").write_text("x", encoding="utf-8")
            (root / "tests/test_console_rehearsal.py").write_text(
                "console-legacy.html", encoding="utf-8")
            (root / "web/console-next.html").write_text('<button data-tab="agenda">',
                                                        encoding="utf-8")
            rep = GATE.check_entry(root)
            self.assertFalse(rep["ok"])
            self.assertTrue(any("materials" in e for e in rep["errors"]))
            (root / "web/console-next.html").write_text('<button data-tab="materials">',
                                                        encoding="utf-8")
            self.assertTrue(GATE.check_entry(root)["ok"])


class StaticArtifactsTest(unittest.TestCase):
    def test_checks_both_static_roots_without_deleting_or_scanning_state(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertFalse(GATE.check_static_artifacts(root)["ok"])  # web 缺失不能报绿
            (root / "web/assets").mkdir(parents=True)
            (root / "web/assets/brand.bakery.svg").touch()
            (root / "state.bak").touch()
            self.assertTrue(GATE.check_static_artifacts(root)["ok"])
            (root / "event_host/web").mkdir(parents=True)
            backup = root / "web/assets/demo.js.BAK-20260101"
            backup.touch()
            (root / "event_host/web/notes.tmp").touch()
            report = GATE.build_report(["static_artifacts"], root)["static_artifacts"]
            self.assertFalse(report["ok"])
            self.assertEqual(report["detail"]["violations"], 2)
            self.assertTrue(backup.exists())


class ModuleMapTest(unittest.TestCase):
    def test_missing_module_is_reported(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "server").mkdir()
            (root / "docs").mkdir()
            (root / "server/new_route.py").write_text("", encoding="utf-8")
            (root / "docs/MODULE-MAP.md").write_text("# map\n", encoding="utf-8")
            rep = GATE.check_module_map(root)
            self.assertFalse(rep["ok"])
            self.assertIn("server/new_route.py", rep["detail"]["missing"])
            (root / "docs/MODULE-MAP.md").write_text("`server/new_route.py`\n",
                                                      encoding="utf-8")
            self.assertTrue(GATE.check_module_map(root)["ok"])


class BaselineTest(unittest.TestCase):
    def test_drift_is_reported(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "AGENTS.md").write_text(
                "唯一基线：`tests/baseline/20261208_t16_30fps/{asr,tts}`", encoding="utf-8")
            (root / "scripts").mkdir()
            (root / "tests/tools").mkdir(parents=True)
            (root / "deploy/systemd").mkdir(parents=True)
            for rel, text in (
                ("scripts/ci.sh", "BASELINE=${KUNYU_CI_BASELINE:-tests/baseline/20261206_m01}"),
                ("scripts/release_agent.py", '"tests/baseline/20261206_m01"'),
                ("scripts/optimization_gate.py", '"tests/baseline/20261206_m01"'),
                ("tests/tools/e2e_b_gate.py", '"tests/baseline/20261206_m01"'),
            ):
                (root / rel).write_text(text, encoding="utf-8")
            rep = GATE.check_baseline(root)
            self.assertFalse(rep["ok"])
            self.assertTrue(any("scripts/ci.sh" in e for e in rep["errors"]))
            self.assertTrue(any("缺少基线文件" in e for e in rep["errors"]))


class RealTreeTest(unittest.TestCase):
    def test_repository_rules_pass(self):
        report = GATE.build_report()
        failed = [n for n, r in report.items() if not r["ok"]]
        self.assertEqual(failed, [], json.dumps(
            {n: report[n]["errors"] for n in failed}, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()


class CiManifestTest(unittest.TestCase):
    """静态清单只收免依赖模块：aiohttp 用例必须拦下（GitHub static 不装第三方）。"""

    @staticmethod
    def _root(td, module_src):
        root = Path(td)
        (root / "scripts").mkdir()
        (root / "tests").mkdir()
        (root / ".github/workflows").mkdir(parents=True)
        (root / "scripts/ci_static_modules.txt").write_text("tests.test_member\n",
                                                           encoding="utf-8")
        (root / "scripts/ci_node_suites.txt").write_text("", encoding="utf-8")
        (root / "tests/test_member.py").write_text(module_src, encoding="utf-8")
        (root / ".github/workflows/ci.yml").write_text(
            "ci_static_modules.txt ci_node_suites.txt", encoding="utf-8")
        return root

    def test_aiohttp_import_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            rep = GATE.check_ci_manifest(self._root(td, "import aiohttp\n"))
            self.assertFalse(rep["ok"])
            self.assertTrue(any("aiohttp" in e for e in rep["errors"]), rep)

    def test_stdlib_module_passes(self):
        with tempfile.TemporaryDirectory() as td:
            rep = GATE.check_ci_manifest(self._root(td, "import json\nimport re\n"))
            self.assertTrue(rep["ok"], rep)
