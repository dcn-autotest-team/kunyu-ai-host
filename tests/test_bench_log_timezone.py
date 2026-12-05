"""Regression: gate log parsing must use the app producer's timezone."""
import unittest
from datetime import datetime, timezone
from unittest import mock
from zoneinfo import ZoneInfo

from scripts import bench_baseline


class ServerLogTimezoneTest(unittest.TestCase):
    LINE = ("2026-12-05 14:52:59,649 - utils.logger - INFO - "
            "[HOST] say(opening): hello")

    def test_shanghai_timestamp_maps_to_utc_epoch(self):
        expected = datetime(2026, 12, 5, 6, 52, 59, 649000,
                            tzinfo=timezone.utc).timestamp()
        with mock.patch.object(bench_baseline, "_LOG_TZ", ZoneInfo("Asia/Shanghai")):
            events = bench_baseline.parse_server_log(self.LINE)
        self.assertEqual(len(events), 1)
        self.assertAlmostEqual(events[0]["t"], expected, places=3)
        self.assertEqual(events[0]["kind"], "say")

    def test_utc_logs_stay_utc_when_configured(self):
        expected = datetime(2026, 12, 5, 14, 52, 59, 649000,
                            tzinfo=timezone.utc).timestamp()
        with mock.patch.object(bench_baseline, "_LOG_TZ", ZoneInfo("UTC")):
            events = bench_baseline.parse_server_log(self.LINE)
        self.assertAlmostEqual(events[0]["t"], expected, places=3)


if __name__ == "__main__":
    unittest.main()
