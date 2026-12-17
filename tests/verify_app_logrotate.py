"""#252: python3 tests/verify_app_logrotate.py (requires logrotate + gzip).

Only fixed synthetic logs in a private directory; never read production logs or
use the system state file. The writer stays open but pauses during each copy.
This verifies append continuity, not losslessness under concurrent writes.
"""
import gzip
from pathlib import Path
import subprocess
import tempfile
import unittest

POLICY = Path(__file__).resolve().parents[1] / "deploy/logrotate/kunyu-app.conf"


def isolated_config():
    # Reject extra stanzas, hooks or includes before invoking a system tool.
    lines = [s.strip() for s in POLICY.read_text(encoding="utf-8").splitlines()
             if s.strip() and not s.lstrip().startswith("#")]
    if lines != [
        "/root/kunyu-app/logs/app.log {", "daily", "maxsize 40M", "rotate 14",
        "maxage 14", "compress", "nodelaycompress", "nodateext", "notifempty",
        "nomissingok", "copytruncate", "}",
    ]:
        raise ValueError("Review the single-file app.log policy before running logrotate")
    return "\n".join(['"app.log" {', *lines[1:], ""])


class RotationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.log = self.dir / "app.log"
        (self.dir / "policy").write_text(isolated_config(), encoding="utf-8")

    def rotate(self, *flags, expect_error=False):
        result = subprocess.run(["logrotate", "--state", "status", *flags, "policy"],
                                cwd=self.dir, timeout=30, text=True, capture_output=True)
        self.assertEqual(result.returncode != 0, expect_error, result.stderr)

    def test_append_fds_and_retention(self):
        other = self.dir / "monitor.log"
        other.write_bytes(b"unrelated")
        with self.log.open("ab", buffering=0) as out, self.log.open("ab", buffering=0) as err:
            inode = self.log.stat().st_ino
            for n in range(1, 17):
                out.write(f"out {n}\n".encode())
                err.write(f"err {n}\n".encode())
                if n == 1:
                    self.rotate()
                    self.assertFalse((self.dir / "app.log.1.gz").exists())
                self.rotate("--force")
                self.assertEqual(self.log.stat().st_ino, inode)
                self.assertEqual(self.log.stat().st_size, 0)
            self.rotate("--force")  # empty: leave history alone
            out.write(b"after\n")
            err.write(b"resume\n")
        self.assertEqual(self.log.read_bytes(), b"after\nresume\n")
        self.assertEqual(len(list(self.dir.glob("app.log.*"))), 14)
        for i in range(1, 15):
            n = 17 - i
            with gzip.open(self.dir / f"app.log.{i}.gz", "rb") as f:
                self.assertEqual(f.read(), f"out {n}\nerr {n}\n".encode())
        self.assertEqual(other.read_bytes(), b"unrelated")

    def test_missing_file_must_fail_and_debug_is_read_only(self):
        self.rotate(expect_error=True)
        self.log.write_bytes(b"unchanged")
        self.rotate("--debug", "--force")
        self.assertEqual(self.log.read_bytes(), b"unchanged")
        self.assertFalse(list(self.dir.glob("app.log.*")))

    def test_size_before_next_day(self):
        with self.log.open("wb") as f:
            f.write(b"early")
        self.rotate()
        with self.log.open("ab") as f:
            f.truncate(40 * 1024**2 + 1)
        self.rotate()
        self.assertEqual(self.log.stat().st_size, 0)
        with gzip.open(self.dir / "app.log.1.gz", "rb") as f:
            self.assertEqual(f.read(5), b"early")


if __name__ == "__main__":
    unittest.main()
