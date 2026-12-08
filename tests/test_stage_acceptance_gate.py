import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import stage_acceptance_gate as gate

CANDIDATE = "a" * 40
ORIGINAL = "b" * 40
DIGEST = "0" * 64


def bundle():
    setup = dict(capture_profile="rehearsal-case-1", workload_sha256=DIGEST, video="T16/30fps",
                 audio="external speakers", browser="Chromium", environment="isolated")
    reports, files = {}, {}
    for key, checks in gate.STAGES.items():
        reports[key] = dict(file=key + ".json", candidate_sha=CANDIDATE, capture_profile=setup["capture_profile"])
        files[key + ".json"] = dict(schema="kunyu.optimization_gate.v1", checks=[dict(id=k, status=v) for k, v in checks.items()], status="PASS")
    files["av.json"]["checks"].append(dict(name="browser.rvfc_gap_p99", status="PASS"))
    av = files["av.json"]
    av.pop("schema")
    av.update(status={"render_error": None, "render_audio_only": False},
              summary={"PASS": len(av["checks"]), "FAIL": 0, "REVIEW": 0, "SKIP": 0})
    files["units.json"]["unit_tests"] = dict(status="PASS", tests=[
        dict(module=m, rc=0, status="PASS", ran=1, skipped=0) for m in gate.REQUIRED_MODULES])
    files["components.json"]["component_status"] = dict.fromkeys(("asr", "tts", "llm", "render"), "PASS")
    for key in ("cache-hit", "cache-miss"):
        files[key + ".json"]["measurements"] = {"e2e": {
            "host_actions": [dict(kind=k) for k in ("opening", "answer", "advance", "closing")],
            "pcm_audio": {"clock": "receiver_monotonic_ns", "opening_from_feed_s": {"first_audio_s": 0.1},
                          "per_action": [dict(kind=k, final_to_audio_s=0.2) for k in ("answer", "advance")]}}}
    m = dict(schema=gate.SCHEMA, candidate_sha=CANDIDATE, setup=setup, reports=reports)
    m["venue"] = dict(source="projector_speaker_recording", candidate_sha=CANDIDATE,
                      profile=setup["capture_profile"], reviewer="test reviewer",
                      scenarios={k: dict(status="PASS", recording_sha256=DIGEST, timecode="00:10")
                                 for k in gate.VENUE})
    m["latency"] = {}
    for k in gate.LATENCY:
        m["latency"][k] = {which: dict(candidate_sha=sha, setup=copy.deepcopy(setup),
                                     origin=gate.ORIGIN[k], source="audible_receiver",
                                     recording_sha256=DIGEST,
                                     attempts=[dict(id=str(i), seconds=n) for i in range(100)])
                           for which, sha, n in (("baseline", ORIGINAL, 0.4), ("candidate", CANDIDATE, 0.2))}
    return m, files


class StageAcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.m, self.f = bundle()

    def run_gate(self):
        r = gate.evaluate(self.m, lambda ref: self.f[ref["file"]])
        return r["status"], {c["id"]: c for c in r["checks"]}

    def test_complete_positive_control(self):
        s, c = self.run_gate()
        self.assertEqual(s, "PASS")
        self.assertEqual(c["latency.cache_miss"]["p99_limit_s"], 0.2)
        self.assertEqual(c["latency.cache_hit"]["attempts"], 100)

    def test_no_venue_recording_is_review_even_with_green_browser(self):
        self.m["venue"]["source"] = "browser_only"
        self.assertEqual(self.run_gate()[1]["venue.cold_open"]["status"], "REVIEW")

    def test_same_build_required_for_artifacts_and_paired_sample_ids(self):
        self.m["reports"]["av"]["candidate_sha"] = ORIGINAL
        self.m["latency"]["cache_hit"]["baseline"]["attempts"][0]["id"] = "different"
        s, c = self.run_gate()
        self.assertEqual(s, "REVIEW")
        self.assertEqual(c["av"]["status"], "REVIEW")
        self.assertEqual(c["latency.cache_hit"]["status"], "REVIEW")

    def test_units_invalid_shape_returns_review(self):
        self.f["units.json"]["unit_tests"] = "PASS"
        self.assertEqual(self.run_gate()[1]["units"]["status"], "REVIEW")

    def test_audio_frozen_fail_has_priority_over_missing_other_evidence(self):
        self.m.pop("venue")
        self.f["av.json"]["checks"].append(dict(id="new.failure", status="FAIL"))
        self.assertEqual(self.run_gate()[0], "FAIL")

    def test_legacy_green_without_prose_or_video_gap_evidence_is_review(self):
        self.f["av.json"]["checks"] = [x for x in self.f["av.json"]["checks"] if
                                     (x.get("id") or x.get("name")) not in
                                     ("av.prose_mouth_activity", "browser.rvfc_gap_p99")]
        self.assertEqual(self.run_gate()[1]["av"]["status"], "REVIEW")

    def test_missing_and_negative_onsets_are_not_discarded(self):
        for n in (None, -7.7, True, float("nan")):
            with self.subTest(n=n):
                self.m["latency"]["cache_hit"]["candidate"]["attempts"][-1]["seconds"] = n
                _, c = self.run_gate()
                self.assertEqual(c["latency.cache_hit"]["status"], "FAIL")
                self.assertEqual(c["latency.cache_hit"]["measured"], 99)

    def test_short_sample_does_not_get_p99(self):
        self.m["latency"]["cache_miss"]["candidate"]["attempts"].pop()
        c = self.run_gate()[1]["latency.cache_miss"]
        self.assertEqual(c["status"], "REVIEW")
        self.assertNotIn("p99_s", c)

    def test_tail_regression_fails_with_green_p50(self):
        self.m["latency"]["cache_miss"]["candidate"]["attempts"][-1]["seconds"] = 0.25
        self.m["latency"]["cache_miss"]["candidate"]["attempts"][-2]["seconds"] = 0.25
        c = self.run_gate()[1]["latency.cache_miss"]
        self.assertEqual((c["status"], c["p50_s"], c["p99_s"]), ("FAIL", 0.2, 0.25))

    def test_cache_skip_not_allowed_for_cache_miss_or_wrong_clock(self):
        self.f["cache-hit.json"]["measurements"]["e2e"]["pcm_audio"]["clock"] = "sender"
        row = next(x for x in self.f["cache-miss.json"]["checks"] if x["id"] == "e2e.live_final_to_audio")
        row["status"] = "SKIP"
        c = self.run_gate()[1]
        self.assertEqual((c["cache-hit"]["status"], c["cache-miss"]["status"]), ("REVIEW", "REVIEW"))

    def test_green_e2e_summary_cannot_hide_missing_pcm_response(self):
        pcm = self.f["cache-hit.json"]["measurements"]["e2e"]["pcm_audio"]
        pcm["per_action"].append({"final_to_audio_s": None})
        self.assertEqual(self.run_gate()[1]["cache-hit"]["status"], "FAIL")

    def test_component_warn_is_not_pass(self):
        self.f["components.json"]["component_status"]["tts"] = "WARN"
        self.assertEqual(self.run_gate()[1]["components"]["status"], "REVIEW")

    def test_cli_exit_and_hash_mismatch(self):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            for k, ref in self.m["reports"].items():
                raw = json.dumps(self.f[ref["file"]]).encode()
                (root / ref["file"]).write_bytes(raw)
                ref["sha256"] = hashlib.sha256(raw).hexdigest()
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(self.m))
            def run():
                return subprocess.run([sys.executable, gate.__file__, str(manifest)], capture_output=True, text=True)
            self.assertEqual(run().returncode, 0)
            (root / "av.json").write_text("{}")
            self.assertEqual(run().returncode, 3)
            (root / "av.json").write_text("bad")
            self.assertEqual(run().returncode, 3)


if __name__ == "__main__":
    unittest.main()
