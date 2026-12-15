"""Gate log-line parser: both layouts, one clock, no exceptions on noise."""
from datetime import datetime, timedelta, timezone
import unittest

from scripts.gate_log_parse import parse_log_line

CST = timezone(timedelta(hours=8))

# Real line from the E2E-A artifact quoted in issue #350, server_log.txt:858.
FEEDER_LINE = (
    "2026-12-14T17:33:03.261+00:00 INFO utils.logger: WAV feeder completed: "
    "/tmp/kunyu-avsync-sysbd9gp/meeting_host/tmp/upload_840c98d671194567b12cb8db464e4fa2.wav "
    "(1665 frames)")


class LegacyLayoutTests(unittest.TestCase):
    def test_comma_milliseconds_use_default_zone(self):
        got = parse_log_line(
            "2026-12-14 17:27:01,123 - utils.logger - INFO - [HOST] runner stopped",
            default_tz=CST)
        self.assertIsNotNone(got)
        self.assertEqual(got.level, "INFO")
        self.assertEqual(got.msg, "[HOST] runner stopped")
        expected = datetime(2026, 12, 14, 17, 27, 1, 123000, tzinfo=CST)
        self.assertEqual(got.dt, expected)
        self.assertEqual(got.t, round(expected.timestamp(), 6))
        self.assertIsNone(got.logger)


class IsoLayoutTests(unittest.TestCase):
    def test_offset_and_milliseconds(self):
        got = parse_log_line(
            "2026-12-15T07:43:32.762+08:00 WARNING utils.logger: [AUTH] token expired",
            default_tz=timezone.utc)
        self.assertIsNotNone(got)
        self.assertEqual(got.level, "WARNING")
        self.assertEqual(got.logger, "utils.logger")
        self.assertEqual(got.msg, "[AUTH] token expired")
        expected = datetime(2026, 12, 15, 7, 43, 32, 762000, tzinfo=CST)
        self.assertEqual(got.dt, expected)
        self.assertEqual(got.t, round(expected.timestamp(), 6))

    def test_missing_milliseconds(self):
        got = parse_log_line(
            "2026-12-15T07:43:32+08:00 INFO utils.logger: hello", default_tz=timezone.utc)
        self.assertEqual(got.dt, datetime(2026, 12, 15, 7, 43, 32, tzinfo=CST))

    def test_z_suffix_is_utc_not_default_zone(self):
        got = parse_log_line(
            "2026-12-15T07:43:32.762Z INFO utils.logger: hello", default_tz=CST)
        self.assertEqual(got.dt, datetime(2026, 12, 15, 7, 43, 32, 762000, tzinfo=timezone.utc))

    def test_no_zone_uses_default_zone(self):
        got = parse_log_line(
            "2026-12-15T07:43:32.762 INFO utils.logger: hello", default_tz=CST)
        self.assertEqual(got.dt, datetime(2026, 12, 15, 7, 43, 32, 762000, tzinfo=CST))

    def test_compact_offset(self):
        got = parse_log_line(
            "2026-12-15T07:43:32.762+0800 INFO utils.logger: hello", default_tz=timezone.utc)
        self.assertEqual(got.dt, datetime(2026, 12, 15, 7, 43, 32, 762000, tzinfo=CST))


class SameInstantTests(unittest.TestCase):
    def test_two_layouts_for_one_moment_compare_equal(self):
        legacy = parse_log_line(
            "2026-12-15 15:43:32,762 - utils.logger - INFO - same instant", default_tz=CST)
        iso = parse_log_line(
            "2026-12-15T07:43:32.762Z INFO utils.logger: same instant", default_tz=CST)
        self.assertEqual(legacy.t, iso.t)
        self.assertEqual(legacy.dt, iso.dt)
        self.assertEqual(legacy.msg, iso.msg)

    def test_mixed_layout_stream_sorts_on_one_clock(self):
        lines = [
            "2026-12-15T09:43:35.000 INFO utils.logger: third",
            "2026-12-14 23:43:30,000 - utils.logger - INFO - first",
            "2026-12-15T00:43:33.000Z WARNING utils.logger: second",
        ]
        parsed = [parse_log_line(line, default_tz=CST) for line in lines]
        ordered = sorted(parsed, key=lambda event: event.t)
        self.assertEqual([event.msg for event in ordered], ["first", "second", "third"])


class GateEvidenceTests(unittest.TestCase):
    def test_real_feeder_line_is_parsed_with_frames(self):
        got = parse_log_line(FEEDER_LINE, default_tz=timezone.utc)
        self.assertIsNotNone(got)
        self.assertEqual(got.dt, datetime(2026, 12, 14, 17, 33, 3, 261000, tzinfo=timezone.utc))
        self.assertIn("WAV feeder completed", got.msg)
        self.assertIn("(1665 frames)", got.msg)

    def test_legacy_line_still_matched_after_iso_support(self):
        got = parse_log_line(
            "2026-12-14 17:33:03,261 - utils.logger - INFO - "
            "WAV feeder completed: /tmp/a.wav (1665 frames)", default_tz=CST)
        self.assertIsNotNone(got)
        self.assertIn("WAV feeder completed", got.msg)


class NoiseToleranceTests(unittest.TestCase):
    def test_unmatched_lines_return_none(self):
        for line in (
            "",
            "no timestamp here",
            "2026-12-15 07:43:32 - utils.logger - INFO - no milliseconds",
            "2026-12-14T17:27:01.123+00:00 INFO utils.logger",
            "2026-12-15T07:43:32.762+08:00 INFO logger-without-separator",
            "    [HOST] continuation of a traceback",
        ):
            with self.subTest(line=line):
                self.assertIsNone(parse_log_line(line, default_tz=CST))

    def test_mixed_stream_does_not_abort(self):
        lines = [
            "", "garbage",
            "2026-12-15 07:43:30,000 - utils.logger - INFO - legacy one",
            FEEDER_LINE,
            "    traceback continuation",
            "2026-12-15T07:43:36.000+08:00 ERROR utils.logger: iso two",
        ]
        events = [event for event in (parse_log_line(line, default_tz=CST) for line in lines)
                  if event is not None]
        self.assertEqual(len(events), 3)
        self.assertEqual([event.msg for event in events],
                         ["legacy one", FEEDER_LINE.split(": ", 1)[1], "iso two"])


if __name__ == "__main__":
    unittest.main()
