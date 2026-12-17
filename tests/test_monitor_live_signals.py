"""Live-signal monitor: parsing, gate-session filtering and derived metrics."""
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "monitor_live_signals", ROOT / "scripts" / "monitor_live_signals.py")
monitor = importlib.util.module_from_spec(_SPEC)
sys.modules["monitor_live_signals"] = monitor
assert _SPEC.loader is not None
_SPEC.loader.exec_module(monitor)


def log_line(ts, message):
    return f"{ts:%Y-%m-%d %H:%M:%S},123 - utils.logger - INFO - {message}\n"


def iso_line(ts, message, offset="+08:00"):
    """#252 之后的 app.log 行：本地 ISO-8601 到毫秒（150 上是 +08:00）。"""
    return (f"{ts.isoformat(timespec='milliseconds')}{offset} "
            f"INFO utils.logger: {message}\n")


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
        ]
        # 掉帧告警只在活动时长 >=60s 的窗口成立：连续 9 个 12.5fps 样本
        # 覆盖 17–89s（每条 100 帧 = 8s），活动约 72s。
        for i in range(9):
            lines.append(log_line(base + timedelta(seconds=25 + i * 8),
                                  "------actual avg final fps:12.5000"))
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

    def test_fps_mean_uses_samples_not_window_minima(self):
        base = datetime(2026, 12, 15, 8)
        lines = [
            log_line(base - timedelta(seconds=1), "------actual avg final fps:2.1000"),
            log_line(base, "------actual avg final fps:12.4000"),
            log_line(base + timedelta(seconds=5), "------actual avg final fps:25.0000"),
            log_line(base + timedelta(seconds=10), "------actual avg final fps:29.9000"),
            log_line(base + timedelta(seconds=11), "video resync drops=37/55 lag>250ms"),
            log_line(base + timedelta(seconds=12), "------actual avg final fps:1.5000"),
        ]
        with tempfile.TemporaryDirectory() as td:
            self._write(td, lines, mtime=base + timedelta(seconds=12))
            stats = monitor.collect(base, base + timedelta(seconds=12),
                                    Path(td), timedelta(0))
        play = stats.summary()["playback"]
        self.assertEqual((play["fps_min"], play["fps_avg"], play["fps_samples"]),
                         (12.4, 19.4691, 3))
        self.assertEqual(play["fps_sample_mean"], 22.4333)
        self.assertEqual(play["resync_drops_max"], 37)
        # 窗口只有 12s：活动 10s < 60s，最低帧不参与掉帧告警。
        self.assertEqual((play["active_seconds"], play["idle_mix"]), (10.12, True))
        self.assertNotIn("渲染掉帧：最低 12.4fps", stats.alerts())
        self.assertIn("画面追帧丢帧：单次最多 37 帧", stats.alerts())

    def test_closed_window_keeps_exact_midnight_edges_not_neighboring_milliseconds(self):
        start = datetime(2026, 12, 15, 23, 59, 59, 999000)
        end = start + timedelta(milliseconds=2)
        offset = timedelta(hours=8)
        with tempfile.TemporaryDirectory() as td:
            rows = []
            for ms, rate in [(-1, 1), (0, 25), (1, 20), (2, 24), (3, 2)]:
                stamp = (start + timedelta(milliseconds=ms)).isoformat(" ", "milliseconds")
                rows.append(stamp.replace(".", ",") + f" - ------actual avg final fps:{rate}.0000\n")
            self._write(td, rows, mtime=end - offset)
            stats = monitor.collect(start, end, Path(td), offset)
        play = stats.summary()["playback"]
        self.assertEqual((play["fps_samples"], play["fps_min"], play["fps_invalid"]),
                         (3, 20.0, 0))
        self.assertEqual(play["fps_avg"], round(3 / (1/25 + 1/20 + 1/24), 4))

    def test_no_fps_is_unknown_not_healthy_or_zero(self):
        base = datetime(2026, 12, 15, 8)
        stats = monitor.WindowStats(base, base + timedelta(seconds=120))
        play = stats.summary()["playback"]
        self.assertEqual((play["fps_min"], play["fps_avg"], play["fps_samples"]),
                         (None, None, 0))
        with redirect_stdout(io.StringIO()) as out:
            monitor.print_report(stats)
        self.assertIn("无发帧样本", out.getvalue())
        stats.fps.append(0.0)
        with redirect_stdout(io.StringIO()) as out:
            monitor.print_report(stats)
        self.assertIn("最低 0.0fps；按时长加权 0.0fps（1 个样本）", out.getvalue())
        self.assertIn("渲染掉帧", out.getvalue())

    def test_gate_scan_skips_ordinary_timestamps_without_losing_markers(self):
        base = datetime(2026, 12, 15, 8)
        with tempfile.TemporaryDirectory() as td:
            old = self._write(td, [log_line(base - timedelta(seconds=10),
                                            "[HOST] runner started session=before")],
                              mtime=base - timedelta(seconds=10))
            old.rename(old.with_name("livetalking.log.1"))
            lines = [log_line(base, "[model] status ok")] * 500
            lines.extend([
                log_line(base + timedelta(seconds=1), "notify:{'id':'CONSOLE-test'}"),
                log_line(base + timedelta(seconds=2), "------actual avg final fps:3.0000"),
                log_line(base + timedelta(seconds=3), "[HOST] runner stopped"),
                log_line(base + timedelta(seconds=4), "------actual avg final fps:23.9000"),
            ])
            self._write(td, lines, mtime=base + timedelta(seconds=5))
            end = base + timedelta(seconds=5)
            with mock.patch.object(monitor, "_parse_ts", wraps=monitor._parse_ts) as parse:
                gates = monitor._gate_windows(Path(td), base, end, timedelta(0))
            self.assertEqual(len(gates), 1)
            self.assertLess(parse.call_count, 10)
            stats = monitor.collect(base, end, Path(td), timedelta(0))
            self.assertEqual((stats.fps.count, stats.fps.minimum), (1, 23.9))
            # 23.9 < 24，但样本覆盖只有 4s（<60s 活动），不参与掉帧告警。
            self.assertNotIn("渲染掉帧：最低 23.9fps", stats.alerts())

    def test_once_and_follow_report_the_same_fps_samples(self):
        base = datetime(2026, 12, 15, 8)
        now = base + timedelta(seconds=120)
        with tempfile.TemporaryDirectory() as td:
            output = Path(td) / "report"
            self._write(td, [
                log_line(base, "------actual avg final fps:12.4000"),
                log_line(base + timedelta(seconds=4), "------actual avg final fps:25.0000"),
            ], mtime=now)
            args = ["--log-dir", td, "--log-offset-hours", "0"]
            with mock.patch.object(monitor, "log_now", return_value=now), \
                    redirect_stdout(io.StringIO()) as out:
                self.assertEqual(monitor.main(args + ["--once", "--minutes", "2"]), 0)
            self.assertIn("最低 12.4fps；按时长加权 16.5775fps（2 个样本）", out.getvalue())
            with mock.patch.object(monitor, "log_now", side_effect=[base, now]), \
                    mock.patch.object(monitor.time, "sleep", side_effect=[None, KeyboardInterrupt]), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(monitor.main(args + ["--follow", "--out", str(output)]), 0)
            report = json.loads((output / "live-signals.jsonl").read_text(encoding="utf-8"))
            self.assertEqual(report["playback"]["fps_avg"], 16.5775)
            self.assertEqual(report["playback"]["fps_samples"], 2)
            human = (output / "live-signals.log").read_text(encoding="utf-8")
            self.assertIn("fps_min 12.4，fps_avg 16.5775，fps_samples 2", human)

    def test_malformed_frames_and_bad_datetimes_do_not_stop_scanning(self):
        base = datetime(2026, 12, 15, 8)
        lines = [
            log_line(base, "------actual avg final fps:23.9000"),
            "2026-02-30 12:12:12,123 - [HOST] runner started session=bad\n",
            "------actual avg final fps:1.0000\n",  # 不能继承上一条有效时间
        ]
        for token in ("NaN", "inf", "-7.0", "2.0.1", "1" * 5000 + ".0", ""):
            lines.append(log_line(base, "------actual avg final fps:" + token))
        lines.append(log_line(base, "------actual avg final fps:25.0000"))
        with tempfile.TemporaryDirectory() as td:
            self._write(td, lines, mtime=base + timedelta(seconds=5))
            monitor.clock_offset(Path(td))
            stats = monitor.collect(base, base + timedelta(seconds=5),
                                    Path(td), timedelta(0))
        report = stats.summary()
        json.dumps(report, allow_nan=False)
        self.assertEqual(report["playback"]["fps_invalid"], 6)
        self.assertEqual(report["playback"]["fps_samples"], 2)
        self.assertEqual(report["playback"]["fps_min"], 23.9)
        # 5s 窗口活动不足 60s：低帧仍记录在 fps_min，但不触发掉帧告警。
        self.assertNotIn("渲染掉帧：最低 23.9fps", report["alerts"])
        self.assertIn("帧率样本异常：6 条，不可据此验收", report["alerts"])

    def test_long_window_fps_is_bounded_and_keeps_early_drops(self):
        stats = monitor.FpsStats()
        stats.append(12.5)
        for _ in range(100_000):
            stats.append(25.0)
        self.assertEqual((stats.count, stats.minimum), (100_001, 12.5))
        self.assertEqual(stats.average(), round(100_001 / (1/12.5 + 100_000/25), 4))
        self.assertTrue(all(isinstance(x, (int, float, Decimal)) for x in vars(stats).values()))

    def test_fps_mean_is_stable_at_ties(self):
        rates = [29.9] * 6 + [12.3] * 5 + [24.0] * 5
        for batch in (rates, reversed(rates)):
            stats = monitor.FpsStats()
            for rate in batch:
                stats.append(rate)
            self.assertEqual(stats.sample_mean(), 22.5562)

    def test_weighted_ties_and_large_rates_keep_local_precision(self):
        for rates in ((3.0002, 21.0014), (10.5007, 31.5021), (1e16, 1e16)):
            exact = len(rates) / sum(1 / Fraction(str(rate)) for rate in rates)
            with localcontext() as ctx:
                ctx.prec = 6
                stats = monitor.FpsStats()
                for rate in rates:
                    stats.append(rate)
                self.assertEqual(stats.average(), float(round(exact, 4)))
                self.assertIsNotNone(stats.sample_mean())
                self.assertEqual(ctx.prec, 6)

    def test_24fps_threshold_unchanged_and_tail_only_votes_400_rows(self):
        base = datetime(2026, 12, 15, 8)
        stats = monitor.WindowStats(base, base + timedelta(seconds=120))
        stats.fps.append(24.0)
        self.assertEqual(stats.alerts(), [])
        with tempfile.TemporaryDirectory() as td:
            self._write(td, [log_line(base, "status")] * 1_000)
            with mock.patch.object(monitor, "_parse_ts", wraps=monitor._parse_ts) as parse:
                monitor.clock_offset(Path(td))
            self.assertEqual(parse.call_count, 400)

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

    def test_pure_idle_window_reports_no_activity_and_no_alert(self):
        base = datetime(2026, 12, 17, 11, 0, 0)
        stats = monitor.WindowStats(base, base + timedelta(seconds=120))
        play = stats.summary()["playback"]
        self.assertEqual((play["active_seconds"], play["idle_seconds"],
                          play["idle_mix"], play["fps_samples"]),
                         (0.0, 120.0, False, 0))
        self.assertEqual(stats.alerts(), [])
        with redirect_stdout(io.StringIO()) as out:
            monitor.print_report(stats)
        self.assertIn("本窗口无采样", out.getvalue())
        self.assertIn("不告警", out.getvalue())

    def test_idle_mix_window_counts_only_active_segments(self):
        base = datetime(2026, 12, 17, 11, 0, 0)
        lines = []
        # 活动段一 0–30s，活动段二约 100–120s；中间约 65s 没有任何发帧日志。
        for i in range(10):
            lines.append(log_line(base + timedelta(seconds=i * 10 / 3),
                                  "------actual avg final fps:20.0000"))
        for i in range(7):
            lines.append(log_line(base + timedelta(seconds=100 + i * 10 / 3),
                                  "------actual avg final fps:20.0000"))
        with tempfile.TemporaryDirectory() as td:
            self._write(td, lines, mtime=base + timedelta(seconds=120))
            stats = monitor.collect(base, base + timedelta(seconds=120),
                                    Path(td), timedelta(0))
        play = stats.summary()["playback"]
        # 20fps 每批覆盖 5s：第一段 0–30s，第二段 95–116s（120s 那条样本在窗外）；
        # 中间约 65s 没有帧，合计活动约 51s，其余为空闲。
        self.assertEqual((play["active_seconds"], play["idle_seconds"]),
                         (51.12, 68.88))
        self.assertTrue(play["idle_mix"])
        self.assertEqual((play["fps_min"], play["fps_samples"]), (20.0, 16))
        # 活动 51s < 60s：最低 20fps 也不参与掉帧告警。
        self.assertEqual(stats.alerts(), [])

    def test_connection_warmup_first_100_frames_are_excluded(self):
        base = datetime(2026, 12, 17, 11, 0, 0)
        lines = [log_line(base, "video start:62233.592499")]
        # 建连首 100 帧：落盘于 video start 后 4s，覆盖起点在建连之前。
        lines.append(log_line(base + timedelta(seconds=4),
                              "------actual avg final fps:22.4000"))
        for i in range(36):
            lines.append(log_line(base + timedelta(seconds=7 + i * 3),
                                  "------actual avg final fps:30.0000"))
        with tempfile.TemporaryDirectory() as td:
            self._write(td, lines, mtime=base + timedelta(seconds=120))
            stats = monitor.collect(base, base + timedelta(seconds=120),
                                    Path(td), timedelta(0))
        play = stats.summary()["playback"]
        self.assertEqual(play["fps_warmup_samples"], 1)
        self.assertEqual((play["fps_min"], play["fps_samples"]), (30.0, 36))
        self.assertGreaterEqual(play["active_seconds"], 60.0)
        self.assertEqual(stats.alerts(), [])

    def test_low_fps_active_window_alerts(self):
        base = datetime(2026, 12, 17, 11, 0, 0)
        lines = []
        for i in range(21):
            lines.append(log_line(base + timedelta(seconds=20 + i * 4),
                                  "------actual avg final fps:22.4000"))
        with tempfile.TemporaryDirectory() as td:
            self._write(td, lines, mtime=base + timedelta(seconds=120))
            stats = monitor.collect(base, base + timedelta(seconds=120),
                                    Path(td), timedelta(0))
        play = stats.summary()["playback"]
        # 21 条 22.4fps 覆盖约 15.5–100s，活动 84.5s >= 60s → 必须告警。
        self.assertGreaterEqual(play["active_seconds"], 60.0)
        self.assertTrue(play["idle_mix"])
        self.assertIn("渲染掉帧：最低 22.4fps", stats.alerts())

    def test_legacy_and_iso_timestamps_both_parse(self):
        base = datetime(2026, 12, 14, 13, 35, 0)
        offset = timedelta(hours=8)
        with tempfile.TemporaryDirectory() as td:
            self._write(td, [
                log_line(base, "------actual avg final fps:25.0000"),
                iso_line(base + timedelta(seconds=10),
                         "------actual avg final fps:12.5000"),
            ], mtime=base + timedelta(seconds=10) - offset)
            stats = monitor.collect(base, base + timedelta(seconds=20),
                                    Path(td), offset)
        report = stats.summary()
        self.assertEqual((report["playback"]["fps_min"],
                          report["playback"]["fps_samples"]), (12.5, 2))
        self.assertEqual((report["sampling"]["lines_legacy"],
                          report["sampling"]["lines_iso"],
                          report["sampling"]["lines_unparsed"]), (1, 1, 0))
        self.assertEqual(report["sampling"]["events"], 2)

    def test_mixed_formats_normalize_before_windowing(self):
        """同一窗口混排 legacy 墙钟与 ISO 带时区行：按真实时间比较，跨窗不混算。"""
        base = datetime(2026, 12, 14, 17, 0, 0)  # CST 墙钟
        offset = timedelta(hours=8)
        utc_equiv = base - offset                  # 同一时刻的 UTC 表示
        in_window_z = utc_equiv + timedelta(seconds=2)
        out_window_z = utc_equiv - timedelta(seconds=1)
        with tempfile.TemporaryDirectory() as td:
            self._write(td, [
                log_line(base, "[HOST] transcript: legacy 同一窗口"),
                iso_line(base + timedelta(seconds=1), "[HOST] say(answer): 紧接着回答"),
                f"{in_window_z.isoformat()}Z INFO utils: "
                f"[HOST] transcript: Z 同一窗口\n",
                f"{out_window_z.isoformat()}Z INFO utils: "
                f"[HOST] transcript: Z 窗外\n",
                log_line(base + timedelta(hours=1), "[HOST] transcript: legacy 窗外"),
            ], mtime=base + timedelta(minutes=5) - offset)
            stats = monitor.collect(base, base + timedelta(minutes=5), Path(td), offset)
        self.assertEqual(sorted(ts for ts, _ in stats.transcripts),
                         [base + timedelta(milliseconds=123),
                          base + timedelta(seconds=2)])
        self.assertEqual(stats.early_replies(), 1)
        self.assertEqual(stats.summary()["sampling"]["events"], 3)

    def test_unparsed_timestamp_lines_are_skipped_and_counted(self):
        base = datetime(2026, 12, 14, 13, 35, 0)
        offset = timedelta(hours=8)
        with tempfile.TemporaryDirectory() as td:
            self._write(td, [
                log_line(base, "------actual avg final fps:25.0000"),
                "2026-02-30 12:12:12,123 - utils.logger - INFO - "
                "[HOST] transcript: 坏日期\n",
                "------actual avg final fps:1.0000\n",  # 不能继承坏行的上一条时间
                "2026-12-14 13:35:02extra - [HOST] transcript: 坏分隔\n",
                iso_line(base + timedelta(seconds=10),
                         "------actual avg final fps:12.4000"),
            ], mtime=base + timedelta(seconds=10) - offset)
            stats = monitor.collect(base, base + timedelta(seconds=20),
                                    Path(td), offset)
        report = stats.summary()
        self.assertEqual(report["sampling"]["lines_unparsed"], 2)
        self.assertEqual(report["sampling"]["events"], 2)
        self.assertEqual((report["playback"]["fps_samples"],
                          report["playback"]["fps_min"]), (2, 12.4))

    def test_old_samples_outside_window_are_no_sampling(self):
        base = datetime(2026, 12, 15, 8)
        start = base + timedelta(minutes=20)
        with tempfile.TemporaryDirectory() as td:
            self._write(td, [log_line(base, "------actual avg final fps:14.2000")],
                        mtime=start + timedelta(minutes=5))
            stats = monitor.collect(start, start + timedelta(minutes=5),
                                    Path(td), timedelta(0))
        report = stats.summary()
        self.assertEqual(report["sampling"]["events"], 0)
        self.assertIsNone(report["sampling"]["last_event"])
        self.assertEqual(report["playback"]["fps_samples"], 0)
        self.assertEqual(report["sampling"]["lines_legacy"], 1)  # 读到了，但不在窗口
        with redirect_stdout(io.StringIO()) as out:
            monitor.print_report(stats)
        self.assertIn("无采样", out.getvalue())

    def test_iso_gate_session_is_excluded(self):
        base = datetime(2026, 12, 14, 17, 0, 0)
        offset = timedelta(hours=8)
        with tempfile.TemporaryDirectory() as td:
            self._write(td, [
                iso_line(base, "[HOST] runner started mode=wav session=gate-iso"),
                iso_line(base + timedelta(seconds=1),
                         "notify:{'_trace_id': 'host-baseline-v1:1:l1:t0', "
                         "'status': 'start', '_remote_speech_id': 1}"),
                iso_line(base + timedelta(seconds=2),
                         "[ASR-Qwen3] utterance queued: speech=0.6s audio=1.6s"),
                iso_line(base + timedelta(seconds=30), "[HOST] runner stopped"),
                iso_line(base + timedelta(seconds=31),
                         "[ASR-Qwen3] utterance queued: speech=2.0s audio=3.2s"),
            ], mtime=base + timedelta(minutes=5) - offset)
            stats = monitor.collect(base, base + timedelta(minutes=5),
                                    Path(td), offset)
        self.assertEqual(stats.utterances, [2.0])
        self.assertEqual(stats.gate_windows, 1)

    def test_clock_offset_uses_iso_explicit_offset(self):
        wall_now = datetime.utcnow() + timedelta(hours=8)
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "livetalking.log").write_text(
                "".join(iso_line(wall_now, f"line {i}") for i in range(20)),
                encoding="utf-8")
            self.assertEqual(monitor.clock_offset(Path(td)), timedelta(hours=8))


if __name__ == "__main__":
    unittest.main()
