"""SQLite 会议行在进程重启后的收口：live -> closed + ended_reason。"""
import json
import tempfile
import unittest
from pathlib import Path

from host.minutes.store import (
    close_meeting,
    connect,
    init_db,
    reconcile_interrupted_meetings,
    touch_meeting,
)


class MeetingReconcileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "meetings.db"
        init_db(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_previous_process_live_row_is_closed(self):
        touch_meeting("old-live", "mid", status="live", db_path=self.db)
        count = reconcile_interrupted_meetings(
            db_path=self.db, cutoff="2999-01-01T00:00:00")
        self.assertEqual(count, 1)
        conn = connect(self.db)
        try:
            row = conn.execute(
                "SELECT status, ended_at, meta_json FROM meetings WHERE meeting_key='old-live'"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["status"], "closed")
        self.assertTrue(row["ended_at"])
        self.assertEqual(json.loads(row["meta_json"]).get("ended_reason"),
                         "process_restart")

    def test_current_process_live_row_is_left_alone(self):
        touch_meeting("current", "mid", status="live", db_path=self.db)
        conn = connect(self.db)
        try:
            conn.execute(
                "UPDATE meetings SET updated_at='2999-01-01T00:00:00' "
                "WHERE meeting_key='current'"
            )
        finally:
            conn.close()
        count = reconcile_interrupted_meetings(
            db_path=self.db, cutoff="2026-01-01T00:00:00")
        self.assertEqual(count, 0)
        conn = connect(self.db)
        try:
            row = conn.execute(
                "SELECT status FROM meetings WHERE meeting_key='current'"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["status"], "live")

    def test_closed_row_is_untouched(self):
        touch_meeting("already-closed", "mid", status="live", db_path=self.db)
        close_meeting("already-closed", db_path=self.db)
        count = reconcile_interrupted_meetings(
            db_path=self.db, cutoff="2999-01-01T00:00:00")
        self.assertEqual(count, 0)
        conn = connect(self.db)
        try:
            row = conn.execute(
                "SELECT status, meta_json FROM meetings WHERE meeting_key='already-closed'"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["status"], "closed")
        self.assertNotIn("process_restart", json.loads(row["meta_json"]))


if __name__ == "__main__":
    unittest.main()
