"""#511: one meeting_id + one start second registers exactly one meetings row.

No schema change: the writer checks under BEGIN IMMEDIATE and reuses the row
that already exists, so retries and concurrent brain rebuilds cannot add a
second meeting_key. Existing duplicate rows are #408 phase-2 data work.
"""
import tempfile
import threading
import unittest
from pathlib import Path

from host.minutes.store import (
    MinutesStore,
    close_meeting,
    connect,
    init_db,
    touch_meeting,
)

MID = "client-511"
START = "2026-12-16T09:00:00"
START_ISO = "2026-12-16T01:00:00+00:00"


class MeetingIdempotencyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "meetings.db"
        init_db(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def _rows(self, where="1=1", args=()):
        conn = connect(self.db)
        try:
            return conn.execute(
                f"SELECT * FROM meetings WHERE {where} ORDER BY meeting_key", args
            ).fetchall()
        finally:
            conn.close()

    # ── single-thread retries ────────────────────────────────
    def test_second_registration_reuses_the_first_row(self):
        touch_meeting("run-A", MID, started_at=START, db_path=self.db)
        key = touch_meeting(
            "run-B", MID, started_at=START, db_path=self.db,
            session_dir=str(self.root / "run-B"),
        )
        self.assertEqual(key, "run-A")
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["meeting_key"], "run-A")
        self.assertEqual(rows[0]["meeting_id"], MID)
        self.assertEqual(rows[0]["started_at"], START_ISO)

    def test_microsecond_difference_normalizes_to_the_same_second(self):
        touch_meeting("run-A", MID, started_at="2026-12-16T09:00:00.061000",
                      db_path=self.db)
        key = touch_meeting("run-B", MID,
                            started_at="2026-12-16T09:00:00.196000",
                            db_path=self.db)
        self.assertEqual(key, "run-A")
        self.assertEqual(len(self._rows()), 1)

    def test_legacy_cst_naive_start_matches_the_new_utc_row(self):
        conn = connect(self.db)
        try:
            conn.execute(
                "INSERT INTO meetings (meeting_key, meeting_id, status, started_at) "
                "VALUES (?,?,?,?)",
                ("legacy-run", MID, "live", "2026-12-16T17:00:00"),
            )
        finally:
            conn.close()
        key = touch_meeting("run-new", MID,
                            started_at="2026-12-16T09:00:00+00:00",
                            db_path=self.db)
        self.assertEqual(key, "legacy-run")
        self.assertEqual(len(self._rows()), 1)

    def test_close_then_reregister_keeps_one_row_and_ended_at(self):
        touch_meeting("run-A", MID, started_at=START, db_path=self.db)
        close_meeting("run-A", ended_at="2026-12-16T10:00:00", db_path=self.db)
        key = touch_meeting("run-B", MID, started_at=START, db_path=self.db)
        self.assertEqual(key, "run-A")
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "closed")
        self.assertIsNotNone(rows[0]["ended_at"])

    # ── boundaries stay separate runs ────────────────────────
    def test_different_meeting_id_registers_its_own_row(self):
        touch_meeting("run-A", MID, started_at=START, db_path=self.db)
        key = touch_meeting("run-B", "client-other", started_at=START,
                            db_path=self.db)
        self.assertEqual(key, "run-B")
        self.assertEqual(len(self._rows()), 2)

    def test_start_more_than_a_second_apart_registers_its_own_row(self):
        touch_meeting("run-A", MID, started_at=START, db_path=self.db)
        key = touch_meeting("run-B", MID,
                            started_at="2026-12-16T09:00:02",
                            db_path=self.db)
        self.assertEqual(key, "run-B")
        self.assertEqual(len(self._rows()), 2)

    def test_empty_meeting_id_is_not_deduplicated(self):
        touch_meeting("run-A", "", started_at=START, db_path=self.db)
        touch_meeting("run-B", "", started_at=START, db_path=self.db)
        self.assertEqual(len(self._rows()), 2)

    # ── MinutesStore follows the reused key ──────────────────
    def test_store_repeat_registration_keeps_one_row(self):
        store = MinutesStore(self.root, self.root / "20261216-090000-000001-structured",
                             MID, db_path=self.db)
        store.ensure()
        store.touch_meeting(started_at=START, agenda=[{"title": "议程"}])
        before = store.meeting_key
        store.touch_meeting(started_at=START, agenda=[{"title": "议程"}])
        self.assertEqual(store.meeting_key, before)
        self.assertEqual(len(self._rows()), 1)

    def test_store_with_a_fresh_dir_adopts_the_existing_key(self):
        first = MinutesStore(self.root, self.root / "20261216-090000-000061-structured",
                             MID, db_path=self.db)
        first.ensure()
        first.touch_meeting(started_at=START, agenda=[{"title": "议程"}])
        second = MinutesStore(self.root, self.root / "20261216-090000-000196-structured",
                              MID, db_path=self.db)
        second.ensure()
        second.touch_meeting(started_at=START, agenda=[{"title": "议程"}])
        self.assertEqual(second.meeting_key, first.meeting_key)
        second.append_turn({"turn_id": "t1", "text": "复用同一行"})
        self.assertEqual(len(first.load_turns()), 1)
        self.assertEqual(len(self._rows()), 1)

    def test_concurrent_registration_writes_one_row(self):
        threads, results, errors = [], {}, []
        barrier = threading.Barrier(4)

        def register(index):
            store = MinutesStore(
                self.root,
                self.root / f"20261216-090000-0000{index:02d}-structured",
                MID, db_path=self.db,
            )
            try:
                store.ensure()
                barrier.wait(timeout=10)
                store.touch_meeting(started_at=START,
                                    agenda=[{"title": "并发登记"}])
                results[index] = store.meeting_key
            except Exception as exc:  # noqa: BLE001 - reported in the assertion
                errors.append(exc)

        for index in range(4):
            thread = threading.Thread(target=register, args=(index,), daemon=True)
            threads.append(thread)
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 4, results)
        self.assertEqual(len(set(results.values())), 1, results)
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["meeting_key"], results[0])


if __name__ == "__main__":
    unittest.main()
