"""Offline safety tests for deploy/agent/deploy.sh (.env parsing, read-only preflight)."""
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "agent" / "deploy.sh"


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux deployment tooling")
class DeployEnvSafetyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.app = self.root / "app"
        self.script = self.app / "deploy" / "agent" / "deploy.sh"
        self.docker_dir = self.app / "deploy" / "docker"
        self.state = self.root / "state"
        for path in (self.script.parent, self.docker_dir, self.state / "certs",
                     self.state / "data", self.state / "meeting_host"):
            path.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SCRIPT, self.script)
        self.script.chmod(self.script.stat().st_mode | stat.S_IXUSR)
        (self.state / "config.yaml").write_text("REF_FILE: zh_meet_m01\n", encoding="utf-8")
        (self.state / "certs" / "cert.pem").write_text("cert\n", encoding="utf-8")
        (self.state / "certs" / "key.pem").write_text("key\n", encoding="utf-8")
        self.env_file = self.docker_dir / ".env"
        self.pwn = []

    def write_env(self, text):
        self.env_file.write_text(text, encoding="utf-8")

    def marker(self, name):
        path = self.root / name
        self.pwn.append(path)
        return path

    def run_script(self, *args, extra_env=None):
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.root),
            "LC_ALL": "C",
        }
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["/bin/bash", str(self.script), *args],
            cwd=self.root, env=env, capture_output=True, text=True, timeout=30)

    def assert_no_injection(self):
        for path in self.pwn:
            self.assertFalse(path.exists(), f"injection executed: {path}")

    def test_static_no_shell_source_of_env_file(self):
        text = SCRIPT.read_text(encoding="utf-8")
        lines = [line.strip() for line in text.splitlines()
                 if not line.lstrip().startswith("#")]
        self.assertFalse(any(line.startswith(". ") or line.startswith("source ")
                             for line in lines))
        self.assertNotIn("set -a", text)
        self.assertIn("parse_env_file", text)

    def test_backup_literal_parsing_does_not_execute_metacharacters(self):
        pwn_dollar = self.marker("pwn-dollar")
        pwn_tick = self.marker("pwn-tick")
        pwn_semi = self.marker("pwn-semi")
        pwn_dq = self.marker("pwn-dq")
        pwn_sq = self.marker("pwn-sq")
        self.write_env(
            f"KUNYU_STATE_DIR={self.state}\n"
            f"INJ_DOLLAR=$(touch {pwn_dollar})\n"
            f"INJ_BACKTICK=`touch {pwn_tick}`\n"
            f"INJ_SEMI=x; touch {pwn_semi}\n"
            f"INJ_DQ=\"$(touch {pwn_dq})\"\n"
            f"INJ_SQ='$(touch {pwn_sq})'\n"
            "WITH_COMMENT=\"hello world\" # trailing comment\n"
            "URL=https://example.invalid/path#fragment\n"
            f"KUNYU_STATE_DIR=\"{self.state}\" # inline comment\n"
        )
        result = self.run_script("backup")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assert_no_injection()
        backups = list((self.state / "backups").glob("kunyu-state-*.tar.gz"))
        self.assertEqual(len(backups), 1)
        self.assertTrue(backups[0].is_file())

    def test_literal_value_is_used_as_path_without_execution(self):
        literal_name = "state-$(touch pwn-literal)"
        literal_state = self.root / literal_name
        for path in (literal_state / "certs", literal_state / "data",
                     literal_state / "meeting_host"):
            path.mkdir(parents=True, exist_ok=True)
        (literal_state / "config.yaml").write_text("REF_VALUE: literal\n", encoding="utf-8")
        (literal_state / "certs" / "cert.pem").write_text("c\n", encoding="utf-8")
        (literal_state / "certs" / "key.pem").write_text("k\n", encoding="utf-8")
        self.pwn.append(self.root / "pwn-literal")
        self.write_env(f"KUNYU_STATE_DIR='{literal_name}'\n")
        result = self.run_script("backup")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue(list((literal_state / "backups").glob("kunyu-state-*.tar.gz")))
        self.assert_no_injection()

    def test_preflight_is_read_only_and_never_executes_env(self):
        pwn = self.marker("pwn-preflight")
        fake_bin = self.root / "fake-bin"
        fake_bin.mkdir()
        fake_docker = fake_bin / "docker"
        fake_docker.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        fake_docker.chmod(0o755)
        self.write_env(
            f"KUNYU_STATE_DIR={self.state}\n"
            f"PWN=$(touch {pwn})\n"
            f"PWN_BACKTICK=`touch {self.marker('pwn-preflight-tick')}`\n"
        )
        result = self.run_script("preflight", "--json",
                                 extra_env={"PATH": f"{fake_bin}:{os.environ['PATH']}"})
        self.assertNotEqual(result.returncode, 0)
        self.assert_no_injection()
        self.assertFalse((self.state / "backups").exists())

    def test_shell_control_variable_names_are_ignored(self):
        evil = self.root / "evil.sh"
        evil.write_text(f"touch {self.root / 'pwn-bash-env'}\n", encoding="utf-8")
        self.write_env(
            f"KUNYU_STATE_DIR={self.state}\n"
            "PATH=/nonexistent\n"
            "IFS=X\n"
            f"BASH_ENV={evil}\n"
            "LD_PRELOAD=/nonexistent/lib.so\n"
        )
        result = self.run_script("backup")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("忽略 .env 中的 shell 控制变量名", result.stderr)
        self.assertFalse((self.root / "pwn-bash-env").exists())
        self.assertTrue(list((self.state / "backups").glob("kunyu-state-*.tar.gz")))


if __name__ == "__main__":
    unittest.main()
