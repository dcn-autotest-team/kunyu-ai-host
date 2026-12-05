"""追踪汇总与历史库单测：不依赖网络、NPU、TTS。"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["HOST_TRACE_JSONL"] = "0"
os.environ["KUNYU_METRICS_NO_SAMPLERS"] = "1"
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from utils import trace  # noqa: E402
from server import metrics_store  # noqa: E402
from server.probe_manager import ProbeManager  # noqa: E402


class TraceSummaryTest(unittest.TestCase):
    def setUp(self):
        trace.begin_meeting("run-test", meeting_id="m-test", started_at=100.0)

    def test_turn_latencies(self):
        trace.event("asr_final", turn_id=1, t=101.0, text="问题")
        trace.event("host_line_queued", trace_id="line-1", turn_id=1,
                    t=101.1, kind="answer", text="回答")
        trace.event("tts_posted", trace_id="line-1", turn_id=1,
                    t=101.2, kind="answer", text="回答")
        trace.event("tts_first_sound", trace_id="line-1", turn_id=1,
                    t=101.4, kind="opening", text="各位好")
        trace.event("render_first_video", trace_id="line-1", turn_id=1, t=101.5)
        trace.event("webrtc_audio_start", trace_id="line-1", turn_id=1, t=101.6)
        trace.event("speech_done", trace_id="line-1", turn_id=1, t=103.0)
        summary = trace.summary("run-test")
        self.assertTrue(summary["available"])
        self.assertEqual(summary["turn_count"], 1)
        self.assertEqual(summary["turn_p50_ms"], 600.0)
        self.assertEqual(summary["tts_first_p50_ms"], 200.0)
        self.assertEqual(summary["render_first_p50_ms"], 300.0)
        self.assertEqual(summary["opening_first_audio_ms"], 1400.0)

    def test_no_events_returns_unavailable(self):
        self.assertEqual(trace.summary("missing")["available"], False)

    def test_ghost_run_ids_are_bounded(self):
        for i in range(20):
            trace.event("ghost", run_id=f"ghost-{i}", t=100.0)
        self.assertLessEqual(len(trace._meetings),
                             trace.MAX_KEPT_MEETINGS + 1)

    def test_line_ids_do_not_repeat_after_event_cap(self):
        ids = {trace.new_line_id(turn_id=1) for _ in range(2500)}
        self.assertEqual(len(ids), 2500)


class MetricsStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "metrics.db")
        metrics_store.init_db(self.db)
        metrics_store._LAST_LIVE.clear()

    def tearDown(self):
        metrics_store._LAST_LIVE.clear()
        self.tmp.cleanup()

    def _sample(self, active=True, run_id="r1", ts=None):
        ts = time.time() if ts is None else ts
        return {
            "ts": ts,
            "server": {
                "cpu": {"percent": 20.0},
                "memory": {"percent": 30.0},
                "disk": {"percent": 40.0},
                "npu": {"cards": [{"temp_c": 45, "hbm_percent": 60}]},
            },
            "links": [{"status": "up"}, {"status": "down"}],
            "meeting": {
                "active": active, "run_id": run_id, "meeting_id": "m1",
                "started_at": 900.0, "duration_sec": 100.0,
                "transcript": {"count": 5}, "error": None,
            },
            "webrtc": {
                "peers": [{"video": {"queue_depth": 2, "gap_p99_ms": 80.0},
                          "audio": {"queue_depth": 1}}],
                "client": {"video": {"fps": 24.0, "packets_lost": 1, "jitter_ms": 3.0},
                           "video_kbps": 1800.0, "rtt_ms": 30.0,
                           "reconnect_count": 1},
            },
        }

    def test_sample_and_history(self):
        now = time.time()
        metrics_store.record_sample(self._sample(ts=now - 60))
        metrics_store.record_sample(self._sample(ts=now))
        data = metrics_store.history(minutes=10, max_points=10)
        self.assertTrue(data["available"])
        self.assertEqual(len(data["samples"]), 2)
        self.assertEqual(data["samples"][0]["cpu"], 20.0)
        self.assertEqual(data["samples"][0]["links_up"], 1)

    def test_meeting_sli_on_end(self):
        trace.begin_meeting("r1", meeting_id="m1", started_at=900.0)
        trace.event("asr_final", turn_id=1, t=901.0)
        trace.event("tts_posted", trace_id="l1", turn_id=1, t=901.1)
        trace.event("tts_first_sound", trace_id="l1", turn_id=1, t=901.4, kind="opening")
        trace.event("webrtc_audio_start", trace_id="l1", turn_id=1, t=901.6)
        metrics_store.observe_meeting(self._sample(active=True))
        metrics_store.observe_meeting(self._sample(active=False))
        rows = metrics_store.history()["meetings"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["run_id"], "r1")
        self.assertEqual(rows[0]["turn_p50_ms"], 600.0)
        self.assertEqual(rows[0]["reconnect_count"], 1)


class ProbeManagerTest(unittest.IsolatedAsyncioTestCase):
    async def test_core_ready_even_if_llm_down(self):
        async def fake_probe(opt, force=False):
            return [
                {"key": "render", "status": "up", "latency_ms": 4.0},
                {"key": "tts", "status": "up", "latency_ms": 5.0},
                {"key": "asr", "status": "up", "latency_ms": 4.0},
                {"key": "llm", "status": "down", "latency_ms": 1.0},
            ]

        with mock.patch("server.probe_manager.probe_links", fake_probe):
            mgr = ProbeManager(opt=object(), interval=15)
            await mgr.refresh(force=True)
            health = mgr.health()
            self.assertTrue(health["ready"])
            self.assertFalse(health["full"])
            self.assertEqual(health["checks"]["render"]["status"], "up")
            self.assertLess(health["checks"]["render"]["age_sec"], 30)


if __name__ == "__main__":
    unittest.main()
