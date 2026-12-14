"""#271 部署一致性备料：迁移脚本与备份保留清理的契约测试（stdlib-only）。

这些脚本不在本机执行迁移，只验证：
- bash 语法；默认 dry-run 不做任何写操作且打印将执行的 rsync/换链步骤；
- --help 覆盖 --apply/--rollback/--src/--dest；
- 目标命中 /mnt/data 前缀时拒绝；
- prune-backups 按文件名时间戳识别代次、dry-run 只列清单、--apply 才删、
  匹配不到任何代次时报错退出（不静默“完成”）。
"""
import calendar
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATE = ROOT / "scripts" / "migrate-record-dir.sh"
PRUNE = ROOT / "scripts" / "prune-backups.sh"

def _find_bash():
    """Windows 的 PATH 里常有不能执行的 bash 存根（WindowsApps/WSL），优先真正可用的。"""
    candidates = [shutil.which("bash"), "/bin/bash", "/usr/bin/bash",
                  "C:/Program Files/Git/bin/bash.exe",
                  "C:/Program Files/Git/usr/bin/bash.exe"]
    for candidate in candidates:
        if not candidate or not Path(candidate).exists():
            continue
        try:
            probe = subprocess.run([candidate, "-c", "echo ok"], capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=30)
        except OSError:
            continue
        if probe.returncode == 0 and probe.stdout.strip() == "ok":
            return candidate
    return None


BASH = _find_bash()

def posix(path) -> str:
    """Git Bash 只认 POSIX 绝对路径；Windows 下用 cygpath 转换。"""
    text = Path(path).as_posix()
    if os.name != "nt" or text.startswith("/"):
        return text
    out = subprocess.run(
        [BASH, "-lc", f"cygpath -u -- '{text}'"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=True, timeout=30,
    )
    return out.stdout.strip()


def run(script: Path, args=None, env=None):
    merged = os.environ.copy()
    merged.update(env or {})
    merged["LC_ALL"] = "C"
    return subprocess.run(
        [BASH, script.as_posix(), *(args or [])],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=merged, timeout=180,
    )


def snapshot(root: Path):
    return sorted(
        (p.relative_to(root).as_posix(), p.is_symlink())
        for p in root.rglob("*")
    )


def epoch(day: str) -> float:
    return float(calendar.timegm(time.strptime(day, "%Y-%m-%d")))


def fake_mount_env(base: Path, env: dict) -> dict:
    """--apply 需要 findmnt 报“独立挂载”；临时目录里用假 findmnt 覆盖。"""
    bindir = base / "fakebin"
    bindir.mkdir(exist_ok=True)
    probe = bindir / "findmnt"
    probe.write_text("#!/bin/sh\nprintf '%s\\n' /mnt/data2\n", encoding="utf-8")
    probe.chmod(0o755)
    merged = dict(env)
    merged["PATH"] = posix(bindir) + ":" + os.environ.get("PATH", "")
    return merged


def shim_env(base: Path, env: dict, name: str, body: str) -> dict:
    """用假可执行文件覆盖某个命令（如让 rsync/ln 固定失败）。"""
    bindir = base / f"fakebin-{name}"
    bindir.mkdir(exist_ok=True)
    script = bindir / name
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)
    merged = dict(env)
    merged["PATH"] = posix(bindir) + ":" + merged.get("PATH", "")
    return merged


@unittest.skipUnless(BASH, "需要 bash（GitHub CI 为 Ubuntu，本机为 Git Bash）")
class MigrateRecordDirContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.src = self.base / "src" / "record"
        self.src.mkdir(parents=True)
        (self.src / "meeting-1.mp4").write_bytes(b"x" * 16)
        self.dest_parent = self.base / "disk"
        self.dest_parent.mkdir()
        self.dest = self.dest_parent / "kunyu-record"
        self.env = {
            "KUNYU_RECORD_SRC": posix(self.src),
            "KUNYU_RECORD_DEST": posix(self.dest),
        }

    def test_bash_syntax(self):
        result = subprocess.run([BASH, "-n", MIGRATE.as_posix()], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_help_covers_apply_rollback_and_paths(self):
        result = run(MIGRATE, ["--help"])
        self.assertEqual(result.returncode, 0, result.stderr)
        for flag in ("--apply", "--rollback", "--src", "--dest"):
            self.assertIn(flag, result.stdout)

    def test_default_dry_run_prints_plan_and_writes_nothing(self):
        before = snapshot(self.base)
        result = run(MIGRATE, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("rsync -a", result.stdout)
        self.assertIn("mv -T", result.stdout)
        self.assertIn("ln -s", result.stdout)
        self.assertIn("dry-run", result.stdout)
        self.assertEqual(snapshot(self.base), before)
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.src.is_symlink())

    def test_src_dest_flags_reuse_for_phase_two(self):
        backup_src = self.base / "kunyu-backups"
        backup_src.mkdir()
        (backup_src / "README").write_text("x", encoding="utf-8")
        backup_dest = self.dest_parent / "kunyu-backups"
        before = snapshot(self.base)
        result = run(MIGRATE, ["--src", posix(backup_src), "--dest", posix(backup_dest)], env={})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(posix(backup_src), result.stdout)
        self.assertIn(posix(backup_dest), result.stdout)
        self.assertEqual(snapshot(self.base), before)

    def test_refuses_dest_under_mnt_data(self):
        before = snapshot(self.base)
        result = run(MIGRATE, env={"KUNYU_RECORD_SRC": posix(self.src),
                                   "KUNYU_RECORD_DEST": "/mnt/data/kunyu-record"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("/mnt/data", result.stderr)
        self.assertIn("拒绝", result.stderr)
        self.assertEqual(snapshot(self.base), before)

    @unittest.skipIf(os.name == "nt", "Windows 创建软链需要额外权限；Linux CI 覆盖")
    def test_already_migrated_is_noop(self):
        self.dest.mkdir()
        (self.dest / "meeting-1.mp4").write_bytes(b"x" * 16)
        tmp_link = self.src.with_name("record.link")
        os.symlink(self.dest, tmp_link)
        shutil.rmtree(self.src)
        os.rename(tmp_link, self.src)
        before = snapshot(self.base)
        result = run(MIGRATE, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("已迁移", result.stdout)
        self.assertEqual(snapshot(self.base), before)

    @unittest.skipIf(os.name == "nt", "Windows 建软链需额外权限；Linux CI 覆盖 apply/rollback")
    def test_apply_then_rollback_roundtrip(self):
        env = fake_mount_env(self.base, self.env)
        applied = run(MIGRATE, ["--apply"], env=env)
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue(self.src.is_symlink())
        self.assertEqual(Path(os.path.realpath(self.src)), Path(os.path.realpath(self.dest)))
        self.assertTrue((self.dest / "meeting-1.mp4").exists())
        baks = sorted(self.src.parent.glob("record.bak-*"))
        self.assertEqual(len(baks), 1, baks)
        self.assertTrue(baks[0].is_dir())

        rolled = run(MIGRATE, ["--rollback"],
                     env={**env, "KUNYU_RECORD_BAK": posix(baks[0])})
        self.assertEqual(rolled.returncode, 0, rolled.stdout + rolled.stderr)
        self.assertFalse(self.src.is_symlink(), "回滚后源路径不能再是软链")
        self.assertTrue(self.src.is_dir())
        self.assertTrue((self.src / "meeting-1.mp4").exists())
        self.assertTrue(self.dest.exists(), "回滚不删除目标数据")
        # 从源路径写一次：若仍是软链，写入会落到旧盘 dest，这里必须落在源侧。
        probe = self.src / "rollback-probe.bin"
        probe.write_bytes(b"rolled-back-local")
        self.assertTrue(probe.exists())
        self.assertFalse((self.dest / "rollback-probe.bin").exists())
        self.assertTrue(baks[0].exists(), "迁移前基线 .bak-* 保留")

    @unittest.skipIf(os.name == "nt", "命令 shim 与软链在 Windows 不可靠；Linux CI 覆盖")
    def test_apply_copy_failure_keeps_source_directory(self):
        env = shim_env(self.base, fake_mount_env(self.base, self.env), "rsync", "#!/bin/sh\nexit 1\n")
        result = run(MIGRATE, ["--apply"], env=env)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.src.is_dir(), "失败后源必须是真目录")
        self.assertFalse(self.src.is_symlink())
        self.assertTrue((self.src / "meeting-1.mp4").exists())
        self.assertFalse(self.dest.exists(), "拷贝失败不得发布目标")
        self.assertIn("源目录未改动", result.stdout + result.stderr)

    @unittest.skipIf(os.name == "nt", "命令 shim 与软链在 Windows 不可靠；Linux CI 覆盖")
    def test_apply_switch_failure_keeps_source_directory(self):
        env = shim_env(self.base, fake_mount_env(self.base, self.env), "ln", "#!/bin/sh\nexit 1\n")
        result = run(MIGRATE, ["--apply"], env=env)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.src.is_dir(), "换链失败后源必须仍是真目录")
        self.assertFalse(self.src.is_symlink())
        self.assertTrue((self.src / "meeting-1.mp4").exists())
        self.assertEqual(list(self.src.parent.glob(".record.link.*")), [], "不得残留临时软链")
        self.assertTrue((self.dest / "meeting-1.mp4").exists(), "已校验的目标副本可保留供重跑")

    @unittest.skipIf(os.name == "nt", "命令 shim 与软链在 Windows 不可靠；Linux CI 覆盖")
    def test_rollback_copy_failure_restores_symlink(self):
        env = fake_mount_env(self.base, self.env)
        applied = run(MIGRATE, ["--apply"], env=env)
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        baks = sorted(self.src.parent.glob("record.bak-*"))
        self.assertEqual(len(baks), 1, baks)

        env_fail = shim_env(self.base, env, "rsync", "#!/bin/sh\nexit 1\n")
        rolled = run(MIGRATE, ["--rollback"],
                     env={**env_fail, "KUNYU_RECORD_BAK": posix(baks[0])})
        self.assertNotEqual(rolled.returncode, 0, rolled.stdout + rolled.stderr)
        self.assertTrue(self.src.is_symlink(), "迁回失败必须恢复为链侧，不能无源路径")
        self.assertEqual(Path(os.path.realpath(self.src)), Path(os.path.realpath(self.dest)))
        self.assertTrue((self.dest / "meeting-1.mp4").exists())
        self.assertEqual(list(self.src.parent.glob(".record.rollback.*")), [], "不得残留迁回临时目录")


@unittest.skipUnless(BASH, "需要 bash")
class PruneBackupsContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "kunyu-backups"
        (self.root / "git").mkdir(parents=True)

    def add_generation(self, day: str, stamp: str, payload: bytes = b"x" * 8):
        bundle = self.root / "git" / f"kunyu-app-{stamp}.bundle"
        sidecar = self.root / "git" / f"kunyu-app-{stamp}.bundle.sha256"
        bundle.write_bytes(payload)
        sidecar.write_bytes(b"digest")
        for path in (bundle, sidecar):
            os.utime(path, (epoch(day), epoch(day)))
        return bundle, sidecar

    def add_snapshot_dir(self, stamp: str) -> Path:
        folder = self.root / "sqlite" / f"sqlite-{stamp}"
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text("{}", encoding="utf-8")
        return folder

    def test_bash_syntax(self):
        result = subprocess.run([BASH, "-n", PRUNE.as_posix()], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_help_mentions_apply_and_keeps(self):
        result = run(PRUNE, ["--help"])
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in ("--apply", "--daily-keep", "--weekly-keep"):
            self.assertIn(text, result.stdout)

    def test_dry_run_lists_plan_and_deletes_nothing(self):
        self.add_generation("2026-12-13", "20261213-030000")
        self.add_generation("2026-12-06", "20261206-030000")
        self.add_generation("2026-11-29", "20261129-030000")
        (self.root / "README").write_text("not a backup", encoding="utf-8")
        before = snapshot(self.root)
        result = run(PRUNE, ["--root", posix(self.root), "--daily-keep", "1", "--weekly-keep", "1"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("DELETE", result.stdout)
        self.assertIn("KEEP", result.stdout)
        self.assertIn("dry-run", result.stdout)
        self.assertEqual(snapshot(self.root), before)

    def test_apply_removes_only_generations_outside_policy(self):
        keep_bundle, keep_sidecar = self.add_generation("2026-12-13", "20261213-030000")
        drop_bundle, drop_sidecar = self.add_generation("2026-11-22", "20261122-030000")
        result = run(PRUNE, ["--root", posix(self.root), "--daily-keep", "1",
                             "--weekly-keep", "0", "--apply"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(keep_bundle.exists() and keep_sidecar.exists())
        self.assertFalse(drop_bundle.exists())
        self.assertFalse(drop_sidecar.exists(), "sidecar 必须与 bundle 同代次一起删除")
        self.assertIn("清理完成", result.stdout)

    def test_no_matching_generation_is_an_error(self):
        (self.root / "git" / "README").write_text("x", encoding="utf-8")
        result = run(PRUNE, ["--root", posix(self.root)])
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("未匹配到任何备份代次", result.stderr)
        self.assertNotIn("清理完成", result.stdout)

    def test_hidden_staging_entries_are_not_generations(self):
        stage = self.root / ".staging-20261213-030000"
        stage.mkdir()
        (stage / "voice.bin").write_bytes(b"x")
        result = run(PRUNE, ["--root", posix(self.root)])
        self.assertEqual(result.returncode, 2)
        self.assertIn("未匹配到任何备份代次", result.stderr)

    def test_directory_generations_are_matched_and_counted(self):
        folder = self.add_snapshot_dir("20261101T010000123456Z")
        result = run(PRUNE, ["--root", posix(self.root), "--daily-keep", "1"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SERIES", result.stdout)
        self.assertIn("sqlite-@", result.stdout)
        self.assertTrue(folder.exists())


if __name__ == "__main__":
    unittest.main()
