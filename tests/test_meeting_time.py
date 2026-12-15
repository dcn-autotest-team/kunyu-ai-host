"""#435 会议时间口径：库内 UTC 写入、历史 CST/UTC 混排一次性推断（不写回）。

纯逻辑 + 临时库；不需要服务、浏览器、模型或外部端口，已登记进
``scripts/ci_static_modules.txt`` 作为 GitHub 静态门与 150 快测用例。
"""
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from host.minutes.store import close_meeting, connect, init_db, touch_meeting
from host.minutes.timebase import (
    display_cst,
    duration_seconds,
    normalize_window,
    parse_stamp,
    sql_cst_date,
    sql_start_epoch,
    sql_stamp_epoch,
)

FMT = "%Y-%m-%dT%H:%M:%S"


def mixed_row(start, real_seconds):
    """旧混排行：started_at/created_at 是测试进程的 UTC 墙钟，ended_at 是服务收口的 CST 墙钟。"""
    end = start + timedelta(hours=8, seconds=real_seconds)
    return start.strftime(FMT), end.strftime(FMT), start.strftime(FMT), real_seconds


# #408 生产快照的两组真实样例 + 8 组合成样例，共 10 行。
MIXED_ROWS = [
    ("20261214-172702-1296", *mixed_row(datetime(2026, 12, 14, 17, 27, 2), 2586)),
    ("20261215-051151-0000", *mixed_row(datetime(2026, 12, 15, 5, 11, 51), 270)),
] + [
    (f"20261213-0900{i:02d}", *mixed_row(datetime(2026, 12, 13, 9, 0, i), real))
    for i, real in enumerate((60, 300, 1200, 1800, 2700, 3600, 5400, 7200))
]

LEGACY_CST = ("2026-12-10T09:00:00", "2026-12-10T09:30:00", "2026-12-10T09:00:00", 1800)
LEGACY_UTC = ("2026-12-10T05:00:00", "2026-12-10T05:20:00", "2026-12-10T05:00:00", 1200)
AWARE_UTC = ("2026-12-15T08:00:00+00:00", "2026-12-15T08:20:00+00:00",
             "2026-12-15T08:00:00+00:00", 1200)


class MeetingTimeTest(unittest.TestCase):
    # ── 1. 10 行前后对照：混排行去掉多算的 8 小时 ──
    def test_legacy_mixed_rows_lose_the_extra_eight_hours(self):
        for key, started, ended, created, real in MIXED_ROWS:
            raw = int((parse_stamp(ended) - parse_stamp(started)).total_seconds())
            fixed = duration_seconds(started, ended, created)
            self.assertEqual(raw, real + 8 * 3600, key)
            self.assertEqual(fixed, real, key)

    # ── 2. 反例：同一时区写下的旧行时长不变 ──
    def test_legacy_same_zone_and_utc_rows_keep_their_duration(self):
        for row in (LEGACY_CST, LEGACY_UTC):
            started, ended, created, real = row
            raw = int((parse_stamp(ended) - parse_stamp(started)).total_seconds())
            self.assertEqual(duration_seconds(started, ended, created), real)
            self.assertEqual(duration_seconds(started, ended, created), raw)

    # ── 3. 反例：带偏移的新行权威，绝不再减 8 小时 ──
    def test_aware_utc_row_is_never_shifted(self):
        started, ended, created, real = AWARE_UTC
        start_utc, end_utc = normalize_window(started, ended, created)
        self.assertEqual(start_utc, datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc))
        self.assertEqual(end_utc, datetime(2026, 12, 15, 8, 20, tzinfo=timezone.utc))
        self.assertEqual(duration_seconds(started, ended, created), real)
        # 展示层转 CST（+08:00），但存储值不变。
        self.assertEqual(display_cst(start_utc), "2026-12-15T16:00:00")

    # ── 4. 推断必须有 created_at 证据，不能只凭“差 8 小时” ──
    def test_inference_requires_insert_clock_evidence(self):
        # 8.5 小时的真实旧会：created_at 与 started_at 差 10 分钟 → 不判混排。
        started, ended = "2026-12-10T09:00:00", "2026-12-10T17:30:00"
        created = "2026-12-10T09:10:00"
        self.assertEqual(duration_seconds(started, ended, created), 8 * 3600 + 1800)

    # ── 5. 幂等：同一行连续读 3 次恒定，且读侧从不写回 ──
    def test_repeated_reads_are_stable_and_do_not_write_back(self):
        started, ended, created, real = MIXED_ROWS[0][1:]
        with tempfile.TemporaryDirectory(prefix="meeting-time-") as tmp:
            db = Path(tmp) / "meetings.db"
            init_db(db)
            conn = connect(db)
            conn.execute(
                "INSERT INTO meetings (meeting_key, status, started_at, ended_at, created_at, "
                "updated_at) VALUES ('legacy', 'closed', ?, ?, ?, ?)",
                (started, ended, created, created),
            )
            conn.close()
            reads = []
            for _ in range(3):
                reads_conn = connect(db)
                try:
                    row = reads_conn.execute(
                        "SELECT started_at, ended_at, created_at FROM meetings "
                        "WHERE meeting_key='legacy'"
                    ).fetchone()
                finally:
                    reads_conn.close()
                reads.append(duration_seconds(row["started_at"], row["ended_at"],
                                              row["created_at"]))
            self.assertEqual(reads, [real, real, real])
            conn = connect(db)
            stored = conn.execute(
                "SELECT started_at, ended_at, created_at FROM meetings WHERE meeting_key='legacy'"
            ).fetchone()
            conn.close()
            self.assertEqual(tuple(stored), (started, ended, created))

    # ── 6. 新写入：UTC + 显式偏移，落库 duration 与真实起止差一致 ──
    def test_new_write_path_is_utc_and_duration_matches(self):
        with tempfile.TemporaryDirectory(prefix="meeting-time-") as tmp:
            db = Path(tmp) / "meetings.db"
            started = datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc)
            ended = started + timedelta(minutes=20, seconds=7)
            touch_meeting("run-new", "mid", status="live", started_at=started, db_path=db)
            close_meeting("run-new", ended_at=ended, db_path=db)
            conn = connect(db)
            row = conn.execute(
                "SELECT started_at, ended_at, created_at, updated_at FROM meetings "
                "WHERE meeting_key='run-new'"
            ).fetchone()
            conn.close()
            self.assertEqual(row["started_at"], "2026-12-15T08:00:00+00:00")
            self.assertEqual(row["ended_at"], "2026-12-15T08:20:07+00:00")
            self.assertEqual(duration_seconds(row["started_at"], row["ended_at"],
                                              row["created_at"]), 1207)
            for key in ("created_at", "updated_at"):
                self.assertTrue(row[key].endswith("+00:00"), row[key])

    # ── 7. SQL 排序/筛选表达式与 Python 推断逐行一致 ──
    def test_sql_expressions_agree_with_python(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE meetings (started_at TEXT, ended_at TEXT, created_at TEXT)")
        rows = [row[1:] for row in MIXED_ROWS[:2]] + [LEGACY_CST[:3], LEGACY_UTC[:3], AWARE_UTC[:3]]
        conn.executemany(
            "INSERT INTO meetings (started_at, ended_at, created_at) VALUES (?,?,?)",
            [r[:3] for r in rows],
        )
        start_expr = sql_start_epoch("started_at", "ended_at", "created_at")
        date_expr = sql_cst_date(start_expr)
        selected = conn.execute(
            f"SELECT started_at, ended_at, created_at, {start_expr} AS epoch, "
            f"{date_expr} AS day FROM meetings"
        ).fetchall()
        conn.close()
        for started, ended, created, epoch, day in selected:
            start_utc, _ = normalize_window(started, ended, created)
            self.assertAlmostEqual(float(epoch), start_utc.timestamp(), places=0)
            self.assertEqual(day, display_cst(start_utc)[:10])

    # ── 8. 单列排序表达式：旧 CST 墙钟减 8h，带偏移按原文 ──
    def test_sql_stamp_epoch_and_local_cst_fixed_offset(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE meetings (updated_at TEXT)")
        conn.executemany(
            "INSERT INTO meetings (updated_at) VALUES (?)",
            [("2026-12-15T16:00:00",), ("2026-12-15T08:00:00+00:00",)],
        )
        epochs = [r[0] for r in conn.execute(
            f"SELECT {sql_stamp_epoch('updated_at')} FROM meetings").fetchall()]
        conn.close()
        self.assertEqual(float(epochs[0]), float(epochs[1]))


if __name__ == "__main__":
    unittest.main()
