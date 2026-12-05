"""后台监控采集的纯函数单测：npu-smi 解析与 WebRTC 上报限流。"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ["KUNYU_METRICS_NO_SAMPLERS"] = "1"
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.admin_metrics import parse_npu_info, _eval_tts  # noqa: E402
from server import webrtc_stats  # noqa: E402

NPU_SAMPLE = """
| 0     910B4-1             | OK            | 77.6                 45                      0    / 0                |
| 0                         | 0000:85:00.0  | 0                    0    / 0                9978 / 65536            |
| 6     910B4-1             | OK            | 72.0                 42                      0    / 0                |
| 0                         | 0000:9E:00.0  | 0                    0    / 0                44311 / 65536            |
| 6       0                 | 2288287       | python             | 40944                  | NA                      |
"""


class NpuParseTest(unittest.TestCase):
    def test_cards_and_processes(self):
        cards, procs = parse_npu_info(NPU_SAMPLE)
        self.assertEqual([c["id"] for c in cards], [0, 6])
        self.assertEqual(cards[0]["temp_c"], 45.0)
        self.assertEqual(cards[0]["power_w"], 77.6)
        self.assertEqual(cards[0]["hbm_used_mb"], 9978.0)
        self.assertEqual(cards[0]["hbm_total_mb"], 65536.0)
        self.assertEqual(cards[1]["hbm_percent"], round(44311 / 65536 * 100, 1))
        self.assertEqual(len(procs), 1)
        self.assertEqual(procs[0]["npu"], 6)
        self.assertEqual(procs[0]["pid"], 2288287)
        self.assertEqual(procs[0]["name"], "python")

    def test_bad_health_is_kept(self):
        text = ("| 7     910B4-1             | Alarm         | 80.0                 88"
                "                      0    / 0                |\n"
                "| 0                         | 0000:A4:00.0  | 0                    0"
                "    / 0                3426 / 65536            |\n")
        cards, _ = parse_npu_info(text)
        self.assertEqual(cards[0]["health"], "Alarm")
        self.assertEqual(cards[0]["temp_c"], 88.0)


class WebRtcStatsTest(unittest.TestCase):
    def setUp(self):
        webrtc_stats._STORE.clear()

    def test_rates_are_computed_from_counter_deltas(self):
        payload1 = {
            "connection_state": "connected",
            "video": {"bytes_received": 1000000, "frames_decoded": 480, "fps": 24.5},
            "audio": {"bytes_received": 320000},
            "rtt_ms": 38.5,
        }
        payload2 = {
            "connection_state": "connected",
            "video": {"bytes_received": 1500000, "frames_decoded": 720, "fps": None},
            "audio": {"bytes_received": 480000},
            "rtt_ms": 39.0,
        }
        with mock.patch.object(webrtc_stats.time, "time", side_effect=[100.0, 102.0, 102.0]):
            webrtc_stats.record("sid-1", payload1)
            webrtc_stats.record("sid-1", payload2)
            snap = webrtc_stats.snapshot("sid-1")
        self.assertAlmostEqual(snap["video_kbps"], 2000.0, places=1)
        self.assertAlmostEqual(snap["audio_kbps"], 640.0, places=1)
        self.assertAlmostEqual(snap["video"]["fps"], 120.0, places=1)
        self.assertEqual(snap["rtt_ms"], 39.0)

    def test_non_numeric_fields_are_dropped(self):
        with mock.patch.object(webrtc_stats.time, "time", return_value=100.0):
            webrtc_stats.record("sid-2", {
                "video": {"bytes_received": "bad", "packets_lost": float("nan"),
                          "fps": 20},
                "connection_state": "connected",
            })
            snap = webrtc_stats.snapshot("sid-2")
        self.assertNotIn("bytes_received", snap["video"])
        self.assertNotIn("packets_lost", snap["video"])
        self.assertEqual(snap["video"]["fps"], 20.0)


class TtsLinkDetailTest(unittest.TestCase):
    def test_uploaded_voices_are_not_counted_as_presets(self):
        status, detail = _eval_tts({
            "voices": ["zh_female_ref1", "zh_test_low"],
            "uploaded_voices": [
                {"name": "zh_female_ref1"},
                {"name": "zh_test_low"},
            ],
        })
        self.assertEqual(status, "up")
        self.assertEqual(detail, "0 个预设音色 · 2 个克隆音色")

    def test_presets_and_uploads_are_counted_separately(self):
        status, detail = _eval_tts({
            "voices": ["builtin_a", "builtin_b", "cloned"],
            "uploaded_voices": [{"name": "cloned"}],
        })
        self.assertEqual(status, "up")
        self.assertEqual(detail, "2 个预设音色 · 1 个克隆音色")


if __name__ == "__main__":
    unittest.main()
