"""后台监控采集的纯函数单测：npu-smi 解析与 WebRTC 上报限流。"""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["KUNYU_METRICS_NO_SAMPLERS"] = "1"
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import admin_metrics  # noqa: E402
from server.admin_metrics import _eval_asr_models, _link_specs, parse_npu_info  # noqa: E402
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



class EngineLinkSpecsTest(unittest.TestCase):
    """#233：探针必须探生效后端，而不是写死 SenseVoice 18800。"""

    def test_asr_probe_follows_effective_backend(self):
        opt = SimpleNamespace(ssl_cert=None, ssl_key=None, listenport=8010,
                              render_url="", TTS_SERVER="")
        env = {"HOST_ASR_BACKEND": "qwen3",
               "HOST_QWEN_ASR_URL": "http://127.0.0.1:8001",
               "HOST_ASR_URL": "http://127.0.0.1:18800"}
        with mock.patch.dict(os.environ, env, clear=False):
            asr = next(s for s in _link_specs(opt) if s["key"] == "asr")
        self.assertEqual(asr["url"], "http://127.0.0.1:8001/v1/models")
        self.assertIn("Qwen3-ASR", asr["hint"])
        self.assertIn("qwen3", asr["hint"])

    def test_vllm_models_payload_counts_as_up(self):
        status, detail = _eval_asr_models(
            {"data": [{"id": "qwen3-asr", "max_model_len": 4096}]})
        self.assertEqual(status, "up")
        self.assertIn("qwen3-asr", detail)
        self.assertEqual(_eval_asr_models({"data": []})[0], "degraded")


class SamplerIntervalTest(unittest.TestCase):
    """#384：采样间隔可配置且默认不变；npu-smi 超时/失败不抛出采样循环。"""

    ENV_KEYS = (
        "KUNYU_METRICS_INTERVAL_SEC",
        "KUNYU_METRICS_NPU_INTERVAL_SEC",
        "KUNYU_METRICS_NPU_TIMEOUT_SEC",
    )

    def _build(self):
        return admin_metrics._SystemSampler(), admin_metrics._NpuSampler()

    def test_defaults_keep_current_intervals(self):
        with mock.patch.dict(os.environ):
            for key in self.ENV_KEYS:
                os.environ.pop(key, None)
            system, npu = self._build()
        self.assertEqual(system.interval, 2.0)
        self.assertEqual(npu.interval, 10.0)
        self.assertEqual(npu.timeout, 8.0)

    def test_env_overrides_intervals(self):
        with mock.patch.dict(os.environ, {
            "KUNYU_METRICS_INTERVAL_SEC": "30",
            "KUNYU_METRICS_NPU_INTERVAL_SEC": "60",
            "KUNYU_METRICS_NPU_TIMEOUT_SEC": "3",
        }):
            system, npu = self._build()
        self.assertEqual(system.interval, 30.0)
        self.assertEqual(npu.interval, 60.0)
        self.assertEqual(npu.timeout, 3.0)

    def test_invalid_env_falls_back_to_defaults(self):
        with mock.patch.dict(os.environ, {
            "KUNYU_METRICS_INTERVAL_SEC": "abc",
            "KUNYU_METRICS_NPU_INTERVAL_SEC": "0",
            "KUNYU_METRICS_NPU_TIMEOUT_SEC": "-5",
        }):
            system, npu = self._build()
        self.assertEqual(system.interval, 2.0)
        self.assertEqual(npu.interval, 10.0)
        self.assertEqual(npu.timeout, 8.0)

    def test_system_sampler_uses_configured_cpu_interval(self):
        sampler = admin_metrics._SystemSampler(interval=7.0)
        calls = []

        def fake_cpu_percent(interval=None, percpu=False):
            calls.append(interval)
            raise SystemExit  # 让无限循环在第一轮退出

        fake_psutil = mock.MagicMock()
        fake_psutil.cpu_percent.side_effect = fake_cpu_percent
        with mock.patch.object(admin_metrics, "psutil", fake_psutil), \
                mock.patch.object(admin_metrics.logger, "exception"):
            with self.assertRaises(SystemExit):
                sampler._run()
        self.assertEqual(calls, [7.0])

    def test_npu_loop_survives_failure_and_uses_configured_interval(self):
        sampler = admin_metrics._NpuSampler(interval=45.0, timeout=2.0)
        with mock.patch.object(sampler, "_refresh",
                               side_effect=RuntimeError("boom")), \
                mock.patch.object(admin_metrics.logger, "exception"), \
                mock.patch.object(admin_metrics.time, "sleep",
                                  side_effect=SystemExit) as sleeper:
            with self.assertRaises(SystemExit):
                sampler._run()
        sleeper.assert_called_once_with(45.0)

    def test_npu_timeout_keeps_last_snapshot_and_does_not_raise(self):
        sampler = admin_metrics._NpuSampler(interval=10.0, timeout=1.5)
        with sampler._lock:
            sampler._data = {"available": True, "loading": False,
                             "cards": [{"id": 6}], "processes": [],
                             "ts": 100.0, "error": None}
        timed_out = admin_metrics.subprocess.TimeoutExpired(["npu-smi", "info"], 1.5)
        with mock.patch.object(admin_metrics, "_NPU_EXE",
                               "/usr/local/bin/npu-smi"), \
                mock.patch.object(admin_metrics.subprocess, "run",
                                  side_effect=timed_out) as run:
            sampler._refresh()  # 不得抛出
        self.assertEqual(run.call_args.kwargs["timeout"], 1.5)
        self.assertFalse(sampler._data["available"])
        self.assertEqual(sampler._data["cards"], [{"id": 6}])
        self.assertIn("timeout", sampler._data["error"])

if __name__ == "__main__":
    unittest.main()
