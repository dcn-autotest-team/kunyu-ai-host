"""Minutes timestamps stay ISO so the newest meeting sorts first."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from host.minutes.store import (
    close_meeting, connect, init_db, iso_time, list_meetings, now_iso,
)


class StoreTimeTest(unittest.TestCase):
    def test_legacy_epoch_ended_at_is_normalized_and_sorted(self):
        with tempfile.TemporaryDirectory(prefix="minutes-time-") as tmp:
            db = Path(tmp) / "meetings.db"
            init_db(db)
            conn = connect(db)
            conn.execute(
                "INSERT INTO meetings (meeting_key, status, started_at, ended_at, updated_at) "
                "VALUES ('old', 'closed', '2026-12-04T11:57:00', '2026-12-04T11:57:20', ?)",
                (now_iso(),),
            )
            epoch = datetime(2026, 12, 4, 17, 1, 28).timestamp()
            conn.execute(
                "INSERT INTO meetings (meeting_key, status, started_at, ended_at, updated_at) "
                "VALUES ('new', 'closed', '2026-12-04T16:51:45', ?, ?)",
                (str(epoch), now_iso()),
            )
            conn.execute(
                "INSERT INTO minutes_docs (meeting_key, generated_at) VALUES ('old', '2026-12-04T11:57:20')"
            )
            conn.execute(
                "INSERT INTO minutes_docs (meeting_key, generated_at) VALUES ('new', '2026-12-04T17:01:28')"
            )
            conn.close()
            init_db(db)
            rows = list_meetings(5, db_path=db)
            self.assertEqual(rows[0]["meeting_key"], "new")
            self.assertTrue(rows[0]["ended_at"].startswith("2026-12-04T17:01"))

            close_meeting("old", ended_at=epoch, db_path=db)
            conn = connect(db)
            ended = conn.execute(
                "SELECT ended_at FROM meetings WHERE meeting_key='old'"
            ).fetchone()["ended_at"]
            conn.close()
            self.assertTrue(ended.startswith("2026-12-04T17:01"))

            conn = connect(db)
            conn.execute("UPDATE meetings SET ended_at=? WHERE meeting_key='old'", (str(epoch),))
            triggered = conn.execute(
                "SELECT ended_at FROM meetings WHERE meeting_key='old'"
            ).fetchone()["ended_at"]
            conn.close()
            self.assertTrue(triggered.startswith("2026-12-04T17:01"))
            self.assertEqual(iso_time("2026-12-04T11:57:20"), "2026-12-04T11:57:20")


if __name__ == "__main__":
    unittest.main()
