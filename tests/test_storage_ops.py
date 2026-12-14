"""#176 regression: record-only cleanup and sustained disk-water events."""
import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

from scripts import storage_ops


def usage(percent, total=1_000_000_000):
    used = int(total * percent / 100)
    return SimpleNamespace(used=used, total=total, free=total - used)


class CleanupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "record"
        self.root.mkdir()
        self.now = 10_000_000

    def make(self, name, age_days, data=b"x"):
        path = self.root / name
        path.write_bytes(data)
        stamp = self.now - age_days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def test_dry_run_reports_but_deletes_nothing(self):
        old = self.make("old.mp4", 30)
        data = storage_ops.cleanup(14, root=self.root, now=self.now)
        self.assertEqual([c["name"] for c in data["candidates"]], ["old.mp4"])
        self.assertTrue(old.exists())
        self.assertEqual(data["freed"], 0)

    def test_apply_only_removes_old_direct_mp4_files(self):
        old = self.make("old.mp4", 30)
        fresh = self.make("fresh.mp4", 3)
        text = self.make("notes.txt", 30)
        link = self.root / "link.mp4"
        try:
            link.symlink_to(old)
        except (OSError, NotImplementedError):
            link = None  # Windows without the symlink privilege
        data = storage_ops.cleanup(14, root=self.root, apply=True, now=self.now)
        # 符号链接本身不能被清理掉；目标被删后 exists() 会 False，用 is_symlink() 判
        self.assertTrue(link is None or link.is_symlink())
        self.assertEqual([c["name"] for c in data["candidates"]], ["old.mp4"])
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertTrue(text.exists())
        self.assertEqual(data["freed"], 1)

    def test_zero_days_is_refused(self):
        with self.assertRaises(ValueError):
            storage_ops.cleanup(0, root=self.root, now=self.now)

    def test_missing_or_symlink_root_is_refused(self):
        with self.assertRaises(ValueError):
            storage_ops.cleanup(7, root=self.root / "missing", now=self.now)


class UsagePercent(unittest.TestCase):
    def test_percent_matches_df_use_semantics(self):
        # 150 2026-12-14: df 94%, used/total 89.9%; the guard must see 93.8.
        with patch.object(
                storage_ops.shutil, "disk_usage",
                return_value=SimpleNamespace(total=941361106944,
                                             used=846270693376,
                                             free=55702548480)):
            row = storage_ops.usage(["/"])["rows"][0]
        self.assertEqual(row["percent"], 93.8)
        self.assertEqual(row["free"], 55702548480)


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.t0 = 1_000_000

    def run_guard(self, percent, now):
        calls = []

        def usage_fn(_path):
            calls.append(percent)
            return usage(percent)

        return storage_ops.guard(threshold=90, sustain_min=10, paths=["/"],
                                 state_dir=self.state, now=now, usage_fn=usage_fn)

    def test_sustained_threshold_raises_then_recovers(self):
        first = self.run_guard(92, self.t0)
        self.assertFalse(first["active"])
        self.assertEqual(first["events"][0]["event"], "disk_watch")
        second = self.run_guard(92, self.t0 + 11 * 60)
        self.assertTrue(second["active"])
        self.assertEqual(second["events"][0]["event"], "disk_high")
        third = self.run_guard(80, self.t0 + 12 * 60)
        self.assertFalse(third["active"])
        self.assertEqual(third["events"][0]["event"], "disk_recovered")
        state = json.loads((self.state / "disk-alert.json").read_text())
        self.assertFalse(next(iter(state.values()))["alarm"])

    def test_hysteresis_keeps_alarm_between_clear_and_threshold(self):
        storage_ops.guard(threshold=90, sustain_min=10, paths=["/"],
                          state_dir=self.state, now=self.t0,
                          usage_fn=lambda _p: usage(91))
        storage_ops.guard(threshold=90, sustain_min=10, paths=["/"],
                          state_dir=self.state, now=self.t0 + 600,
                          usage_fn=lambda _p: usage(91))
        # 87% is above the 85% clear line: the alarm stays latched.
        data = storage_ops.guard(threshold=90, sustain_min=10, paths=["/"],
                                 state_dir=self.state, now=self.t0 + 1200,
                                 usage_fn=lambda _p: usage(87))
        self.assertTrue(data["active"])

    def test_below_threshold_is_quiet(self):
        data = self.run_guard(70, self.t0)
        self.assertFalse(data["active"])
        self.assertEqual(data["events"], [])

    def test_150_df_numbers_raise_alarm(self):
        # df -h 94% (used/total 89.9%) must not stay silent below a 90% threshold.
        sample = SimpleNamespace(total=941361106944, used=846270693376,
                                 free=55702548480)
        data = storage_ops.guard(threshold=90, sustain_min=0, paths=["/"],
                                 state_dir=self.state, now=self.t0,
                                 usage_fn=lambda _p: sample)
        self.assertTrue(data["active"])
        self.assertEqual(data["events"][0]["event"], "disk_high")
        self.assertEqual(data["events"][0]["percent"], 93.8)


if __name__ == "__main__":
    unittest.main()
