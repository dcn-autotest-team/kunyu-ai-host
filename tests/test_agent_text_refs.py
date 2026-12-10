"""agent_text_gate 的引用解析（references）：缺失、歧义、裸名唯一命中。

每个用例在临时目录里搭一个最小的“仓库”（AGENTS.md + 若干 .md），不读线上
/root/kunyu-app，因此线上文档怎么改都不会让这些断言变红。
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = REPO_ROOT / "scripts" / "agent_text_gate.py"


def load_gate():
    spec = importlib.util.spec_from_file_location("agent_text_gate_under_test", GATE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


GATE = load_gate()


class RefFixture(unittest.TestCase):
    """临时仓库夹具：put() 造文件，agents() 写 AGENTS.md，check() 跑检查。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def put(self, rel, text=""):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def agents(self, *lines):
        return self.put("AGENTS.md", "\n".join(lines) + "\n")

    def check(self):
        return GATE.check_references(root=str(self.root))

    def gate_cli(self, *args, env_extra=None):
        env = dict(os.environ)
        env["KUNYU_APP_ROOT"] = str(self.root)
        env["KUNYU_DEPLOY_ROOT"] = str(self.root)
        env.update(env_extra or {})
        return subprocess.run([sys.executable, str(GATE_PATH), *args],
                              cwd=str(self.root), capture_output=True, text=True,
                              env=env, timeout=120)


class BareNameUniqueTest(RefFixture):
    def test_bare_name_with_single_hit_resolves(self):
        self.put("deploy/docs/RUNBOOK.md", "# runbook\n")
        self.agents("运维见 `RUNBOOK.md`。")
        rep = self.check()
        self.assertEqual(rep["referenced"], 1)
        self.assertEqual(rep["ok"], 1)
        self.assertEqual(rep["missing"], [])
        self.assertEqual(rep["ambiguous"], [])

    def test_bare_name_deep_in_tree_still_resolves(self):
        self.put("deploy/docs/archive/2026/NOTES.md", "# notes\n")
        self.agents("旧笔记 `NOTES.md`。")
        rep = self.check()
        self.assertEqual((rep["ok"], rep["missing"], rep["ambiguous"]), (1, [], []))

    def test_duplicate_name_in_excluded_dir_is_not_ambiguous(self):
        # venv/data 里的同名文件不是文档，不能把引用判成歧义
        self.put("deploy/docs/RUNBOOK.md", "# runbook\n")
        self.put("venv/lib/RUNBOOK.md", "# copy inside venv\n")
        self.put("data/RUNBOOK.md", "# copy inside data\n")
        self.agents("运维见 `RUNBOOK.md`。")
        rep = self.check()
        self.assertEqual((rep["ok"], rep["ambiguous"]), (1, []))

    def test_path_reference_resolves(self):
        self.put("deploy/docs/POLICY.md", "# policy\n")
        self.agents("门禁见 `deploy/docs/POLICY.md`。")
        rep = self.check()
        self.assertEqual((rep["ok"], rep["missing"]), (1, []))


class MissingReferenceTest(RefFixture):
    def test_missing_path_reference_is_reported(self):
        self.agents("旧文档 `deploy/docs/NO-SUCH-DOC.md`。")
        rep = self.check()
        self.assertIn("deploy/docs/NO-SUCH-DOC.md", rep["missing"])
        self.assertEqual(rep["ambiguous"], [])

    def test_missing_bare_name_is_reported(self):
        self.agents("引用了一个不存在的 `GHOST.md`。")
        rep = self.check()
        self.assertEqual(rep["missing"], ["GHOST.md"])
        self.assertEqual(rep["ok"], 0)

    def test_missing_reference_blocks_the_gate(self):
        self.agents("旧文档 `deploy/docs/NO-SUCH-DOC.md`。")
        report = {"references": self.check()}
        self.assertIn("references", GATE.hard_violations(report))


class AmbiguousReferenceTest(RefFixture):
    def test_two_copies_of_a_bare_name_are_ambiguous(self):
        self.put("deploy/docs/RUNBOOK.md", "# runbook\n")
        self.put("docs/RUNBOOK.md", "# older runbook\n")
        self.agents("运维见 `RUNBOOK.md`。")
        rep = self.check()
        self.assertEqual(rep["ok"], 0)
        self.assertEqual(rep["missing"], [])
        self.assertEqual(len(rep["ambiguous"]), 1)
        entry = rep["ambiguous"][0]
        self.assertEqual(entry["name"], "RUNBOOK.md")
        self.assertEqual(entry["count"], 2)
        self.assertEqual(entry["paths"], ["deploy/docs/RUNBOOK.md", "docs/RUNBOOK.md"])
        json.dumps(rep)  # --json 要能序列化

    def test_three_copies_count_every_hit(self):
        for rel in ("a/X.md", "b/c/X.md", "deploy/docs/X.md"):
            self.put(rel, "# x\n")
        self.agents("`X.md`")
        entry = self.check()["ambiguous"][0]
        self.assertEqual(entry["count"], 3)
        self.assertEqual(len(entry["paths"]), 3)

    def test_ambiguity_blocks_the_gate(self):
        self.put("deploy/docs/RUNBOOK.md", "# runbook\n")
        self.put("docs/RUNBOOK.md", "# older runbook\n")
        self.agents("运维见 `RUNBOOK.md`。")
        report = {"references": self.check()}
        self.assertIn("references", GATE.hard_violations(report))

    def test_clean_tree_does_not_block_the_gate(self):
        self.put("deploy/docs/RUNBOOK.md", "# runbook\n")
        self.agents("运维见 `deploy/docs/RUNBOOK.md` 与 `RUNBOOK.md`。")
        report = {"references": self.check()}
        self.assertNotIn("references", GATE.hard_violations(report))

    def test_missing_and_ambiguous_are_reported_together(self):
        self.put("a/X.md", "# x\n")
        self.put("b/X.md", "# x\n")
        self.agents("`X.md` 和 `deploy/docs/GONE.md`。")
        rep = self.check()
        self.assertEqual(rep["missing"], ["deploy/docs/GONE.md"])
        self.assertEqual([a["name"] for a in rep["ambiguous"]], ["X.md"])


class GateCliTest(RefFixture):
    def test_cli_exit_0_on_clean_refs(self):
        self.put("deploy/docs/RUNBOOK.md", "# runbook\n")
        self.agents("运维见 `deploy/docs/RUNBOOK.md`。")
        proc = self.gate_cli("--refs-only", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertEqual(rep["references"]["ambiguous"], [])
        self.assertEqual(rep["violations"], [])

    def test_cli_exit_1_on_ambiguous_ref(self):
        self.put("deploy/docs/RUNBOOK.md", "# runbook\n")
        self.put("docs/RUNBOOK.md", "# older runbook\n")
        self.agents("运维见 `RUNBOOK.md`。")
        proc = self.gate_cli("--refs-only", "--json")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertEqual([a["name"] for a in rep["references"]["ambiguous"]], ["RUNBOOK.md"])
        self.assertIn("references", rep["violations"])


if __name__ == "__main__":
    unittest.main()
