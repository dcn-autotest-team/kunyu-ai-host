"""Regression tests for the per-meeting KB build lock (P0 hotfix).

The lock registry used to be a WeakValueDictionary: an in-flight lock with no
strong reference could be GC'd, so a second concurrent build got a *different*
lock and mutual exclusion silently failed. A first fix popped the entry on
release, which raced a thread parked in acquire() (it kept the popped object
while a later _lock_for() minted a fresh one). These tests pin the final fix:
strong refs, one lock per meeting kept for the process life, release without
pop.

* the same (root, meeting_id) returns the same lock while held, and a second
  acquire fails (the repro in repro_lock_race2.py);
* three contenders on one meeting stay mutually exclusive: one holder, a
  waiter blocked on acquire(), and a new caller that gets the same lock;
* a queued build's second submit raises BuildInProgress;
* the lock survives build completion (reusable, still the same object).
"""
import gc
import tempfile
import threading
import unittest
from pathlib import Path

import host.kb.local_pack as LP
from host.kb.local_pack import BuildInProgress, LocalPackProvider


class BuildLockRegistryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="fixD-lock-"))
        self.p = LocalPackProvider(root=self.root, enable_brief=False,
                                   db_path=self.root / "meetings.db")
        self.key = (self.p._cache_root, "m1")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)

    def test_same_lock_while_held_even_after_gc(self):
        """Repro of repro_lock_race2.py: dropping the strong ref must NOT let a
        second _lock_for mint a fresh lock while the first is held."""
        l1 = LP._lock_for(*self.key)
        id1 = id(l1)
        l1.acquire()
        try:
            del l1
            gc.collect()
            l2 = LP._lock_for(*self.key)
            self.assertEqual(id(l2), id1, "second _lock_for returned a different lock")
            self.assertFalse(l2.acquire(blocking=False),
                             "a concurrent build grabbed a lock the first build holds")
        finally:
            LP._release_build_lock(*self.key)

    def test_three_contenders_stay_exclusive(self):
        """Holder + waiter blocked in acquire() + a new caller must all share
        one lock: the new caller's non-blocking acquire fails, and only after
        the holder releases does the waiter get in. Nobody runs concurrently."""
        holder = LP._lock_for(*self.key)
        holder.acquire()
        waiter = LP._lock_for(*self.key)
        self.assertIs(waiter, holder)

        waiter_entered = threading.Event()

        def blocking_acquire():
            with waiter:
                waiter_entered.set()

        t = threading.Thread(target=blocking_acquire, daemon=True)
        t.start()
        # A third caller arriving after the pop-window would (under the old
        # fix) get a fresh free lock; now it gets the same held lock.
        third = LP._lock_for(*self.key)
        self.assertIs(third, holder)
        self.assertFalse(third.acquire(blocking=False),
                         "third caller ran while holder held the lock")
        self.assertFalse(waiter_entered.is_set(), "waiter ran while holder held the lock")

        holder.release()
        t.join(2)
        self.assertTrue(waiter_entered.is_set(), "waiter never acquired after release")

    def test_queued_build_conflict(self):
        entered = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        real_build = self.p._build_job

        def blocked_build(*args, **kwargs):
            entered.set()
            try:
                release.wait(3)
                return real_build(*args, **kwargs)
            finally:
                finished.set()

        self.p._build_job = blocked_build
        staging = self.p.staging_dir("m1")
        upload = staging / "材料.md"
        upload.write_text("验收时间安排在周三。", encoding="utf-8")
        self.p.queue_build("m1", [str(upload)])
        try:
            self.assertTrue(entered.wait(2))
            with self.assertRaises(BuildInProgress):
                self.p.queue_build("m1", [], "冲突提交")
        finally:
            release.set()
            self.assertTrue(finished.wait(3))
        self.assertTrue(self.p.status("m1")["ready"])

    def test_lock_reusable_after_sync_build(self):
        a = self.root / "a.md"
        a.write_text("# 排期\n\n评审时间定在下周三上午。\n", encoding="utf-8")
        lock_before = LP._lock_for(*self.key)
        status = self.p.build("m1", [str(a)])
        self.assertTrue(status["ready"], status)
        # Registry keeps the same object; it is released and reusable.
        lock_after = LP._lock_for(*self.key)
        self.assertIs(lock_after, lock_before)
        self.assertTrue(lock_after.acquire(blocking=False))
        LP._release_build_lock(*self.key)

    def test_lock_reusable_after_build_failure(self):
        # No files and no manual -> _build_job returns a failed status; the
        # lock must be released so a retry can proceed.
        status = self.p.build("m1", [])
        self.assertFalse(status["ready"])
        lock = LP._lock_for(*self.key)
        self.assertTrue(lock.acquire(blocking=False))
        LP._release_build_lock(*self.key)


if __name__ == "__main__":
    unittest.main()
