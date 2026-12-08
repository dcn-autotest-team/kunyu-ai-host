"""Live-signal monitor: parsing, gate-session filtering and derived metrics."""
import importlib.util
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "monitor_live_signals", ROOT / "scripts" / "monitor_live_signals.py")
monitor = importlib.util.module_from_spec(_SPEC)
sys.modules["monitor_live_signals"] = monitor
assert _SPEC.loader is not None
_SPEC.loader.exec_module(monitor)


def log_line(ts, message):
    return f"{ts:%Y-%m-%d %H:%M:%S},123 - utils.logger - INFO - {message}\n"


class MonitorSignalsTest(unittest.TestCase):
    def _write(self, directory, lines, mtime=None):
        path = Path(directory) / "livetalking.log"
        path.write_text("".join(lines), encoding="utf-8")
        if mtime is not None:
            # 监控按 UTC 解释文件 mtime；测试里显式用 UTC epoch，避免依赖进程 TZ。
            stamp = mtime.replace(tzinfo=timezone.utc).timestamp()
            os.utime(path, (stamp, stamp))
        return path

    def test_gate_session_is_excluded(self):
        base = datetime(2026, 12, 8, 17, 0, 0)
        with tempfile.TemporaryDirectory() as td:
            self._write(td, [
                log_line(base, "[HOST] runner started mode=wav session=gate-1"),
                log_line(base + timedelta(seconds=2),
                          "notify:{'_trace_id': 'host-baseline-v1:1:l1:t0', "
                          "'status': 'start', '_remote_speech_id': 1}"),
                log_line(base + timedelta(seconds=3),
                          "[ASR-Qwen3] utterance queued: speech=0.6s audio=1.6s overlap=0.0s"),
                log_line(base + timedelta(seconds=30), "[HOST] runner stopped"),
                log_line(base + timedelta(seconds=60), "[HOST] transcript: 真实发言一"),
                log_line(base + timedelta(seconds=61),
                          "[ASR-Qwen3] utterance queued: speech=2.0s audio=3.2s overlap=0.0s"),
                log_line(base + timedelta(seconds=62), "[HOST] say(answer): 回答"),
            ], mtime=base + timedelta(minutes=5))
            stats = monitor.collect(base, base + timedelta(minutes=5), Path(td),
                                    timedelta(0))
        # 门禁会话里的 0.6s 段被排除，只剩真实发言。
        self.assertEqual(stats.utterances, [2.0])
        self.assertEqual(stats.gate_windows, 1)
        self.assertEqual(stats.short_share(), 0.0)
        self.assertEqual(stats.early_replies(), 1)
        self.assertEqual(stats.alerts(), [])

    def test_gate_session_started_before_window_is_excluded(self):
        """窗口从门禁会话中途开始（监控刚启动/看最近 N 分钟）时也要排除。"""
        base = datetime(2026, 12, 8, 17, 0, 0)
        with tempfile.TemporaryDirectory() as td:
            self._write(td, [
                log_line(base - timedelta(minutes=5),
                          "[HOST] runner started mode=wav session=gate-old"),
                log_line(base - timedelta(minutes=5) + timedelta(seconds=1),
                          "notify:{'_trace_id': 'host-baseline-v1:1:l1:t0', "
                          "'status': 'start', '_remote_speech_id': 1}"),
                log_line(base + timedelta(seconds=10),
                          "[ASR-Qwen3] utterance queued: speech=0.6s audio=1.6s overlap=0.0s"),
                log_line(base + timedelta(seconds=20), "[HOST] runner stopped"),
            ], mtime=base + timedelta(minutes=5))
            stats = monitor.collect(base, base + timedelta(minutes=5), Path(td),
                                    timedelta(0))
        self.assertEqual(stats.utterances, [])
        self.assertEqual(stats.gate_windows, 1)

    def test_short_utterances_and_playback_gaps_raise_alerts(self):
        base = datetime(2026, 12, 8, 17, 0, 0)
        lines = []
        for i in range(6):
            lines.append(log_line(base + timedelta(seconds=i),
                                  "[ASR-Qwen3] utterance queued: speech=0.7s audio=1.8s overlap=0.0s"))
            lines.append(log_line(base + timedelta(seconds=i, microseconds=900000),
                                  "[HOST] transcript: 半句话"))
            lines.append(log_line(base + timedelta(seconds=i + 1),
                                  "[HOST] say(prompt): 主持人插话"))
        lines += [
            log_line(base + timedelta(seconds=20),
                      "notify:{'status': 'end', '_remote_speech_id': 1}"),
            log_line(base + timedelta(seconds=21),
                      "notify:{'status': 'start', '_remote_speech_id': 2}"),
            log_line(base + timedelta(seconds=22),
                      "[RemoteM150] video resync drops=40/31 lag>250ms (policy=delay)"),
            log_line(base + timedelta(seconds=23),
                      "------actual avg final fps:12.5000"),
        ]
        with tempfile.TemporaryDirectory() as td:
            self._write(td, lines, mtime=base + timedelta(minutes=5))
            stats = monitor.collect(base, base + timedelta(minutes=5), Path(td),
                                    timedelta(0))
        alerts = stats.alerts()
        joined = "；".join(alerts)
        self.assertIn("ASR 段", joined)
        self.assertIn("主持人接话", joined)
        self.assertIn("段间停顿", joined)
        self.assertIn("掉帧", joined)
        self.assertIn("追帧丢帧", joined)

    def test_long_gap_between_speeches_is_not_a_stutter(self):
        base = datetime(2026, 12, 8, 17, 0, 0)
        with tempfile.TemporaryDirectory() as td:
            self._write(td, [
                log_line(base, "notify:{'status': 'end', '_remote_speech_id': 1}"),
                log_line(base + timedelta(seconds=60),
                          "notify:{'status': 'start', '_remote_speech_id': 2}"),
            ], mtime=base + timedelta(minutes=5))
            stats = monitor.collect(base, base + timedelta(minutes=5), Path(td),
                                    timedelta(0))
        self.assertEqual(stats.speech_gaps(), [])
        self.assertEqual(stats.alerts(), [])

    def test_tts_request_interval(self):
        base = datetime(2026, 12, 8, 17, 0, 0)
        with tempfile.TemporaryDirectory() as td:
            self._write(td, [
                log_line(base, "OmniTTS POST http://127.0.0.1:8002/v1/audio/speech text=第一段。"),
                log_line(base + timedelta(seconds=8), "OmniTTS POST http://127.0.0.1:8002/v1/audio/speech text=第二段。"),
                log_line(base + timedelta(seconds=17), "OmniTTS POST http://127.0.0.1:8002/v1/audio/speech text=第三段。"),
            ], mtime=base + timedelta(minutes=5))
            stats = monitor.collect(base, base + timedelta(minutes=5), Path(td),
                                    timedelta(0))
        self.assertEqual(stats.summary()["tts"]["requests"], 3)
        self.assertAlmostEqual(stats.tts_request_gap_p50(), 8.5)


if __name__ == "__main__":
    unittest.main()
