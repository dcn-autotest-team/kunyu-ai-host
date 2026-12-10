"""Unit tests for the Show Control Plane V1 gate tool.

These tests only exercise the gate's pure parsers/threshold logic.  They do
not spawn Playwright, aiohttp servers or any backend process, so they can run
even while server/show_routes.py is still being written by another owner.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.tools import show_control_gate as gate


def _check(name="x", status="PASS", detail="ok", metrics=None):
    return {"name": name, "status": status, "detail": detail, "metrics": metrics or {}}


class ProgrammeContractTest(unittest.TestCase):
    def test_missing_programme_selector_fails_even_if_js_references_it(self):
        html = gate.CONSOLE_HTML.read_text(encoding="utf-8")
        with TemporaryDirectory() as tmp:
            console = Path(tmp) / "console-legacy.html"
            for selector in ("programmeAvatar", "programmeVoice"):
                with self.subTest(selector=selector), patch.object(gate, "CONSOLE_HTML", console):
                    console.write_text(html.replace(f'id="{selector}"', ""), encoding="utf-8")
                    report = gate.Report()
                    gate.check_console_static_contract(report)
                    self.assertEqual(report.checks[0]["status"], "FAIL")
                    self.assertIn(selector, report.checks[0]["detail"])


class PercentileTest(unittest.TestCase):
    def test_nearest_rank(self):
        values = list(range(1, 101))
        self.assertEqual(gate.nearest_rank_percentile(values, 50), 50)
        self.assertEqual(gate.nearest_rank_percentile(values, 95), 95)
        self.assertEqual(gate.nearest_rank_percentile(values, 100), 100)
        self.assertEqual(gate.nearest_rank_percentile(values, 1), 1)

    def test_empty_and_rounding(self):
        self.assertIsNone(gate.nearest_rank_percentile([], 95))
        block = gate.percentile_block([1.23456, 2.34567, 3.45678])
        self.assertEqual(block["count"], 3)
        self.assertEqual(block["p50"], 2.346)
        self.assertEqual(block["p95"], 3.457)

    def test_non_numeric_ignored(self):
        self.assertEqual(gate.percentile_block([1, "bad", None, True, 3])["count"], 2)


class LatencyThresholdTest(unittest.TestCase):
    def test_pass(self):
        result = gate.evaluate_latency_thresholds(
            [5.0] * 100, [10.0] * 100)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["metrics"]["ack"]["p95"], 5.0)
        self.assertEqual(result["metrics"]["effect"]["p95"], 10.0)

    def test_ack_over_limit_fails(self):
        result = gate.evaluate_latency_thresholds(
            [300.0] * 100, [10.0] * 100)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("ack p95", result["detail"])

    def test_effect_over_limit_fails(self):
        result = gate.evaluate_latency_thresholds(
            [5.0] * 100, [1500.0] * 100)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("effect p95", result["detail"])

    def test_missing_samples(self):
        result = gate.evaluate_latency_thresholds([], [])
        self.assertEqual(result["status"], "SKIP")
        self.assertIn("no ack", result["detail"])

    def test_insufficient_samples_fail(self):
        result = gate.evaluate_latency_thresholds(
            [1.0] * 10, [1.0] * 10)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("only 10/100", result["detail"])

    def test_no_effect_samples_fail(self):
        result = gate.evaluate_latency_thresholds([1.0] * 100, [])
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("no stage effect_ms", result["detail"])


class UnittestParserTest(unittest.TestCase):
    def test_ok_output(self):
        text = """
.....
----------------------------------------------------------------------
Ran 5 tests in 0.002s

OK (skipped=1)
"""
        parsed = gate.parse_unittest_output(text)
        self.assertEqual(parsed["ran"], 5)
        self.assertEqual(parsed["skipped"], 1)
        self.assertTrue(parsed["ok"])

    def test_failed_output(self):
        text = """
FAIL: test_x (tests.test_show_state.ShowStateTest)
----------------------------------------------------------------------
Ran 3 tests in 0.001s

FAILED (failures=1, errors=0)
"""
        parsed = gate.parse_unittest_output(text)
        self.assertEqual(parsed["ran"], 3)
        self.assertEqual(parsed["failures"], 1)
        self.assertFalse(parsed["ok"])

    def test_zero_tests_is_not_pass(self):
        status, reason = gate.classify_unit_result(0, "Ran 0 tests in 0.000s\n\nOK\n", 0)
        self.assertEqual(status, "FAIL")
        self.assertIn("0 tests", reason)

    def test_missing_ran_count_fails(self):
        status, reason = gate.classify_unit_result(0, "OK\n", None)
        self.assertEqual(status, "FAIL")
        self.assertIn("Ran N", reason)

    def test_missing_dependency_is_skip(self):
        text = """
ERROR: test_x (unittest.loader._FailedTest.tests.test_show_routes)
----------------------------------------------------------------------
ModuleNotFoundError: No module named 'server.show_routes'
"""
        status, reason = gate.classify_unit_result(1, text)
        self.assertEqual(status, "SKIP")
        self.assertIn("dependency", reason)

    def test_real_failure_is_fail(self):
        text = "AssertionError: 1 != 2\n\nFAILED (failures=1)\n"
        status, reason = gate.classify_unit_result(1, text)
        self.assertEqual(status, "FAIL")
        self.assertIn("AssertionError", reason)


class LegacyModulePolicyTest(unittest.TestCase):
    def test_legacy_panel_failure_becomes_explicit_skip(self):
        status, reason, note = gate.apply_legacy_module_policy(
            "tests.test_index_client_experience", "FAIL",
            "Timeout waiting for locator(\"#txtType\")")
        self.assertEqual(status, "SKIP")
        self.assertIn("embedded director panel removed", reason)
        self.assertIn("v1 console/show-agent", reason)
        self.assertIn("explicit SKIP", note)

    def test_legacy_btn_send_failure_becomes_skip(self):
        status, reason, _ = gate.apply_legacy_module_policy(
            "tests.test_index_client_experience", "FAIL",
            "waiting for locator(\"#btnSend\")")
        self.assertEqual(status, "SKIP")

    def test_unrelated_failure_stays_fail(self):
        status, _, _ = gate.apply_legacy_module_policy(
            "tests.test_index_client_experience", "FAIL",
            "AssertionError: 1 != 2 in voiceprint logic")
        self.assertEqual(status, "FAIL")

    def test_pass_stays_pass(self):
        status, _, _ = gate.apply_legacy_module_policy(
            "tests.test_index_client_experience", "PASS", "#txtType")
        self.assertEqual(status, "PASS")

    def test_marker_on_other_module_stays_fail(self):
        status, _, _ = gate.apply_legacy_module_policy(
            "tests.test_control_routes", "FAIL", "#txtType missing")
        self.assertEqual(status, "FAIL")


class EnvelopeTest(unittest.TestCase):
    def test_extract_state_from_envelope(self):
        state = {"revision": 7, "program": {"scene": "avatar_live"}, "stage": {"online": True}}
        body = {"code": 0, "data": state}
        self.assertEqual(gate.extract_state(body), state)
        self.assertEqual(gate.extract_state(body["data"]), state)

    def test_extract_state_from_command_envelope(self):
        state = {"revision": 12, "program": {"scene": "qa_card"}}
        body = {"code": 0, "data": {"revision": 12, "state": state,
                                   "duplicate": False, "degraded": False}}
        self.assertEqual(gate.extract_state(body), state)
        self.assertEqual(gate.extract_command_data(body)["duplicate"], False)

    def test_extract_state_none(self):
        self.assertIsNone(gate.extract_state({"code": 1, "msg": "no state"}))
        self.assertIsNone(gate.extract_state(None))

    def test_revision(self):
        self.assertEqual(gate.extract_revision({"revision": 3}), 3)
        self.assertEqual(gate.extract_revision({"data": {"revision": 4}}), 4)
        self.assertEqual(gate.extract_revision(
            {"data": {"state": {"revision": 5}}}), 5)
        self.assertIsNone(gate.extract_revision({"data": {"revision": "5"}}))

    def test_lease_id(self):
        self.assertEqual(gate.lease_id_from({"data": {"lease_id": "abc"}}), "abc")
        self.assertEqual(gate.lease_id_from(
            {"data": {"state": {"lease": {"id": "xyz"}}}}), "xyz")
        self.assertIsNone(gate.lease_id_from({"data": {}}))


class ErrorClassificationTest(unittest.TestCase):
    def test_conflict(self):
        ok, why = gate.classify_http_error(
            409, {"code": "conflict", "data": {"state": {"revision": 3}}}, "conflict")
        self.assertTrue(ok, why)

    def test_conflict_wrong_status(self):
        ok, why = gate.classify_http_error(200, {"code": "conflict"}, "conflict")
        self.assertFalse(ok)
        self.assertIn("expected 409", why)

    def test_lease_required(self):
        ok, why = gate.classify_http_error(403, {"code": "lease_required"}, "lease_required")
        self.assertTrue(ok, why)

    def test_lease_required_but_not_mentioned(self):
        ok, why = gate.classify_http_error(403, {"code": 1, "msg": "forbidden"}, "lease_required")
        self.assertFalse(ok)

    def test_error_mentions_is_case_insensitive(self):
        self.assertTrue(gate.error_mentions({"msg": "Lease_Required"}, "lease_required"))
        self.assertFalse(gate.error_mentions({"msg": "ok"}, "conflict"))


class StateShapeTest(unittest.TestCase):
    def _valid_state(self):
        return {
            "revision": 1, "updated_at": 0, "mode": "live",
            "program": {"scene": "avatar_live", "data": {}, "since": 0, "prev": []},
            "preview": {"scene": "avatar_live", "data": {}},
            "captions": {"visible": True, "mode": "all"},
            "audio": {"muted": False},
            "display": {"bigscreen": False},
            "avatar": {}, "meeting": {},
            "stage": {"online": False},
            "lease": None,
            "preflight": {"status": "GO", "checks": []},
        }

    def test_valid(self):
        self.assertEqual(gate.validate_state_shape(self._valid_state()), [])

    def test_missing_keys(self):
        bad = self._valid_state()
        del bad["preflight"]
        del bad["captions"]
        errs = gate.validate_state_shape(bad)
        self.assertIn("missing keys", errs[0])
        self.assertIn("preflight", errs[0])

    def test_bad_scene_and_online(self):
        bad = self._valid_state()
        bad["program"]["scene"] = "nope"
        bad["stage"]["online"] = "yes"
        errs = gate.validate_state_shape(bad)
        self.assertTrue(any("not whitelisted" in e for e in errs))
        self.assertTrue(any("not a boolean" in e for e in errs))

    def test_non_object(self):
        self.assertEqual(gate.validate_state_shape([]), ["state is not an object"])

    def test_lease_clear(self):
        self.assertTrue(gate.lease_is_clear(None))
        self.assertTrue(gate.lease_is_clear({}))
        self.assertFalse(gate.lease_is_clear({"id": "abc", "actor": "a"}))
        self.assertTrue(gate.lease_is_clear({"id": "", "actor": ""}))


class GateDocumentTest(unittest.TestCase):
    def test_counts_and_status(self):
        checks = [_check("a", "PASS"), _check("b", "SKIP", "reason"), _check("c", "FAIL", "bad")]
        counts = gate.summarize_checks(checks)
        self.assertEqual(counts, {"pass_count": 1, "fail_count": 1, "skip_count": 1})
        self.assertEqual(gate.overall_status(1, 1), "FAIL")
        self.assertEqual(gate.overall_status(0, 1), "PASS_WITH_SKIPS")
        self.assertEqual(gate.overall_status(0, 0), "PASS")

    def test_build_and_validate_document(self):
        checks = [_check("a", "PASS"), _check("b", "SKIP", "blocked: not present")]
        doc = gate.build_gate_document(
            "show-control-test", "2026-12-06T00:00:00+00:00",
            "2026-12-06T00:00:01+00:00", checks,
            {"python": "test"}, {"json": "x"})
        self.assertEqual(doc["fail_count"], 0)
        self.assertEqual(doc["skip_count"], 1)
        self.assertEqual(doc["status"], "PASS_WITH_SKIPS")
        self.assertEqual(gate.validate_gate_document(doc), [])
        self.assertEqual(gate.skip_reasons(doc["checks"]), [("b", "blocked: not present")])

    def test_invalid_skip_without_reason(self):
        doc = gate.build_gate_document(
            "x", "t0", "t1", [_check("b", "SKIP", "")], {}, {})
        errs = gate.validate_gate_document(doc)
        self.assertTrue(any("SKIP without reason" in e for e in errs))

    def test_count_mismatch_rejected(self):
        doc = gate.build_gate_document(
            "x", "t0", "t1", [_check("a", "PASS")], {}, {})
        doc["fail_count"] = 2
        errs = gate.validate_gate_document(doc)
        self.assertIn("fail_count does not match checks", errs)

    def test_markdown_has_counts_and_skip_reason(self):
        checks = [
            _check("unit tests", "PASS", "6 modules passed"),
            _check("console frame image update", "SKIP",
                   "blocked: console page not open/wired to /api/show/*"),
        ]
        doc = gate.build_gate_document(
            "show-control-test", "t0", "t1", checks, {}, {})
        md = gate.build_gate_markdown(doc)
        self.assertIn("FAIL=0", md)
        self.assertIn("SKIP=1", md)
        self.assertIn("console frame image update", md)
        self.assertIn("blocked: console page", md)
        self.assertIn("not PASS", md)

    def test_markdown_ignores_non_latency_ack_dict(self):
        # A fault check may contain a stage "ack" dict (stage_online/acked).
        # It must not be rendered as a latency percentile row with None values.
        checks = [
            _check("fault: offline", "PASS", "ok",
                   {"ack": {"stage_online": False, "acked": False}}),
            _check("browser latency", "PASS", "ok",
                   {"latency": {"ack": {"count": 100, "p50": 2.0, "p95": 3.0},
                                "effect": {"count": 100, "p50": 0.0, "p95": 1.0}}}),
        ]
        md = gate.build_gate_markdown(gate.build_gate_document(
            "x", "t0", "t1", checks, {}, {}))
        self.assertIn("browser latency", md)
        self.assertNotIn("fault: offline | PASS | None", md)

    def test_unit_table_shows_skip_reason(self):
        module = {
            "module": "tests.test_index_client_experience", "status": "SKIP",
            "ran": 6, "skipped": 0, "duration_s": 1.0,
            "reason": "embedded director panel removed; v1 console/show-agent gate covers the replacement flows",
            "command": "python -m unittest x",
        }
        checks = [_check("unit tests", "PASS", "5 modules passed", {"modules": [module]})]
        md = gate.build_gate_markdown(gate.build_gate_document(
            "x", "t0", "t1", checks, {}, {}))
        self.assertIn("| Module | Status | Ran | Skipped | Time (s) | Reason | Command |", md)
        self.assertIn("embedded director panel removed", md)

    def test_metrics_required(self):
        bad = {"name": "x", "status": "PASS", "detail": "ok"}
        errs = gate.validate_gate_document({
            "id": "x", "started_at": "t", "checks": [bad],
            "fail_count": 0, "skip_count": 0})
        self.assertIn("check[0] missing metrics", errs)


class SceneAndImageTest(unittest.TestCase):
    def test_scene_mapping(self):
        self.assertIsNone(gate.scene_dom_id("avatar_live"))
        self.assertEqual(gate.scene_dom_id("qa_card"), "showQaCard")
        self.assertEqual(gate.scene_dom_id("holding"), "guestStandby")
        self.assertIsNone(gate.scene_dom_id("unknown"))

    def test_dom_matches(self):
        snap = {"guestStandby": False, "showBlackout": False,
                "showQaCard": True, "showLowerThird": False}
        self.assertTrue(gate._dom_matches_scene(snap, "qa_card")[0])
        self.assertFalse(gate._dom_matches_scene(snap, "avatar_live")[0])
        self.assertFalse(gate._dom_matches_scene(snap, "blackout")[0])
        snap2 = {"guestStandby": True, "showBlackout": False,
                 "showQaCard": False, "showLowerThird": False}
        self.assertTrue(gate._dom_matches_scene(snap2, "holding")[0])

    def test_images_changed(self):
        before = [{"src": "a", "naturalWidth": 0}]
        self.assertFalse(gate._images_changed(before, before))
        self.assertTrue(gate._images_changed(before, [{"src": "b", "naturalWidth": 0}]))
        self.assertTrue(gate._images_changed(before, [{"src": "a", "naturalWidth": 5}]))
        self.assertTrue(gate._images_changed(before, []))


class MockArtifactTest(unittest.TestCase):
    """Simulate reading a previously written gate artifact without browsers."""

    def test_round_trip_json(self):
        doc = gate.build_gate_document(
            "show-control-mock", "t0", "t1",
            [_check("unit tests", "PASS", "ok"),
             _check("real media A/V", "SKIP", "no devices"),
             _check("fault: stale revision", "PASS", "409")],
            {}, {})
        loaded = json.loads(json.dumps(doc))
        self.assertEqual(gate.validate_gate_document(loaded), [])
        self.assertEqual(loaded["status"], "PASS_WITH_SKIPS")
        self.assertEqual(loaded["fail_count"], 0)
        self.assertIn("no devices", gate.build_gate_markdown(loaded))


if __name__ == "__main__":
    unittest.main()
