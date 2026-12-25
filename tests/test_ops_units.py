"""Static guards for the ops systemd units and installer.

These files are shipped without a runtime test harness (the installer writes
/etc/systemd/system), so regressions are checked at the text level:

- shell variables inside Exec*= lines must be written as ``$${VAR}``; otherwise
  systemd expands them before the shell sees them and ``${VAR:-default}``
  silently becomes an empty string.
- SenseVoice must not enter a 5s hot loop when 18800 is already occupied.
- the installer must copy each unit once and pair enable/disable for SenseVoice.
"""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
UNITS = ROOT / "deploy" / "systemd"
INSTALLER = ROOT / "scripts" / "install-ops-units.sh"

EXEC_DIRECTIVES = ("ExecStart=", "ExecStartPre=", "ExecCondition=")


def _unit(name: str) -> str:
    return (UNITS / name).read_text(encoding="utf-8")


class UnitEscapingTest(unittest.TestCase):
    def test_shell_variables_are_double_escaped(self):
        offenders = []
        for path in sorted(UNITS.glob("*.service")):
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if not line.lstrip().startswith(EXEC_DIRECTIVES):
                    continue
                # ``$${VAR}`` is the only valid form; a bare ``${VAR}`` or ``$VAR``
                # would be expanded (often to an empty string) by systemd first.
                if re.search(r"(?<!\$)\$\{", line) or re.search(
                    r"(?<![$%])\$[A-Za-z_][A-Za-z0-9_]*", line
                ):
                    offenders.append(f"{path.name}:{lineno}: {line.strip()}")
        self.assertEqual(offenders, [], "\n".join(offenders))


class SenseVoiceUnitTest(unittest.TestCase):
    def test_port_occupied_does_not_hot_loop(self):
        text = _unit("kunyu-sensevoice.service")
        self.assertIn("ExecStartPre=", text)
        self.assertIn("SENSEVOICE_PORT", text)
        self.assertIn("Restart=on-failure", text)
        self.assertIn("RestartSec=10", text)
        self.assertIn("StartLimitIntervalSec=300", text)
        self.assertIn("StartLimitBurst=5", text)
        self.assertNotIn("Restart=always", text)

    def test_paths_are_overridable(self):
        text = _unit("kunyu-sensevoice.service")
        for key in ("SENSEVOICE_DIR", "SENSEVOICE_PYTHON", "SENSEVOICE_SERVER"):
            self.assertIn(key, text)


class SharedInterpreterTest(unittest.TestCase):
    def test_units_use_kunyu_python(self):
        names = (
            "kunyu-engines.service",
            "kunyu-branch-watch.service",
            "kunyu-storage-alert.service",
            "kunyu-record-cleanup.service",
            "kunyu-backup-sqlite.service",
        )
        for name in names:
            with self.subTest(unit=name):
                self.assertIn("KUNYU_PYTHON", _unit(name))

    def test_env_templates_document_kunyu_python(self):
        for name in ("storage.env.example", "engines.env.example", "backup.env.example"):
            with self.subTest(template=name):
                self.assertIn(
                    "KUNYU_PYTHON", (UNITS / name).read_text(encoding="utf-8")
                )


class InstallerTest(unittest.TestCase):
    def test_each_unit_is_installed_once(self):
        text = INSTALLER.read_text(encoding="utf-8")
        install_line = 'install -m 644 "$REPO_DIR/deploy/systemd/$unit" "$UNIT_DIR/"'
        self.assertEqual(text.count(install_line), 1)

    def test_sensevoice_enable_disable_are_paired(self):
        text = INSTALLER.read_text(encoding="utf-8")
        self.assertIn("systemctl enable kunyu-sensevoice.service", text)
        self.assertIn("systemctl disable kunyu-sensevoice.service", text)
        self.assertIn('[ "$ENGINES" = 1 ]', text)

    def test_storage_template_is_placed_not_required(self):
        text = INSTALLER.read_text(encoding="utf-8")
        self.assertIn('place_env_template "$REPO_DIR/deploy/systemd/storage.env.example"', text)


class AppLogUnitTest(unittest.TestCase):
    def test_only_explicit_opt_in_can_rotate_app_log(self):
        # Keep the static gate independent of the optional logrotate harness.
        policy = (ROOT / "deploy/logrotate/kunyu-app.conf").read_text(encoding="utf-8")
        self.assertEqual([line.strip() for line in policy.splitlines()
                          if line.strip() and not line.lstrip().startswith("#")], [
            "/root/kunyu-app/logs/app.log {", "daily", "maxsize 40M", "rotate 14",
            "maxage 14", "compress", "nodelaycompress", "nodateext", "notifempty",
            "nomissingok", "copytruncate", "}",
            "/root/kunyu-app/logs/monitor.log {", "daily", "maxsize 20M", "rotate 7",
            "maxage 7", "compress", "nodelaycompress", "nodateext", "notifempty",
            "nomissingok", "copytruncate", "}",
            "/root/kunyu-app/logs/voice-auth-audit.log {", "daily", "maxsize 20M",
            "rotate 14", "maxage 14", "compress", "nodelaycompress", "nodateext",
            "notifempty", "nomissingok", "copytruncate", "}",
        ])
        name = "kunyu-app-logrotate"
        self.assertNotIn(name, INSTALLER.read_text(encoding="utf-8"))
        timer = _unit(name + ".timer")
        self.assertIn("OnUnitInactiveSec=15min", timer)
        self.assertIn("Unit=kunyu-app-logrotate.service", timer)
        service = _unit(name + ".service")
        self.assertIn("StateDirectory=kunyu-app-logrotate", service)
        self.assertIn("ReadWritePaths=/root/kunyu-app/logs", service)
        self.assertEqual([s.strip() for s in service.splitlines() if s.strip().startswith("Exec")], [
            "ExecStart=/usr/sbin/logrotate --state /var/lib/kunyu-app-logrotate/status "
            "/etc/kunyu-ops/kunyu-app-logrotate.conf",
        ])


class PublicEntryCheckUnitTest(unittest.TestCase):
    """#256：自环探针接进现有 ops timer，跳闸口径与 RUNBOOK 入口一起钉住。"""

    def test_timer_repeats_every_15_min(self):
        text = _unit("kunyu-public-entry-check.timer")
        self.assertIn("OnUnitInactiveSec=15min", text)
        self.assertIn("Unit=kunyu-public-entry-check.service", text)

    def test_service_runs_probe_with_fallback_and_json(self):
        text = _unit("kunyu-public-entry-check.service")
        for needle in ("scripts/public_entry_probe.py", "--fallback-url",
                       "--auth-env KUNYU_PUBLIC_PROBE_AUTH", "--json",
                       "KUNYU_PUBLIC_PROBE_URL"):
            self.assertIn(needle, text)
        self.assertIn(
            "Documentation=file:///root/kunyu-app/deploy/docs/RUNBOOK-SELF-LOOP.md",
            text)
        self.assertTrue((ROOT / "deploy/docs/RUNBOOK-SELF-LOOP.md").is_file())

    def test_env_template_names_the_three_inputs(self):
        text = (UNITS / "public-entry.env.example").read_text(encoding="utf-8")
        for key in ("KUNYU_PUBLIC_PROBE_URL", "KUNYU_PUBLIC_PROBE_FALLBACK_URL",
                    "KUNYU_PUBLIC_PROBE_AUTH"):
            self.assertIn(key, text)

    def test_installer_covers_units_and_template(self):
        text = INSTALLER.read_text(encoding="utf-8")
        self.assertIn("kunyu-public-entry-check.service", text)
        self.assertIn("kunyu-public-entry-check.timer", text)
        self.assertIn(
            'place_env_template "$REPO_DIR/deploy/systemd/public-entry.env.example"',
            text)


if __name__ == "__main__":
    unittest.main()
