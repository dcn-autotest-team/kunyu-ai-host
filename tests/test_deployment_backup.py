"""Offline #192 regression; no service configuration, existing backups or mounts touched."""
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "deploy150" / "git-backup"


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux deployment tooling")
class BackupTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "app"
        self.local = self.root / "local"
        self.mirror = self.root / "missing"
        self.repo.mkdir()
        self.local.mkdir()
        self.env = {"PATH": os.defpath, "HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CEILING_DIRECTORIES": str(self.root),
                    "KUNYU_LOG_DIR": str(self.root / "logs"), "LC_ALL": "C"}

    def another_volume(self):
        if not os.access("/dev/shm", os.W_OK) or self.root.stat().st_dev == Path("/dev/shm").stat().st_dev:
            self.skipTest("requires second temporary filesystem")
        tmp = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(tmp.cleanup)
        self.mirror = Path(tmp.name)

    def run_cmd(self, *cmd, ok=True, code=None):
        p = subprocess.run(cmd, cwd=self.root, env=self.env, input=code, timeout=15,
                           text=True, capture_output=True)
        self.assertEqual(p.returncode == 0, ok, p.stderr + p.stdout)
        return p

    def git_setup(self):
        self.run_cmd("git", "init", "-b", "main", self.repo)
        (self.repo / "README").write_text("fixture")
        self.run_cmd("git", "-C", self.repo, "add", "README")
        self.run_cmd("git", "-C", self.repo, "-c", "user.name=Offline",
                     "-c", "user.email=test@example.invalid", "commit", "-m", "synthetic")

    def bundle(self, *args, ok=True):
        # Redirect the existing deployment constants in memory. Do not execute
        # the deployed script, install a timer, or exercise retention here.
        text = (TOOLS / "backup-git-150.sh").read_text().split("# Retention:")[0]
        text = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
        for key, path in {"REPO": self.repo, "PRIMARY": self.mirror, "SECONDARY": self.local,
                          "LOCK": self.root / "lock"}.items():
            assignment, = [line for line in text.splitlines() if line.startswith(key + "=")]
            text = text.replace(assignment, key + "=" + shlex.quote(str(path)))
        self.assertNotIn("-delete", text)
        self.assertNotIn("/root/", text)
        self.assertNotIn("/mnt/", text)
        return self.run_cmd("bash", "-s", "--", *args, ok=ok, code=text)

    def test_outside_repo_clone_fsck_checksums_and_staleness(self):
        self.another_volume()
        self.git_setup()
        self.bundle("--check", ok=False)
        self.bundle()
        self.bundle("--check")
        dest = self.root / "clone"
        bundle, = self.mirror.glob("*.bundle")
        self.run_cmd("git", "clone", str(bundle), dest)
        self.run_cmd("git", "-C", dest, "fsck", "--full", "--strict")
        self.assertEqual((dest / "README").read_text(), "fixture")
        local = self.local / bundle.name
        old = time.time() - 49 * 3600
        os.utime(local, (old, old))
        self.bundle("--check", ok=False)
        os.utime(local)
        bundle.write_bytes(b"corrupt")
        self.bundle("--check", ok=False)

    def test_missing_volume_keeps_local_and_does_not_create_mount(self):
        self.git_setup()
        self.bundle(ok=False)
        self.assertFalse(self.mirror.exists())
        local, = self.local.glob("*.bundle")
        self.run_cmd("git", "-C", self.repo, "bundle", "verify", local)
        self.assertNotIn(" OK ", (self.local / "backup.log").read_text())

    def test_bundle_failure_leaves_previous_generation_untouched(self):
        self.run_cmd("git", "init", "-b", "main", self.repo)  # no refs to bundle
        previous = self.local / "kunyu-app-20000101-000000.bundle"
        previous.write_bytes(b"previous fixture")
        self.bundle(ok=False)
        self.assertEqual(previous.read_bytes(), b"previous fixture")
        self.assertEqual(list(self.local.glob("*.bundle")), [previous])
        self.assertFalse(list(self.local.glob(".pending.*")))
        self.assertIn("ERROR", (self.local / "backup.log").read_text())

    def db(self, action, *args, ok=True):
        if action != "verify":
            args += ("--local", self.local, "--mirror", self.mirror)
        if action == "create":
            args += ("--repo", self.repo, "--data-path", "legacy")
        return self.run_cmd(sys.executable, "-I", "-B", TOOLS / "backup_sqlite.py",
                            action, *args, ok=ok)

    def fixture(self):
        minutes = self.repo / "非默认目录 #1" / "meetings.db"
        admin = self.repo / "custom" / "admin.db"
        self.env.update(HOST_MINUTES_DIR=str(minutes.parent.relative_to(self.repo)),
                        KUNYU_DATA_ROOT=str(admin.parent), KUNYU_RECORD_DIR=str(self.root / "unused"))
        self.run_cmd(sys.executable, "-I", "-B", "-c",
                     "import sys; sys.path.insert(0, sys.argv[1]); "
                     "from host.minutes.store import init_db; from server import admin_db; "
                     "init_db(sys.argv[2]); admin_db.init_db(sys.argv[3]); "
                     "admin_db.upsert_avatar('fixture', name='Synthetic')", ROOT, minutes, admin)
        db = sqlite3.connect(minutes)
        self.addCleanup(db.close)
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("INSERT INTO meetings(meeting_key,meeting_id) VALUES('k','demo')")
        db.execute("INSERT INTO minutes_docs(meeting_key,md_name,markdown) VALUES('k','demo.md','OK')")
        db.commit()
        self.assertGreater(Path(str(minutes) + "-wal").stat().st_size, 0)
        db.execute("INSERT INTO meetings(meeting_key) VALUES('not committed')")
        return minutes, admin

    def test_committed_wal_restore_and_verify_in_a_fresh_directory(self):
        self.another_volume()
        minutes, _ = self.fixture()
        self.env.update(MEETING_DB=str(minutes), HOST_MINUTES_DIR="not-the-source")
        self.db("create")
        self.db("check")
        self.db("verify", next(self.local.glob("sqlite-*")))
        copy, = self.mirror.glob("sqlite-*")
        recovered = self.root / "restore"
        shutil.copytree(copy, recovered)
        self.db("verify", recovered)
        self.run_cmd(sys.executable, "-I", "-B", "-c",
                     "import sys; sys.path.insert(0, sys.argv[1]); "
                     "from host.minutes.store import list_meetings, lookup_markdown; "
                     "from server.admin_db import list_avatars; "
                     "assert len(list_meetings(db_path=sys.argv[2])) == 1; "
                     "assert lookup_markdown(meeting_id='demo',db_path=sys.argv[2]) == 'OK'; "
                     "assert list_avatars(db_path=sys.argv[3])[0]['name'] == 'Synthetic'",
                     ROOT, recovered / "meetings.db", recovered / "admin.db")
        self.assertEqual(copy.stat().st_mode & 0o077, 0)
        (copy / "admin.db").write_bytes(b"corrupt")
        self.db("check", ok=False)
        self.db("verify", next(self.local.glob("sqlite-*")))

    def test_sqlite_missing_bad_source_and_legacy_path(self):
        _, admin = self.fixture()
        self.env.pop("KUNYU_DATA_ROOT")
        self.db("create", ok=False)
        self.assertFalse((self.repo / "legacy").exists())
        admin.parent.rename(self.repo / "legacy")
        self.env["KUNYU_DATA_ROOT"] = "relative"
        self.db("create", ok=False)
        self.env.pop("KUNYU_DATA_ROOT")
        self.assertFalse(list(self.local.iterdir()))
        self.mirror.mkdir()  # same filesystem must fail, but preserve the local snapshot
        self.db("create", ok=False)
        good, = self.local.glob("sqlite-*")
        self.db("verify", good)
        self.assertFalse(list(self.mirror.iterdir()))
        (self.repo / "legacy/admin.db").write_bytes(b"not SQLite")
        self.db("create", ok=False)
        self.assertEqual(list(self.local.iterdir()), [good])
        self.db("verify", good)

    def test_stale_or_modified_manifest_is_not_success(self):
        self.another_volume()
        self.fixture()
        self.db("create")
        for root in (self.local, self.mirror):
            marker, = root.glob("sqlite-*/manifest.json")
            data = json.loads(marker.read_text())
            data["created"] -= 49 * 3600
            marker.write_text(json.dumps(data))
        self.db("check", ok=False)
        data["files"]["meetings.db"]["rows"]["meetings"] += 1
        marker.write_text(json.dumps(data))
        self.db("verify", marker.parent, ok=False)
