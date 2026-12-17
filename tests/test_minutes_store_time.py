"""Minutes timestamps stay ISO so the newest meeting sorts first."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from host.minutes.store import (
    close_meeting, connect, init_db, iso_time, list_meetings, list_minutes_docs,
    now_iso,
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
            local_end = datetime.fromtimestamp(epoch).isoformat(timespec="seconds")
            rows = list_meetings(5, db_path=db)
            self.assertEqual(rows[0]["meeting_key"], "new")
            self.assertEqual(rows[0]["ended_at"], local_end)

            close_meeting("old", ended_at=epoch, db_path=db)
            conn = connect(db)
            ended = conn.execute(
                "SELECT ended_at FROM meetings WHERE meeting_key='old'"
            ).fetchone()["ended_at"]
            conn.close()
            # 写入口径（#435）：close_meeting 统一写 UTC + 显式偏移。
            self.assertEqual(
                ended,
                datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds"),
            )

            conn = connect(db)
            conn.execute("UPDATE meetings SET ended_at=? WHERE meeting_key='old'", (str(epoch),))
            triggered = conn.execute(
                "SELECT ended_at FROM meetings WHERE meeting_key='old'"
            ).fetchone()["ended_at"]
            conn.close()
            # 旧 schema 触发器仍把裸 epoch 归一成服务本地墙钟（历史行口径）。
            self.assertEqual(triggered, local_end)
            # naive 的旧服务 CST 串按 CST 解释后才转 UTC（写入只有一种基准）。
            self.assertEqual(iso_time("2026-12-04T11:57:20"), "2026-12-04T03:57:20+00:00")

    def test_list_meetings_exposes_agenda_for_the_directory(self):
        with tempfile.TemporaryDirectory(prefix="minutes-agenda-") as tmp:
            db = Path(tmp) / "meetings.db"
            init_db(db)
            agenda = '[{"title": "项目进展", "minutes": 1, "status": "done"}]'
            conn = connect(db)
            conn.execute(
                "INSERT INTO meetings (meeting_key, meeting_id, status, started_at, ended_at, "
                "agenda_json, updated_at) VALUES ('k1', 'm1', 'closed', "
                "'2026-12-10T19:20:37', '2026-12-10T19:23:27', ?, ?)",
                (agenda, now_iso()),
            )
            conn.execute(
                "INSERT INTO minutes_docs (meeting_key, md_name, generated_at) "
                "VALUES ('k1', 'a.md', '2026-12-10T19:23:27')"
            )
            conn.close()
            row = list_meetings(5, db_path=db)[0]
            self.assertEqual(row["agenda_json"], agenda)

    def test_list_minutes_docs_ignores_newer_meetings_without_minutes(self):
        with tempfile.TemporaryDirectory(prefix="minutes-docs-") as tmp:
            db = Path(tmp) / "meetings.db"
            init_db(db)
            conn = connect(db)
            conn.execute(
                "INSERT INTO meetings (meeting_key, meeting_id, status, started_at, ended_at, "
                "updated_at) VALUES ('old-doc', 'm1', 'closed', '2026-12-09T10:00:00', "
                "'2026-12-09T10:02:00', '2026-12-09T10:02:00')"
            )
            conn.execute(
                "INSERT INTO minutes_docs (meeting_key, md_name, markdown, generated_at) "
                "VALUES ('old-doc', 'old.md', '# old minutes', '2026-12-09T10:02:00')"
            )
            # 新得多、但没有纪要的空场次（测试/空会议）不能把旧纪要挤出窗口
            for i in range(3):
                conn.execute(
                    "INSERT INTO meetings (meeting_key, meeting_id, status, started_at, "
                    "updated_at) VALUES (?, 'default', 'closed', '2026-12-10T09:00:00', "
                    "'2026-12-10T11:00:00')",
                    (f"empty-{i}",),
                )
            conn.close()
            self.assertEqual([r["md_name"] for r in list_minutes_docs(30, db_path=db)], ["old.md"])
            self.assertEqual(len(list_meetings(30, db_path=db)), 4)


if __name__ == "__main__":
    unittest.main()
