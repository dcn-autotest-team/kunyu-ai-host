"""Offline regressions for false release evidence. No service, real meeting or network."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import av
import numpy as np
import soundfile as sf

from scripts import bench_baseline as bench, optimization_gate as gate
from tests.test_av_sync_evidence import probe, evaluate
from tests.tools import av_sync_gate as av_gate, run_host_scenario as scenario
from tests.tools.perf_e2e_20261206 import analyze_replay
from utils import trace

NS = 10**9


def frame(t, sample=0):
    return dict(received_ns=round(t * NS), first_above_threshold_sample=sample,
                samples=960, sample_rate=48000)


def markers(tid, kind, a, b, **extra):
    return [dict(_trace_id=tid, kind=kind, status=status, received_ns=round(t * NS), **extra)
            for status, t in (("start", a), ("end", b))]


def capture(frames, marks=(), host=(), transcript=()):
    return dict(feed_start_epoch=100., record_start_epoch=100.,
                avatar_audio={"seconds": 10.}, final_status={
                    "wav_started_at": 100., "brain": {"host_log": host, "transcript": transcript}},
                pcm_capture={"feed_sent_ns": NS, "frames": frames, "speech_events": marks})


def benchmark(data, segments=()):
    """Exercise the benchmark report path; replace only its external runner and inputs."""
    with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
        root = Path(directory)
        (root / "e2e").mkdir()
        (root / "e2e/result.json").write_text(json.dumps(data))
        (root / "spec").write_text(json.dumps({"segments": segments}))
        for key, val in (("ROOT", root), ("MEDIA", root), ("LOG_FILE", root / "missing"),
                         ("BASELINE_SPEC", root / "spec")):
            stack.enter_context(patch.object(bench, key, val, create=True))
        stack.enter_context(patch.object(bench, "ensure_idle"))
        stack.enter_context(patch.object(bench.subprocess, "run", return_value=SimpleNamespace(
            returncode=0, stdout="", stderr="")))
        stack.enter_context(patch.object(bench.sf, "info", return_value=SimpleNamespace(duration=10)))
        return bench.run_e2e()


def reports(m, evidence=None):
    ev = dict(feed_status=200, expected_frames=1665, feeder_frames=1665,
              max_source_frames=1665, error_count=0, early_stop_count=0)
    return {c["id"]: c for c in gate.evaluate_e2e(
        m, {"e2e": {"asr": {"cer": 0}}}, {**ev, **(evidence or {})}, {"final_audio": 1})}


class PlaybackEvidence(unittest.TestCase):
    def test_prose_frozen_after_good_probe_and_normal_control(self):
        for mouth, expected in ((0.0, "FAIL"), (None, "REVIEW"), (0.4, "PASS")):
            with self.subTest(expected=expected):
                data = probe()
                start = data["samples"][-1]["now"] + 50
                before = data["samples"][-1].copy()
                for i in range(100):
                    data["samples"].append(dict(before, now=start + i * 50,
                        at=before["at"] + (i + 1) * .05, vt=before["vt"] + (i + 1) * .05,
                        vf=before["vf"] + round((i + 1) * 1.5), imgDiff=0.8, mouthDiff=mouth, rms=.15))
                data["marks"].append({"name": "prose_start", "now": start})
                result, _ = evaluate(data)
                self.assertEqual(result["av.mouth_envelope"]["status"], "PASS")
                self.assertEqual(result.get("av.prose_mouth_activity", {}).get("status"), expected)

    def test_live_capture_without_prose_or_health_evidence_cannot_clear_strict(self):
        data = probe()
        analysis = av_gate.analyze(data, "", {}, 16)
        bundle = {"browser": {"connected": True, "say": {"code": 0},
                              "content_say": {"code": 0}, "data": data},
                  "analysis": analysis, "environment": {"content_phase": True, "base": "isolated"},
                  "env": {}}
        with contextlib.redirect_stdout(io.StringIO()):
            checks = av_gate.build_checks(bundle)
        rows = {x["name"]: x["status"] for x in checks}
        self.assertEqual(av_gate.gate_exit(av_gate.summarize(checks), True), 3)
        for name in ("av.prose_mouth_activity", "av.packet_loss", "render.no_frame_drops",
                     "render.no_error", "browser.rvfc_gap_p99"):
            self.assertEqual(rows.get(name), "REVIEW", name)


class ResponseEvidence(unittest.TestCase):
    def test_silent_capture_retains_null_without_crash(self):
        result = benchmark(capture([frame(1, None), frame(2, None)]))
        self.assertIsNone(result["host_speech"]["opening_from_feed_s"])

    def test_duplicate_or_out_of_window_onset_is_not_a_response(self):
        host = [{"kind": "answer", "t": 102., "_trace_id": "a"},
                {"kind": "answer", "t": 110., "_trace_id": "b"}]
        tr = [{"t": 101.9, "text": "q1"}, {"t": 109.9, "text": "q2"}]
        marks = markers("a", "answer", 3., 3.3) + markers("b", "answer", 11., 11.3)
        m = benchmark(capture([frame(3.2), frame(11.31)], marks, host, tr))
        self.assertEqual([x["final_to_audio_s"] for x in m["pcm_audio"]["per_action"]], [.3, None])
        self.assertEqual(reports(m)["e2e.final_to_audio_p50"]["status"], "FAIL")

    def test_identified_playback_not_cut_off_by_non_speech_log(self):
        host = [{"kind": "answer", "t": 102., "_trace_id": "a", "_turn_id": 1},
                {"kind": "agenda", "t": 102.01},
                {"kind": "answer", "t": 105., "_trace_id": "b", "_turn_id": 2}]
        tr = [{"t": 101.9, "text": "q1", "turn_id": "1"}, {"t": 104.9, "text": "q2", "turn_id": "2"}]
        marks = markers("a", "answer", 3.15, 3.4, _turn_id=1) + markers("b", "answer", 6.1, 6.4, _turn_id=2)
        m = benchmark(capture([frame(3.2), frame(6.2)], marks, host, tr))
        self.assertEqual([x["final_to_audio_s"] for x in m["pcm_audio"]["per_action"]], [.3, .3])
        self.assertEqual(reports(m)["e2e.final_to_audio_p50"]["status"], "PASS")

    def test_overlap_does_not_assign_one_frame_to_two_traces(self):
        host = [{"kind": "answer", "t": 102, "_trace_id": k} for k in ("a", "b")]
        tr = [{"t": 101.9, "text": "q"}]
        m = benchmark(capture([frame(3.2)], markers("a","answer",3,3.4) +
                              markers("b","answer",3.1,3.3), host, tr))
        self.assertEqual([x["final_to_audio_s"] for x in m["pcm_audio"]["per_action"]], [None, None])

    def test_no_live_evidence_never_uses_cached_origin_or_negative_latency(self):
        for value in (None, -3.7, float("nan")):
            with self.subTest(value=value):
                m = {"host_speech": {"per_line": [{"kind": "answer", "final_to_audio_s": value}],
                                     "final_to_audio_s": {"p50": value}},
                     "host_audio": {"first_audio_after_action_s": {"p50": .1}}}
                rows = reports(m)
                for key in ("e2e.final_to_audio_p50", "e2e.live_final_to_audio"):
                    self.assertEqual(rows[key]["status"], "FAIL")

    def test_positive_cache_evidence_plus_measured_receiver_onset(self):
        host = [{"t": 102, "kind": "answer", "_trace_id": "a"}]
        data = capture([frame(3.2)], markers("a","answer",3,3.3), host, [{"t": 101.9, "text": "q"}])
        m = benchmark(data)
        prefix = "2026-12-08 09:10:11,000 - x - INFO - "
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "result.json").write_text(json.dumps(data))
            (root / "server_log.txt").write_text(prefix + "[RemoteM150] cache hit kind=answer chars=2\n"
                                                   + prefix + "[HOST] say(answer): ok\n")
            rows = reports(m, gate._read_e2e_evidence(root))
            self.assertEqual(rows["e2e.final_to_audio_p50"]["status"], "PASS")
            self.assertEqual(rows["e2e.live_final_to_audio"]["status"], "SKIP")
            (root / "server_log.txt").write_text(prefix + "[HOST] say(answer): ok\n")
            self.assertEqual(reports(m, gate._read_e2e_evidence(root))["e2e.live_final_to_audio"]["status"], "FAIL")

    def test_corpus_cer_counts_sentences_that_failed_matching(self):
        seg = [dict(start=i*5, end=i*5+2, text="甲乙丙丁") for i in range(13)]
        tr = [dict(t=100+s["end"], text="戊己庚辛" if i else s["text"]) for i, s in enumerate(seg)]
        m = benchmark(capture([], transcript=tr), seg)
        self.assertEqual(m["asr"]["matched_segments"], 1)
        self.assertAlmostEqual(m["asr"]["cer"], 12/13, places=4)
        self.assertEqual(reports(m)["e2e.asr_cer"]["status"], "FAIL")

    def test_done_only_is_not_audio_and_sender_precedence_is_unchanged(self):
        with patch.object(trace, "JSONL_ENABLED", False):
            for i, (stages, expected) in enumerate([
                    ([("speech_done", 1.2)], None), ([("tts_first_sound", 1.3)], 300.),
                    ([("tts_first_sound", 1.3), ("webrtc_audio_start", 1.5)], 500.)]):
                rid = f"isolated-evidence-boundary-{i}"
                with patch.dict(trace._meetings, {}, clear=True):
                    trace.event("asr_final", t=1, turn_id=1, run_id=rid)
                    for name, t in stages:
                        trace.event(name, t=t, turn_id=1, run_id=rid)
                    self.assertEqual(trace.summary(rid)["turn_p50_ms"], expected)


class CaptureEvidence(unittest.TestCase):
    def test_packed_and_planar_stereo_preserve_timing_channels_and_energy(self):
        mono = np.zeros(960, dtype=np.int16)
        mono[240:] = 1000
        expected = np.stack([mono, -mono], axis=1)
        for fmt, arr in (("s16", expected.reshape(1, -1)), ("s16p", expected.T.copy())):
            with self.subTest(format=fmt), tempfile.TemporaryDirectory() as directory:
                fr = av.AudioFrame.from_ndarray(arr, format=fmt, layout="stereo")
                fr.sample_rate = 48000
                rec = scenario.Recorder(True)
                rec.add(fr)
                path = Path(directory) / "audio.wav"
                report = rec.save(path)
                decoded, sr = sf.read(path, dtype="int16", always_2d=True)
                np.testing.assert_array_equal(decoded, expected)
                self.assertEqual((sr, report["seconds"]), (48000, .02))
                self.assertGreater(report["rms_per_sec"][0]["rms"], .01)
                self.assertEqual(rec.pcm_timing[0]["first_above_threshold_sample"], 240)

    def test_cached_line_and_first_partial_frame_gap_survive_replay(self):
        tid = "cached"
        data = capture([frame(2,480), frame(2.3), frame(2.32)], markers(tid,"answer",1.9,2.4))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "result").write_text(json.dumps(data))
            (root / "trace").write_text(json.dumps(dict(t=100., name="host_line_queued", trace_id=tid,
                                                         kind="answer", turn_id=1, text="ok")))
            r = analyze_replay.summarize(root / "result", root / "trace", None, root, "test")
        self.assertEqual([row["trace_id"] for row in r["lines"]], [tid])
        self.assertEqual(r["stats"]["pcm_gap_max_after_onset_ms"]["max"], 300)
        self.assertEqual(r["stats"]["pcm_gaps_over_80ms_total"], 1)

    def test_each_paired_clip_must_have_metrics_and_real_paired_frames(self):
        metrics = {k: {"mean": 40 if k.startswith("psnr") else .99} for k in
                   ("psnr_full", "ssim_full", "psnr_face", "ssim_face", "ssim_mouth")}
        with tempfile.TemporaryDirectory() as directory, patch.object(gate, "QUALITY_DIR", Path(directory)):
            good = dict(metrics, frames_decoded=dict(ref=240, cand=240, paired=240))
            bad = dict(frames_decoded=dict(ref=0, cand=0))
            folder = Path(directory) / "results"
            folder.mkdir()
            (folder / "video_paired_good.json").write_text(json.dumps({"pass": True, "metrics": good}))
            self.assertTrue(all(c["status"] == "PASS" for c in gate.evaluate_video_quality_evidence({})))
            (folder / "video_paired_empty.json").write_text(json.dumps({"pass": True, "metrics": bad}))
            result = {c["id"]: c["status"] for c in gate.evaluate_video_quality_evidence({})}
            self.assertEqual(result["quality.video_frame_count"], "FAIL")
            self.assertEqual(result["quality.video_ssim_mouth"], "FAIL")
