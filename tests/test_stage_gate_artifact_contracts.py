"""Adversarial samples mirroring metrics-emitter wire formats (never live)."""
import unittest
from pathlib import Path
import sys

# The original smoke fixture intentionally stays unchanged.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_stage_acceptance_gate import bundle
from scripts import stage_acceptance_gate as agent


class ProducerContractTests(unittest.TestCase):
    def setUp(self):
        self.manifest, self.files = bundle()

    def check(self, key):
        result = agent.evaluate(self.manifest, lambda ref: self.files[ref["file"]])
        return {row["id"]: row["status"] for row in result["checks"]}[key]

    def test_real_av_telemetry_object_is_not_a_failing_verdict(self):
        report = self.files["av.json"]
        report["status"] = {"render_audio_only": False, "render_error": None}
        report["summary"] = dict(PASS=len(report["checks"]), FAIL=0, REVIEW=0, SKIP=0)
        self.assertEqual(self.check("av"), "PASS")
        report["checks"][0]["status"] = "FAIL"
        self.assertEqual(self.check("av"), "FAIL")

    def test_partially_skipped_curated_modules_do_not_certify_full_suite(self):
        self.files["units.json"]["unit_tests"]["tests"] = [
            dict(module="tests.test_show_state", rc=0, status="PASS", ran=31, skipped=0),
            dict(module="tests.test_stage_panic_audio_order", rc=0, status="SKIP", ran=0, skipped=0)]
        self.assertEqual(self.check("units"), "REVIEW")

    def test_missing_required_modules_cannot_be_self_approved(self):
        rows = self.files["units.json"]["unit_tests"]["tests"]
        rows[:] = [r for r in rows if r["module"] != "tests.test_stage_panic_audio_order"]
        self.assertEqual(self.check("units"), "REVIEW")

    def test_e2e_host_action_has_no_matching_receiver_row(self):
        e = self.files["cache-miss.json"]["measurements"]["e2e"]
        e["host_actions"] = [dict(kind=x) for x in ("opening","answer","advance","closing")]
        pcm = e["pcm_audio"]
        pcm["per_action"] = [dict(kind="answer", final_to_audio_s=.25)]
        self.assertEqual(self.check("cache-miss"), "REVIEW")

    def test_same_baseline_build_is_required_for_both_latency_strata(self):
        self.manifest["latency"]["cache_miss"]["baseline"]["candidate_sha"] = "c"*40
        self.assertNotEqual(self.check("latency.cache_miss"), "PASS")
