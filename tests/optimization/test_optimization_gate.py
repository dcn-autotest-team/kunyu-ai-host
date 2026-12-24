"""Regression tests for scripts/optimization_gate.py.

These tests never call model services and never run benchmark components.
They exercise the pure threshold/evaluation logic, including the voice-change
A/B signoff gate and the fail-closed fixes for silent-pass bugs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from scripts import optimization_gate as gate


# ── fixtures ─────────────────────────────────────────────────────


def _tts_baseline(labels=None, voice="zh_meet_m01"):
    if labels is None:
        labels = {
            "opening": 10.0,
            "answer": 7.0,
            "advance": 8.0,
            "time_check": 4.0,
            "closing": 6.0,
        }
    return {
        "tts": {
            "request": {"voice": voice},
            "aggregate": {
                "first_audio_s": {"p50": 1.0},
                "prebuffer_ready_s": {"p50": 4.0},
                "supply_ratio": {"p50": 0.8},
                "max_chunk_gap_s": {"p90": 2.0},
                "audio_s": {"p50": 7.0},
                "ttfb_s": {"p50": 1.0},
            },
            "by_label": {
                label: {"audio_s": {"p50": seconds}}
                for label, seconds in labels.items()
            },
            "roundtrip_asr": {"cer": 0.003, "semantic": True, "source": "fixture", "n": 3},
        }
    }


def _tts_meas(scale=1.0, *, supply=1.8, first_audio=0.3, gap=1.5,
              clipping=0.0, labels=None, voice="zh_meet_m01"):
    labels = labels or ["opening", "answer", "advance", "time_check", "closing"]
    base = {"opening": 10.0, "answer": 7.0, "advance": 8.0,
            "time_check": 4.0, "closing": 6.0}
    rows = []
    for label in labels:
        audio_s = base.get(label, 5.0) * scale
        row = {"label": label, "rep": 0, "audio_s": round(audio_s, 4),
               "clipping_ratio": clipping}
        rows.append(row)
    return {
        "request": {"voice": voice},
        "aggregate": {
            "first_audio_s": {"p50": first_audio},
            "prebuffer_ready_s": {"p50": 4.0},
            "supply_ratio": {"p50": supply},
            "max_chunk_gap_s": {"p90": gap},
            "audio_s": {"p50": 7.0 * scale},
        },
        "per_call": rows,
    }


def _good_roundtrip(semantic=0.005):
    return {"cer": 0.01, "cer_semantic": semantic, "n": 3, "per_rep": []}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_signoff(tmp: Path, *, tamper_hash=False, candidate_profile="matcha_zh_baker",
                   baseline_profile="prod_qwen", approved_at="2026-12-04T12:00:00+08:00",
                   notes="Product owner approved the voice change after blind A/B listening.",
                   same_audio=False):
    baseline_wav = tmp / "baseline.wav"
    candidate_wav = tmp / "candidate.wav"
    baseline_wav.write_bytes(gate.bench.wav_bytes(
        np.full(1600, 0.10, dtype=np.float32), 16000))
    candidate_wav.write_bytes(gate.bench.wav_bytes(
        np.full(1600, 0.10 if same_audio else 0.20, dtype=np.float32), 16000))
    candidate_hash = _sha256(candidate_wav)
    if tamper_hash:
        candidate_hash = "0" * 64
    signoff = {
        "approved_by": "product-owner@kunyu",
        "approved_at": approved_at,
        "baseline": {"profile": baseline_profile, "audio": baseline_wav.name},
        "candidate": {"profile": candidate_profile, "audio": candidate_wav.name},
        "audio_hashes": {
            baseline_wav.name: _sha256(baseline_wav),
            candidate_wav.name: candidate_hash,
        },
        "notes": notes,
    }
    path = tmp / "voice_ab_signoff.json"
    path.write_text(json.dumps(signoff, ensure_ascii=False), encoding="utf-8")
    return path, signoff


def _check(checks, cid):
    for check in checks:
        if check["id"] == cid:
            return check
    raise AssertionError(f"missing check {cid}; got {[c['id'] for c in checks]}")


def _statuses(checks):
    return {c["id"]: c["status"] for c in checks}


# ── threshold parsing / fail-closed audit ────────────────────────


class ThresholdParsingTests(unittest.TestCase):
    def test_fraction_and_percent_parsing(self):
        self.assertEqual(gate.parse_fraction_limit(0.15), 0.15)
        self.assertEqual(gate.parse_fraction_limit(15), 0.15)
        self.assertEqual(gate.parse_fraction_limit(1), 0.01)  # 1 means 1%, not 100%
        self.assertEqual(gate.parse_fraction_limit(0), 0.0)
        self.assertIsNone(gate.parse_fraction_limit(None))
        self.assertIsNone(gate.parse_fraction_limit("bogus"))
        self.assertIsNone(gate.parse_fraction_limit(-0.1))
        self.assertIsNone(gate.parse_fraction_limit(float("nan")))
        self.assertEqual(gate.parse_percent_fraction(1.0), 0.01)
        self.assertIsNone(gate.parse_percent_fraction(None))
        self.assertIsNone(gate.parse_percent_fraction(float("inf")))

    def test_none_measured_or_threshold_fails(self):
        self.assertEqual(gate._compare(None, 0.1, "<="), "FAIL")
        self.assertEqual(gate._compare(0.1, None, "<="), "FAIL")
        self.assertEqual(gate._compare(0.1, 0.2, "<="), "PASS")

    def test_warn_is_not_masked_by_pass(self):
        checks = [
            {"component": "tts", "status": "PASS"},
            {"component": "tts", "status": "WARN"},
        ]
        self.assertEqual(gate._component_status(checks, "tts"), "WARN")

    def test_zero_test_unittest_process_is_not_a_pass(self):
        self.assertEqual(
            gate._classify_unit_result(0, "Ran 0 tests in 0.001s\n\nOK", 0)[0], "FAIL")
        self.assertEqual(
            gate._classify_unit_result(0, "Ran 1 test in 0.001s\n\nOK", 1)[0], "PASS")
        self.assertEqual(
            gate._classify_unit_result(0, "something weird", None)[0], "FAIL")
        self.assertEqual(
            gate._classify_unit_result(
                1, "unittest.loader._FailedTest: ModuleNotFoundError: no module", 0)[0],
            "SKIP")

    def test_repository_import_error_fails_but_optional_dependency_skips(self):
        repo_cases = [
            "unittest.loader._FailedTest: ModuleNotFoundError: No module named 'host.brain'",
            'unittest.loader._FailedTest: ImportError: cannot import name \'x\' from \'host.brain\'',
            "unittest.loader._FailedTest: ImportError: cannot import name 'x' from "
            "partially initialized module 'tests.test_release_agent' "
            "(most likely due to a circular import)",
            "ERROR: test_x (unittest.loader._FailedTest.test_x)\n"
            "ModuleNotFoundError: No module named 'tests.missing_mod'\n",
        ]
        for output in repo_cases:
            with self.subTest(output=output):
                self.assertEqual(
                    gate._classify_unit_result(1, output, 0),
                    ("FAIL", "repository import failed"))
        optional_cases = [
            "unittest.loader._FailedTest: ModuleNotFoundError: No module named 'playwright'",
            "unittest.loader._FailedTest: ImportError: cannot import name 'x' from 'av'",
            "ERROR: test_x (unittest.loader._FailedTest.test_x)\n"
            "File \"/repo/host/brain.py\", line 1, in <module>\n"
            "    from host.brain import helper\n"
            "ModuleNotFoundError: No module named 'some_optional_pkg'\n",
        ]
        for output in optional_cases:
            with self.subTest(output=output):
                self.assertEqual(
                    gate._classify_unit_result(1, output, 0),
                    ("SKIP", "missing dependency or service"))

    def test_missing_test_module_is_fail_not_skip(self):
        result = gate.run_unit_tests(["tests.optimization.does_not_exist"])
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["tests"][0]["status"], "FAIL")
        self.assertEqual(result["tests"][0]["reason"], "module file not found")

    def test_targets_reject_non_finite(self):
        attrs = {name: None for name in (
            "target_final_audio", "target_opening_audio", "target_tts_first_audio",
            "target_tts_prebuffer", "target_render_latency", "target_asr_latency")}
        for raw in ("inf", "nan", "-inf"):
            ns = argparse.Namespace(target=[f"final_audio={raw}"], **attrs)
            with self.assertRaises(ValueError):
                gate.parse_targets(ns)
        ns = argparse.Namespace(target=[], target_final_audio=float("inf"), **{
            k: v for k, v in attrs.items() if k != "target_final_audio"})
        with self.assertRaises(ValueError):
            gate.parse_targets(ns)
        ns = argparse.Namespace(target=["final_audio=3.0"], **attrs)
        self.assertEqual(gate.parse_targets(ns)["final_audio"], 3.0)


# ── existing TTS duration behaviour ──────────────────────────────


class TtsDurationTests(unittest.TestCase):
    def _duration_check(self, scale, threshold=0.15):
        baseline = _tts_baseline()
        meas = _tts_meas(scale=scale)
        checks = gate.evaluate_tts(
            meas, baseline, {}, roundtrip=_good_roundtrip(),
            thresholds={"tts": {"duration_delta_pct_max": threshold}})
        return _check(checks, "tts.duration")

    def test_13_percent_is_warn(self):
        self.assertEqual(self._duration_check(1.13)["status"], "WARN")

    def test_16_percent_is_fail(self):
        self.assertEqual(self._duration_check(1.16)["status"], "FAIL")

    def test_percent_and_fraction_forms_agree(self):
        self.assertEqual(self._duration_check(1.10, threshold=15),
                         self._duration_check(1.10, threshold=0.15))

    def test_configured_stricter_limit_shrinks_green_band(self):
        # 3% is green for the default 5% band, but not for a configured 1%.
        self.assertEqual(self._duration_check(1.03, threshold=1)["status"], "FAIL")

    def test_missing_duration_evidence_fails_not_skips(self):
        baseline = _tts_baseline(labels={})
        checks = gate.evaluate_tts(
            _tts_meas(), baseline, {}, roundtrip=_good_roundtrip(),
            thresholds={"tts": {"duration_delta_pct_max": 0.15}})
        self.assertEqual(_check(checks, "tts.duration")["status"], "FAIL")

    def test_none_duration_threshold_fails_closed(self):
        check = self._duration_check(1.0, threshold=None)
        self.assertEqual(check["status"], "FAIL")
        self.assertIsNone(check["threshold"])


class TtsVoiceAwarenessTests(unittest.TestCase):
    """tts.duration only judges PASS/FAIL when both sides used the same voice."""

    def _duration(self, *, current, baseline_voice, scale=1.0):
        baseline = _tts_baseline(voice=baseline_voice)
        if baseline_voice is None:
            baseline["tts"].pop("request", None)
            baseline["tts"].pop("voice", None)
        meas = _tts_meas(scale=scale, voice=current)
        checks = gate.evaluate_tts(
            meas, baseline, {}, roundtrip=_good_roundtrip(),
            thresholds={"tts": {"duration_delta_pct_max": 0.15}})
        return checks, _check(checks, "tts.duration")

    def test_same_voice_16_7_percent_still_fails(self):
        _, check = self._duration(
            current="zh_meet_m01", baseline_voice="zh_meet_m01", scale=1.167)
        self.assertEqual(check["status"], "FAIL")
        self.assertIn("voice_match=match", check["detail"])

    def test_same_voice_2_percent_passes(self):
        _, check = self._duration(
            current="zh_meet_m01", baseline_voice="zh_meet_m01", scale=1.02)
        self.assertEqual(check["status"], "PASS")

    def test_voice_mismatch_is_warn_with_rebuild_command(self):
        checks, check = self._duration(
            current="zh_spark_yanglan", baseline_voice="zh_meet_m01", scale=1.167)
        self.assertEqual(check["status"], "WARN")
        self.assertIn("baseline_voice=zh_meet_m01", check["detail"])
        self.assertIn("current_voice=zh_spark_yanglan", check["detail"])
        self.assertIn("重建命令", check["detail"])
        match_checks, _ = self._duration(
            current="zh_meet_m01", baseline_voice="zh_meet_m01", scale=1.167)
        self.assertEqual(
            [c["status"] for c in checks if c["id"] != "tts.duration"],
            [c["status"] for c in match_checks if c["id"] != "tts.duration"])

    def test_missing_baseline_voice_is_unknown_warn(self):
        _, check = self._duration(
            current="zh_meet_m01", baseline_voice=None, scale=1.167)
        self.assertEqual(check["status"], "WARN")
        self.assertIn("voice_match=unknown", check["detail"])

    def test_real_baseline_voice_is_m01(self):
        baseline = gate._load_json(
            gate.ROOT / "tests/baseline/20261208_t16_30fps/tts.json")
        voice = gate.tts_voice_status(
            baseline, {"tts": baseline}, programme="")
        self.assertEqual(voice["baseline_voice"], "zh_meet_m01")
        self.assertEqual(voice["current_voice"], "zh_meet_m01")
        self.assertEqual(voice["voice_match"], "match")

    def test_sidecar_meta_wins_over_tts_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "meta.json").write_text(
                json.dumps({"voice": "zh_spark_yanglan"}), encoding="utf-8")
            baseline = _tts_baseline(voice="zh_meet_m01")
            voice = gate.tts_voice_status(
                _tts_meas(), baseline, baseline_dir=Path(tmp), programme="")
            self.assertEqual(voice["baseline_voice"], "zh_spark_yanglan")
            self.assertIn("meta.json", voice["baseline_voice_source"])
            self.assertEqual(voice["voice_match"], "mismatch")

    def test_recording_writes_voice_sidecar(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = gate.bench.write_baseline_meta(Path(tmp), "zh_meet_m01")
            self.assertEqual(meta["voice"], "zh_meet_m01")
            written = json.loads(
                (Path(tmp) / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(written["voice"], "zh_meet_m01")

    def test_gate_md_reports_voice_fields(self):
        checks, _ = self._duration(
            current="zh_spark_yanglan", baseline_voice="zh_meet_m01", scale=1.167)
        voice = gate.tts_voice_status(
            _tts_meas(scale=1.167, voice="zh_spark_yanglan"),
            _tts_baseline(voice="zh_meet_m01"), programme="")
        doc = {
            "run": "fixture", "status": "WARN", "generated_at": "fixture",
            "baseline": {"path": "tests/baseline/fixture", "version": "fixture"},
            "components": ["tts"], "reps": {}, "targets": {},
            "tts_profile": gate.BASELINE_TTS_PROFILE,
            "checks": checks, "component_status": {"tts": "WARN"},
            "evidence": {"media_dir": "fixture"}, "tts_voice": voice,
            "outputs": {"json": "fixture.json", "md": "fixture.GATE.md"},
        }
        md = gate.render_gate_md(doc)
        for token in ("current_voice", "baseline_voice", "voice_match",
                      "zh_spark_yanglan", "zh_meet_m01", "重建命令"):
            self.assertIn(token, md)


# ── other silent-pass audit fixes ────────────────────────────────


class AuditRegressionTests(unittest.TestCase):
    def test_render_none_thresholds_fail_without_crashing(self):
        baseline = {"render": {"aggregate": {"latency_s": {"p50": 1.0}},
                               "per_call": [{"fps": 25.0}]}}
        meas = {"aggregate": {"latency_s": {"p50": 1.0}},
                "per_call": [{"fps": 25.0, "video_s": 4.0,
                              "input_audio_s": 4.0, "frames": 100}]}
        checks = gate.evaluate_render(
            meas, baseline, {}, thresholds={"video": {
                "duration_tolerance_s": None, "fps_tolerance": None}})
        self.assertEqual(_check(checks, "render.fps_tolerance")["status"], "FAIL")
        self.assertEqual(_check(checks, "render.duration")["status"], "FAIL")

    def test_missing_paired_video_evidence_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            from unittest import mock
            with mock.patch.object(gate, "QUALITY_DIR", Path(tmp)):
                checks = gate.evaluate_video_quality_evidence({})
        self.assertEqual(_check(checks, "quality.video_pairs")["status"], "FAIL")

    def test_llm_missing_keyword_label_fails(self):
        baseline = {"llm": {
            "aggregate": {"ttft_s": {"p50": 0.2}, "total_s": {"p50": 0.5}},
            "per_call": [
                {"label": "agenda", "text": "议程"},
                {"label": "citation", "text": "周三"},
                {"label": "risk", "text": "风险"},
            ],
            "minutes_json_baseline": {
                "n": 2, "json_valid_rate": 1.0, "schema_valid_rate": 1.0,
                "keyword_rate": 1.0, "owner_rate": 1.0, "due_rate": 1.0,
                "source": "fixture",
            },
        }}
        meas = {"aggregate": {"ttft_s": {"p50": 0.2}, "total_s": {"p50": 0.5}},
                "per_call": [{"label": "citation", "text": "周三"},
                             {"label": "risk", "text": "风险"}]}
        probe = {"reps": 2, "json_validity": 1.0, "schema_validity": 1.0,
                 "keyword_rate": 1.0, "owner_rate": 1.0, "due_rate": 1.0,
                 "finish_reasons": ["stop", "stop"], "length_count": 0}
        checks = gate.evaluate_llm(meas, baseline, probe, {})
        self.assertEqual(_check(checks, "llm.keywords.agenda")["status"], "FAIL")

    def test_llm_missing_finish_reason_fails(self):
        baseline = {"llm": {
            "aggregate": {"ttft_s": {"p50": 0.2}, "total_s": {"p50": 0.5}},
            "per_call": [
                {"label": "agenda", "text": "议程"},
                {"label": "citation", "text": "周三"},
                {"label": "risk", "text": "风险"},
            ],
            "minutes_json_baseline": {
                "n": 2, "json_valid_rate": 1.0, "schema_valid_rate": 1.0,
                "keyword_rate": 1.0, "owner_rate": 1.0, "due_rate": 1.0,
                "source": "fixture",
            },
        }}
        meas = {"aggregate": {"ttft_s": {"p50": 0.2}, "total_s": {"p50": 0.5}},
                "per_call": [{"label": "agenda", "text": "议程"},
                             {"label": "citation", "text": "周三"},
                             {"label": "risk", "text": "风险"}]}
        probe = {"reps": 2, "json_validity": 1.0, "schema_validity": 1.0,
                 "keyword_rate": 1.0, "owner_rate": 1.0, "due_rate": 1.0,
                 "finish_reasons": [], "length_count": 0}
        checks = gate.evaluate_llm(meas, baseline, probe, {})
        self.assertEqual(_check(checks, "llm.finish_reason")["status"], "FAIL")


# ── voice-change A/B mode ────────────────────────────────────────


class VoiceChangeTests(unittest.TestCase):
    def test_profile_resolution(self):
        self.assertEqual(gate.resolve_tts_profile(None, False), "prod_qwen")
        self.assertEqual(gate.resolve_tts_profile(None, True), "matcha_zh_baker")
        self.assertEqual(
            gate.resolve_tts_profile("matcha_zh_baker", True), "matcha_zh_baker")
        with self.assertRaises(ValueError):
            gate.resolve_tts_profile("prod_qwen", True)

    def test_missing_signoff_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            signoff_path = Path(tmp) / "absent.json"
            checks = gate.evaluate_voice_change(
                _tts_meas(), _tts_baseline(), _good_roundtrip(),
                gate.load_quality_thresholds(), signoff_path=signoff_path,
                media_dir=Path(tmp))
        statuses = _statuses(checks)
        self.assertEqual(statuses["tts.voice_ab_signoff"], "FAIL")
        self.assertEqual(statuses["tts.old_voice_similarity"], "SKIP")
        self.assertIn("NOT waived", _check(checks, "tts.old_voice_similarity")["detail"])
        # Hard intelligibility checks still run and pass on the fixture.
        for cid in ("tts.vc_semantic_cer", "tts.vc_duration", "tts.vc_supply_ratio",
                    "tts.vc_ttfb", "tts.vc_max_gap_p90", "tts.vc_clipping"):
            self.assertEqual(statuses[cid], "PASS", cid)

    def test_hash_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _ = _write_signoff(Path(tmp), tamper_hash=True)
            signoff = gate.validate_voice_ab_signoff(path)
            self.assertFalse(signoff["valid"])
            self.assertTrue(any("sha256 mismatch" in e for e in signoff["errors"]),
                            signoff["errors"])

    def test_same_baseline_and_candidate_audio_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _ = _write_signoff(Path(tmp), same_audio=True)
            signoff = gate.validate_voice_ab_signoff(path)
            self.assertFalse(signoff["valid"])
            self.assertTrue(any("same file" in e for e in signoff["errors"]),
                            signoff["errors"])

    def test_signoff_profile_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _ = _write_signoff(Path(tmp), candidate_profile="prod_qwen")
            signoff = gate.validate_voice_ab_signoff(path)
            self.assertFalse(signoff["valid"])
            self.assertTrue(any("candidate.profile" in e for e in signoff["errors"]),
                            signoff["errors"])

    def test_valid_synthetic_signoff_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _ = _write_signoff(Path(tmp))
            checks = gate.evaluate_voice_change(
                _tts_meas(), _tts_baseline(), _good_roundtrip(),
                gate.load_quality_thresholds(), signoff_path=path,
                media_dir=Path(tmp))
        statuses = _statuses(checks)
        self.assertEqual(statuses["tts.voice_ab_signoff"], "PASS")
        self.assertEqual(statuses["tts.old_voice_similarity"], "SKIP")
        self.assertIn("WAIVED", _check(checks, "tts.old_voice_similarity")["detail"])
        self.assertEqual(statuses["tts.voice_ab_thresholds"], "PASS")
        self.assertNotIn("FAIL", statuses.values())
        # Embeddings are not produced by the current bench: explicit SKIP, visible.
        self.assertEqual(statuses["tts.vc_speaker_consistency"], "SKIP")

    def test_voice_change_duration_percent_and_fraction_agree(self):
        frac_limits, frac_errors = gate._voice_change_limits(
            {"voice_change": {"duration_delta_pct_max": 0.15}})
        pct_limits, pct_errors = gate._voice_change_limits(
            {"voice_change": {"duration_delta_pct_max": 15}})
        self.assertEqual(frac_limits["duration_delta_pct_max"], 0.15)
        self.assertEqual(pct_limits["duration_delta_pct_max"], 0.15)
        self.assertEqual(frac_errors, [])
        self.assertEqual(pct_errors, [])
        # 1 is ambiguous in JSON; the gate reads it as 1% (fail-closed).
        one_limits, one_errors = gate._voice_change_limits(
            {"voice_change": {"duration_delta_pct_max": 1}})
        self.assertEqual(one_limits["duration_delta_pct_max"], 0.01)
        self.assertEqual(one_errors, [])

    def test_lookalike_thresholds_are_refused(self):
        thresholds = {"voice_change": {
            "semantic_cer_max": 0.05,
            "duration_delta_pct_max": 50,
            "supply_ratio_min": 0.5,
            "ttfb_s_max": 2.0,
        }}
        with tempfile.TemporaryDirectory() as tmp:
            path, _ = _write_signoff(Path(tmp))
            checks = gate.evaluate_voice_change(
                _tts_meas(), _tts_baseline(), _good_roundtrip(),
                thresholds, signoff_path=path, media_dir=Path(tmp))
        check = _check(checks, "tts.voice_ab_thresholds")
        self.assertEqual(check["status"], "FAIL")
        self.assertIn("looser than the hard", check["detail"])

    def test_speaker_consistency_pass_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _ = _write_signoff(Path(tmp))
            meas = _tts_meas()
            meas["speaker_consistency"] = {"min": 0.85, "source": "fixture"}
            checks = gate.evaluate_voice_change(
                meas, _tts_baseline(), _good_roundtrip(),
                gate.load_quality_thresholds(), signoff_path=path, media_dir=Path(tmp))
            self.assertEqual(_check(checks, "tts.vc_speaker_consistency")["status"], "PASS")
            meas["speaker_consistency"] = {"min": 0.70, "source": "fixture"}
            checks = gate.evaluate_voice_change(
                meas, _tts_baseline(), _good_roundtrip(),
                gate.load_quality_thresholds(), signoff_path=path, media_dir=Path(tmp))
            self.assertEqual(_check(checks, "tts.vc_speaker_consistency")["status"], "FAIL")
            # Supplied-but-unusable embeddings must fail, not silently skip.
            meas["speaker_consistency"] = {"min": "n/a", "source": "fixture"}
            checks = gate.evaluate_voice_change(
                meas, _tts_baseline(), _good_roundtrip(),
                gate.load_quality_thresholds(), signoff_path=path, media_dir=Path(tmp))
            self.assertEqual(_check(checks, "tts.vc_speaker_consistency")["status"], "FAIL")

    def test_missing_hard_metrics_fail_not_skip(self):
        meas = {"aggregate": {"first_audio_s": {"p50": 0.3}},
                "per_call": [{"label": "opening", "audio_s": 10.2}]}
        with tempfile.TemporaryDirectory() as tmp:
            path, _ = _write_signoff(Path(tmp))
            checks = gate.evaluate_voice_change(
                meas, _tts_baseline(), None,
                gate.load_quality_thresholds(), signoff_path=path, media_dir=Path(tmp))
        statuses = _statuses(checks)
        self.assertEqual(statuses["tts.vc_semantic_cer"], "FAIL")
        self.assertEqual(statuses["tts.vc_supply_ratio"], "FAIL")
        self.assertEqual(statuses["tts.vc_clipping"], "FAIL")
        self.assertNotEqual(statuses["tts.vc_max_gap_p90"], "PASS")

    def test_prod_qwen_baseline_still_passes(self):
        baseline = gate._load_json(
            gate.ROOT / "tests/baseline/20261204_full_clean/tts.json")
        prod = gate._load_json(gate.QUALITY_TTS_PROD_FILE)
        sem = gate._dig(prod, "aggregate", "cer_semantic_mean")
        baseline["roundtrip_asr"] = {
            "cer": round(float(sem), 3), "semantic": True,
            "source": "optimization/quality/results/tts_bench_prod.json", "n": 3,
        }
        wrapped = {"tts": baseline}
        roundtrip = gate._baseline_roundtrip(wrapped)
        checks = gate.evaluate_tts(
            baseline, wrapped, {}, roundtrip=roundtrip,
            thresholds=gate.load_quality_thresholds())
        self.assertNotIn("FAIL", _statuses(checks))
        self.assertNotIn("tts.voice_ab_signoff", _statuses(checks))


class E2ECacheHitTimingTests(unittest.TestCase):
    """E2E-A has no OmniTTS events; the gate must still measure the receiver."""

    def _baseline(self):
        return {
            "e2e": {
                "source_frames": 1665,
                "transcript_count": 15,
                "host_actions": [{"kind": k} for k in gate.E2E_REQUIRED_ACTIONS],
                "asr": {"cer": 0.0368},
                "host_speech": {"final_to_audio_s": {"p50": 5.0}},
            }
        }

    def _measurement(self, *, live=False):
        speech = {"per_line": [], "final_to_audio_s": {"n": 0}}
        if live:
            speech = {
                "per_line": [{"kind": "answer", "final_to_audio_s": 2.158}],
                "final_to_audio_s": {"n": 1, "p50": 2.158},
            }
        return {
            "transcript_count": 15,
            "host_actions": [{"kind": k} for k in gate.E2E_REQUIRED_ACTIONS],
            "asr": {"cer": 0.0},
            "host_speech": speech,
            "host_audio": {
                "opening_first_audio": {"first_audio_s": 0.228},
                "first_audio_after_action_s": {"p50": 0.185},
            },
        }

    def test_all_cache_uses_receiver_action_audio(self):
        checks = gate.evaluate_e2e(
            self._measurement(), self._baseline(), None,
            {"final_audio": 0.5, "opening_audio": 0.5},
            allow_missing_evidence=True,
        )
        final = _check(checks, "e2e.final_to_audio_p50")
        opening = _check(checks, "e2e.opening_audio")
        self.assertEqual(final["measured"], 0.185)
        self.assertEqual(final["status"], "PASS")
        self.assertIn("all-cache", final["detail"])
        self.assertEqual(opening["measured"], 0.228)
        self.assertEqual(opening["status"], "PASS")
        self.assertEqual(_check(checks, "e2e.live_final_to_audio")["status"], "SKIP")

    def test_live_miss_still_uses_host_speech(self):
        checks = gate.evaluate_e2e(
            self._measurement(live=True), self._baseline(), None,
            {"final_audio": 3.2, "opening_audio": 0.5},
            allow_missing_evidence=True,
        )
        final = _check(checks, "e2e.final_to_audio_p50")
        live = _check(checks, "e2e.live_final_to_audio")
        self.assertEqual(final["measured"], 2.158)
        self.assertEqual(live["measured"], 2.158)
        self.assertEqual(live["status"], "PASS")


class E2EEvidenceClockTests(unittest.TestCase):
    """e2e 证据的时区与故障注入日志不能污染门禁。"""

    def test_app_log_shanghai_time_is_normalised_to_utc(self):
        from zoneinfo import ZoneInfo
        from unittest.mock import patch
        from scripts import bench_baseline as bench
        line = ("2026-12-08 15:08:48,069 - utils.logger - INFO - "
                "[HOST] runner stopped\n")
        with patch.object(bench, "_LOG_TZ", ZoneInfo("Asia/Shanghai")):
            events = bench.parse_server_log(line)
        # 15:08:48 Shanghai == 07:08:48 UTC
        self.assertAlmostEqual(events[0]["t"], 1796713728.069, places=3)

    def test_fault_injection_errors_are_not_counted(self):
        self.assertTrue(gate._is_injected_test_error(
            "2026-12-08 07:11:19,932 - utils.logger - ERROR - "
            "OmniTTS 服务不可达 http://invalid: offline"))
        self.assertTrue(gate._is_injected_test_error(
            "sensetime tts stream error: partial stream"))
        self.assertFalse(gate._is_injected_test_error(
            "OmniTTS 服务不可达 http://127.0.0.1:8002"))

    def test_iso_8601_app_log_feeds_the_feeder_line(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        from scripts import bench_baseline as bench
        line = ("2026-12-14T17:33:03.261+00:00 INFO utils.logger: "
                "WAV feeder completed: /tmp/a.wav (1665 frames)\n")
        with patch.object(bench, "_LOG_TZ", timezone(timedelta(hours=8))):
            events = bench.parse_server_log(line)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["level"], "INFO")
        self.assertIn("WAV feeder completed", events[0]["msg"])
        expected = datetime(2026, 12, 14, 17, 33, 3, 261000, tzinfo=timezone.utc)
        self.assertAlmostEqual(events[0]["t"], expected.timestamp(), places=3)


if __name__ == "__main__":
    unittest.main()
