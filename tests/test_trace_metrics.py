"""追踪汇总与历史库单测：不依赖网络、NPU、TTS。"""
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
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
        metrics_store._LAST_LIVE_SAMPLE.clear()
        self.tmp.cleanup()

    def _sample(self, active=True, run_id="r1", ts=None, *,
                meeting_id="m1", started_at=900.0, duration=100.0,
                transcript=5, error=None, reconnect_count=1,
                gap_p99_ms=80.0):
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
                "active": active, "run_id": run_id, "meeting_id": meeting_id,
                "started_at": started_at, "duration_sec": duration,
                "transcript": {"count": transcript}, "error": error,
            },
            "webrtc": {
                "peers": [{"video": {"queue_depth": 2, "gap_p99_ms": gap_p99_ms},
                          "audio": {"queue_depth": 1}}],
                "client": {"video": {"fps": 24.0, "packets_lost": 1, "jitter_ms": 3.0},
                           "video_kbps": 1800.0, "rtt_ms": 30.0,
                           "reconnect_count": reconnect_count},
            },
        }

    def _row(self, run_id):
        rows = [row for row in metrics_store.history()["meetings"]
                if row["run_id"] == run_id]
        self.assertEqual(len(rows), 1)
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            summary_row = conn.execute(
                "SELECT summary_json FROM meeting_sli WHERE run_id=?",
                (run_id,)).fetchone()
        finally:
            conn.close()
        row = dict(rows[0])
        row["summary"] = json.loads(summary_row["summary_json"] or "{}")
        return row

    def test_meeting_sli_uses_trace_window_not_stale_sampling(self):
        """#870：60s 采样快照的 duration/结束采样时间不能当真实时长。"""
        trace.begin_meeting("r-window", meeting_id="m-window", started_at=1000.25)
        trace.event("asr_final", turn_id=1, t=1001.0)
        trace.event("tts_posted", trace_id="l1", turn_id=1, t=1001.1)
        trace.event("tts_first_sound", trace_id="l1", turn_id=1, t=1001.4,
                    kind="opening")
        trace.event("webrtc_audio_start", trace_id="l1", turn_id=1, t=1001.6)
        # 会议中只在 1060s 采到一次，旧逻辑会把 duration=60 / ended=now 当结果。
        metrics_store.observe_meeting(self._sample(
            active=True, run_id="r-window", ts=1060.0,
            meeting_id="m-window", started_at=1000.25, duration=60.0))
        trace.end_meeting("r-window", t=1092.5)
        metrics_store.observe_meeting(self._sample(
            active=False, run_id="r-window", ts=1120.0,
            meeting_id="m-window", started_at=1000.25, duration=0.0))
        row = self._row("r-window")
        self.assertEqual(row["started_at"], 1000.25)
        self.assertEqual(row["ended_at"], 1092.5)
        self.assertEqual(row["duration_sec"], 92.25)
        self.assertEqual(row["turn_p50_ms"], 600.0)
        self.assertEqual(row["summary"]["timing_source"], "trace+trace")
        self.assertEqual(row["summary"]["sampled"]["duration_sec"], 60.0)

    def test_unsampled_short_meeting_finalized_on_close_record(self):
        """无 active 采样的短会：收尾直接按 trace/注册表时刻落库、重复收尾不覆盖。"""
        trace.begin_meeting("short:1000", meeting_id="short", started_at=1000.25)
        trace.end_meeting("short:1000", t=1005.0)
        record = {"instance_id": "short", "state": "closed",
                  "started_at": 1000250, "ended_at": 1005000}
        row = metrics_store.finalize_from_record(record)
        self.assertIsNotNone(row)
        got = self._row("short:1000")
        self.assertEqual(got["duration_sec"], 4.75)
        self.assertEqual(got["ended_at"], 1005.0)
        self.assertEqual(got["started_at"], 1000.25)
        # 迟到的重复收尾（更晚时间）不能改写已落库的权威结果。
        metrics_store.finalize_from_record({
            "instance_id": "short", "state": "closed",
            "started_at": 1000250, "ended_at": 1200000})
        again = self._row("short:1000")
        self.assertEqual(again["duration_sec"], 4.75)
        self.assertEqual(again["ended_at"], 1005.0)

    def test_unsampled_short_meeting_discovered_from_trace(self):
        """采样轮询两次之间开始又结束的会，下一条 inactive 采样也能补写。"""
        trace.begin_meeting("tiny:2000", meeting_id="tiny", started_at=2000.25)
        trace.end_meeting("tiny:2000", t=2005.0)
        metrics_store.observe_meeting(self._sample(active=False, ts=2060.0))
        row = self._row("tiny:2000")
        self.assertEqual(row["duration_sec"], 4.75)
        self.assertEqual(row["ended_at"], 2005.0)

    def test_unknown_end_keeps_nulls_with_sampled_evidence(self):
        """没有权威结束时刻：不拿 now/旧 duration 伪造，字段 NULL + 保留证据。"""
        trace.begin_meeting("u:3000", meeting_id="u", started_at=3000.0)
        metrics_store.observe_meeting(self._sample(
            active=True, run_id="u:3000", ts=3050.0,
            meeting_id="u", started_at=3000.0, duration=50.0))
        metrics_store.observe_meeting(self._sample(active=False, ts=3110.0))
        row = self._row("u:3000")
        self.assertIsNone(row["duration_sec"])
        self.assertIsNone(row["ended_at"])
        self.assertEqual(row["started_at"], 3000.0)
        self.assertFalse(row["summary"]["authoritative"])
        self.assertEqual(row["summary"]["sampled"]["duration_sec"], 50.0)
        self.assertIn("no_end", row["summary"]["timing_source"])

    def test_normal_and_abnormal_end_authoritative(self):
        """正常结束/异常结束都按权威起止落库，异常保留 error/转写计数。"""
        trace.begin_meeting("ok:4000", meeting_id="ok", started_at=4000.5)
        trace.event("asr_final", turn_id=1, t=4001.0)
        trace.end_meeting("ok:4000", t=4060.75)
        normal = metrics_store.finalize_meeting(
            meeting_id="ok", data=self._sample(
                active=False, run_id="ok:4000", ts=4110.0,
                meeting_id="ok", started_at=4000.5, duration=0.0,
                reconnect_count=1, gap_p99_ms=80.0))
        self.assertEqual(normal["duration_sec"], 60.25)
        self.assertEqual(normal["ended_at"], 4060.75)
        self.assertEqual(normal["error_count"], 0)
        self.assertEqual(normal["reconnect_count"], 1)

        trace.begin_meeting("bad:5000", meeting_id="bad", started_at=5000.0)
        trace.end_meeting("bad:5000", t=5007.0)
        brain = SimpleNamespace(
            meeting_id="bad", run_id="bad:5000", started_at=5000.0,
            closed_at=None, error="TTS 播报失败",
            transcript=[{"text": "一"}, {"text": "二"}])
        bad = metrics_store.finalize_meeting(brain=brain)
        self.assertEqual(bad["run_id"], "bad:5000")
        self.assertEqual(bad["duration_sec"], 7.0)
        self.assertEqual(bad["ended_at"], 5007.0)
        self.assertEqual(bad["error_count"], 1)
        self.assertEqual(bad["transcript_count"], 2)

    def test_cross_meeting_rtc_metrics_do_not_leak(self):
        """滚动到下一场时，旧会不能沿用新会的 RTC 指标。"""
        trace.begin_meeting("old:6000", meeting_id="old", started_at=6000.0)
        metrics_store.observe_meeting(self._sample(
            active=True, run_id="old:6000", ts=6010.0,
            meeting_id="old", started_at=6000.0, duration=10.0,
            reconnect_count=7, gap_p99_ms=999.0))
        trace.end_meeting("old:6000", t=6020.0)
        trace.begin_meeting("new:6100", meeting_id="new", started_at=6100.0)
        metrics_store.observe_meeting(self._sample(
            active=True, run_id="new:6100", ts=6110.0,
            meeting_id="new", started_at=6100.0, duration=10.0,
            reconnect_count=0, gap_p99_ms=10.0))
        old = self._row("old:6000")
        self.assertEqual(old["duration_sec"], 20.0)
        self.assertEqual(old["ended_at"], 6020.0)
        self.assertEqual(old["reconnect_count"], 7)
        self.assertEqual(old["frame_gap_p99_ms"], 999.0)
        new = self._row("new:6100")
        self.assertEqual(new["reconnect_count"], 0)
        self.assertEqual(new["frame_gap_p99_ms"], 10.0)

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
