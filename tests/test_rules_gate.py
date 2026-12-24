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


class EnvAliasTest(unittest.TestCase):
    @staticmethod
    def _root(td, *, base="http://127.0.0.1:18010/v1", model="qwen4-35b",
              secondary_base="", secondary_model=""):
        root = Path(td)
        (root / "host").mkdir()
        (root / "tests/baseline/x").mkdir(parents=True)
        (root / "AGENTS.md").write_text(
            "唯一基线：`tests/baseline/x/{asr,tts}`", encoding="utf-8")
        (root / "tests/baseline/x/render.json").write_text(
            json.dumps({"per_call": [{"fps": 30}]}), encoding="utf-8")
        (root / "host/llm_pool.py").write_text(
            'DEFAULT_PRIMARY_BASE = "http://127.0.0.1:18010/v1"\n'
            'DEFAULT_PRIMARY_MODEL = "qwen4-35b"\n'
            'DEFAULT_SECONDARY_BASE = "http://127.0.0.1:3425/v1"\n'
            'DEFAULT_SECONDARY_MODEL = "npu/deepseek-v41-flash-1214-w4a8"\n',
            encoding="utf-8")
        lines = [
            "KUNYU_RENDER_FPS=30",
            "REMOTE_RENDER_AUDIO_FIRST_VIDEO=delay",
            "REMOTE_RENDER_FIRST_CHUNK_SEC=1.28",
            "REMOTE_RENDER_CHUNK_SEC=1.6",
            "REMOTE_RENDER_CHUNK_MIN_SEC=1.2",
            "LLM_DISABLE_THINKING=1",
            f"MAGPIE_BASE_URL={base}",
            f"HOST_LLM_MODEL={model}",
        ]
        if secondary_base:
            lines.append(f"HOST_LLM_SECONDARY_BASE={secondary_base}")
        if secondary_model:
            lines.append(f"HOST_LLM_SECONDARY_MODEL={secondary_model}")
        (root / ".env.example").write_text("\n".join(lines) + "\n",
                                           encoding="utf-8")
        return root

    def test_valid_example_matches_pool_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            rep = GATE.check_config(self._root(td))
            self.assertTrue(rep["ok"], rep["errors"])

    def test_retired_primary_alias_and_port_are_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td, base="http://127.0.0.1:3425/v1",
                              model="npu/deepseek-v41-flash-1017-w4a8")
            rep = GATE.check_config(root)
            self.assertFalse(rep["ok"])
            joined = "\n".join(rep["errors"])
            self.assertIn("MAGPIE_BASE_URL", joined)
            self.assertIn("HOST_LLM_MODEL", joined)

    def test_primary_equal_to_secondary_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(
                td, secondary_base="http://127.0.0.1:18010/v1",
                secondary_model="npu/deepseek-v41-flash-1214-w4a8")
            rep = GATE.check_config(root)
            self.assertFalse(rep["ok"])
            self.assertTrue(any("secondary" in e for e in rep["errors"]), rep)

    def test_cli_root_checks_requested_tree(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = GATE.main(["--root", str(root), "--only", "config", "--json"])
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertTrue(json.loads(buf.getvalue())["ok"])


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


class AudioPacingRuleTest(unittest.TestCase):
    """2026-12-24 缓存播报卡顿回归：audio-only 不得退回渲染循环固定 20ms。"""

    @staticmethod
    def _root(td, *, loop_wait="", with_pacer=True, with_test=True):
        root = Path(td)
        (root / "avatars").mkdir()
        (root / "tests").mkdir()
        pacer = (
            "    def _af_pacer_loop(self):\n"
            "        meta = dict(meta)\n"
            "        if meta.pop('_af_direct_audio', False):\n"
            "            pass\n"
            if with_pacer else "")
        (root / "avatars/remote_m150_avatar.py").write_text(
            "class RemoteMuseAvatar:\n"
            "    def enqueue_audio_only_pcm(self):\n"
            "        self._af_audio_queue.put(1)\n"
            "    def _render_audio_first_loop(self):\n"
            "        deadline = None\n"
            + (f"        {loop_wait}\n" if loop_wait else "")
            + pacer, encoding="utf-8")
        (root / "avatars/fixed_cache_player.py").write_text(
            "class CachedClipPlayer:\n"
            "    def _run_audio_only(self):\n"
            "        avatar.enqueue_audio_only_pcm()\n", encoding="utf-8")
        (root / "tests/test_remote_m150.py").write_text(
            "class AudioOnlyPacerPacingTest(unittest.TestCase):\n    pass\n"
            if with_test else "", encoding="utf-8")
        return root

    def test_good_tree_passes(self):
        with tempfile.TemporaryDirectory() as td:
            rep = GATE.check_audio_pacing(self._root(td))
            self.assertTrue(rep["ok"], rep)

    def test_fixed_sleep_and_missing_pacer_are_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            rep = GATE.check_audio_pacing(
                self._root(td, loop_wait="quit_event.wait(0.02)", with_pacer=False,
                           with_test=False))
            self.assertFalse(rep["ok"])
            joined = "\n".join(rep["errors"])
            self.assertIn("quit_event.wait(0.02)", joined)
            self.assertIn("_af_direct_audio", joined)
            self.assertIn("AudioOnlyPacerPacingTest", joined)
