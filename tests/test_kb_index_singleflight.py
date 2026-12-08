"""Regression coverage for overlapping local warm and first-question corpus reads."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
from unittest.mock import patch

import tempfile
import unittest

from host.kb import local_pack as lp
from host.kb.pack_db import save_chunks, upsert_pack


def provider(root, db=None):
    return lp.LocalPackProvider(root=root, db_path=db or root / "meetings.db",
                                enable_brief=False)


def seed(p, meeting="demo", text="original alpha meeting", stamp=1):
    save_chunks(meeting, [{"chunk_id": "1", "doc_id": "document", "text": text,
                           "title": "test", "section": ""}], p.db_path)
    upsert_pack(meeting, p.db_path, status="ready", chunk_count=1, updated_at=stamp)


def check_overlapping(self, tmp_path):
    # Suspend each scan until every caller has passed its initial index cache
    # lookup. No sleep or thread scheduling assumption can hide a second scan.
    n = 12
    readers = [provider(tmp_path) for _ in range(n)]
    seed(readers[0])
    raw_lock = lp._CACHE_LOCK
    local = threading.local()
    all_checked = threading.Event()
    raw_load, lookup = lp.load_chunks, lp.LocalPackProvider._pack

    class ObservedLock:
        def __enter__(self):
            raw_lock.acquire()
            return self

        def __exit__(self, *_):
            try:
                if getattr(local, "marked", False):
                    local.marked = False
                    checked.add(threading.get_ident())
                    if len(checked) == n:
                        all_checked.set()
            finally:
                raw_lock.release()

    def mark(p, mid):
        result = lookup(p, mid)
        local.marked = True
        return result

    def load(*args):
        assert all_checked.wait(10), "a caller held the cache lock while reading SQLite"
        if fail:
            raise ValueError("corpus read failed")
        return raw_load(*args)

    def run(i):
        start.wait(10)
        if i % 2:
            return readers[i].warm("demo")["ready"]
        return [e.text for e in readers[i].retrieve("demo", "alpha")]

    for fail in (True, False):
        checked = set()
        all_checked.clear()
        start = threading.Barrier(n)
        with patch.object(lp, "_CACHE_LOCK", ObservedLock()), \
             patch.object(lp.LocalPackProvider, "_pack", mark), \
             patch.object(lp, "load_chunks", side_effect=load) as scan, \
             ThreadPoolExecutor(n) as pool:
            tasks = [pool.submit(run, i) for i in range(n)]
            for i, task in enumerate(tasks):
                if fail:
                    with self.assertRaisesRegex(ValueError, "^corpus read failed$"):
                        task.result(15)
                else:
                    assert task.result(15) == (True if i % 2 else ["original alpha meeting"])
            self.assertEqual(scan.call_count, 1)
    with patch.object(lp, "load_chunks", side_effect=AssertionError("hot scan")):
        assert readers[0].warm("demo")["index_cached"]


def check_replacement(tmp_path, change):
    read, write = provider(tmp_path), provider(tmp_path)
    seed(read)
    entered, release = threading.Event(), threading.Event()
    raw_load = lp.load_chunks

    def delayed(*args):
        rows = raw_load(*args)
        if not entered.is_set():
            entered.set()
            assert release.wait(10)
        return rows

    with patch.object(lp, "load_chunks", side_effect=delayed), ThreadPoolExecutor(2) as pool:
        old = pool.submit(read.retrieve, "demo", "alpha")
        try:
            assert entered.wait(10)
            if change == "delete":
                write.delete("demo")
            else:
                seed(write, text="second alpha meeting", stamp=2 if change == "updated_stamp" else 1)
                if change == "invalidate_same_stamp":
                    lp._invalidate(write._cache_root, "demo")
                assert pool.submit(write.warm, "demo").result(5)["ready"]
        finally:
            release.set()
        expected = [] if change == "delete" else ["second alpha meeting"]
        assert [e.text for e in old.result(5)] == expected
        assert [e.text for e in write.retrieve("demo", "alpha")] == expected


def check_unrelated(tmp_path, other):
    a = provider(tmp_path / "a")
    b = provider(tmp_path / ("b" if other == "root" else "a"),
                 tmp_path / "b.db" if other == "database" else a.db_path)
    mid = "other" if other == "meeting" else "demo"
    seed(a)
    if other != "root":
        seed(b, mid, "second alpha meeting")
    entered, release = threading.Event(), threading.Event()
    raw_load = lp.load_chunks

    def delayed(*args):
        rows = raw_load(*args)
        if not entered.is_set():
            entered.set()
            assert release.wait(10)
        return rows

    with patch.object(lp, "load_chunks", side_effect=delayed), ThreadPoolExecutor(2) as pool:
        first = pool.submit(a.retrieve, "demo", "alpha")
        try:
            assert entered.wait(10)
            second = pool.submit(b.retrieve, mid, "alpha").result(5)
            assert [e.text for e in second] == [
                "original alpha meeting" if other == "root" else "second alpha meeting"]
        finally:
            release.set()
        assert [e.text for e in first.result(5)] == ["original alpha meeting"]
    assert [e.text for e in b.retrieve(mid, "alpha")] == [e.text for e in second]

class ColdIndexConcurrencyTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_twelve_readers_share_scan_and_recover_after_failure(self):
        check_overlapping(self, self.root)

    def test_new_stamp_does_not_reuse_old_work(self):
        check_replacement(self.root, "updated_stamp")

    def test_replacement_at_same_stamp_does_not_reuse_old_work(self):
        check_replacement(self.root, "invalidate_same_stamp")

    def test_delete_during_load(self):
        check_replacement(self.root, "delete")

    def test_another_meeting_builds_independently(self):
        check_unrelated(self.root, "meeting")

    def test_another_database_builds_independently(self):
        check_unrelated(self.root, "database")

    def test_another_root_builds_independently(self):
        check_unrelated(self.root, "root")

    def check_old_score(self, *, prefetch, delete):
        reader, writer = provider(self.root), provider(self.root)
        seed(reader)
        entered, release = threading.Event(), threading.Event()
        put = reader._cache_put

        def hold_before_publish(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise AssertionError("new writer blocked on query scoring")
            return put(*args, **kwargs)

        with patch.object(reader, "_cache_put", side_effect=hold_before_publish), ThreadPoolExecutor(1) as pool:
            if prefetch:
                old = pool.submit(reader.prefetch, "demo", ["alpha"])
            else:
                old = pool.submit(reader.retrieve, "demo", "alpha")
            try:
                self.assertTrue(entered.wait(10))
                if delete:
                    writer.delete("demo")
                else:
                    file = self.root / "new.txt"
                    file.write_text("second alpha meeting", encoding="utf-8")
                    writer.build("demo", [str(file)])
            finally:
                release.set()
            old.result(10)
        fresh = writer.retrieve("demo", "alpha")
        if delete:
            self.assertEqual(fresh, [])
        else:
            self.assertTrue(fresh)
            self.assertIn("second alpha meeting", fresh[0].text)
        self.assertFalse(writer.last_cache_hit, "retired score repopulated the query cache")

    def test_completed_rebuild_drops_query_still_scoring_old_index(self):
        self.check_old_score(prefetch=False, delete=False)

    def test_delete_drops_prefetch_still_scoring_old_index(self):
        self.check_old_score(prefetch=True, delete=True)
