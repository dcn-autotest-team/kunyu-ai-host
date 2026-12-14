import copy
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
from scripts import perf_result_store as store

SHA = "d" * 40
DIST = {"p50": 1, "p95": 2, "p99": 3, "max": 4}


def api():
    return {"fixture": store.API_FIXTURE, "samples": 30, "peak_process_rss_bytes": 3 * 1024**2,
            "routes": [{"method": "GET", "path": "/api/programme", "metric": "http_handler",
                        "status": "benchmarked_local", "samples": 30, "warmups": 2, "ms": dict(DIST)}]}


class PerformanceLedgerTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.db = Path(work.name) / "perf.sqlite"

    def save(self, report=None, run="ci-100", kind="api", sha=SHA):
        return store.record(self.db, run, sha, "test-linux-1", kind, api() if report is None else report)

    def test_touch_fixture_separate_from_api_and_external_signoff(self):
        row = {"frame_intervals_ms": [16, 17, 18, 55], "long_tasks_ms": [],
               "measured_ms": 100, "touch_moves": 6, "scroll_events": 3,
               "scroll_range_px": 200}
        report = {"scope": "local-chromium-touch-390-v1", "browser": "158.0.8127.0",
                  "pages": {"console-next.html": row, "meeting-agenda.html": dict(row)},
                  "rehearsal": {"first_frame_ms": 81, "first_signal_ms": 132}}
        self.save(report, kind="ui")
        result = store.get_run(self.db, "ci-100")
        self.assertEqual(result["scope"], report["scope"])
        metrics = {(m["path"], m["metric"]): m["stats"] for m in result["metrics"]}
        self.assertEqual(metrics["console-next.html", "frame_interval"]["p95"], 55)
        self.assertEqual(metrics["console-next.html", "long_tasks"]["value"], 0)
        self.assertEqual(metrics["console-next.html", "frames_over_50ms"]["value"], 1)
        self.assertEqual(metrics["meeting-agenda.html", "first_signal_ms"]["value"], 132)
        for bad in ({"touch_moves": 0}, {"scroll_range_px": 0}, {"long_tasks_ms": [21]},
                    {"frame_intervals_ms": [16, 17]}, {"frame_intervals_ms": [float("nan"), 98]}):
            sample = copy.deepcopy(report)
            sample["pages"]["console-next.html"].update(bad)
            with self.assertRaises(ValueError):
                store.parse_ui(sample)
        for bad in ({"scope": "android"}, {"pages": {}}, {"rehearsal": {"first_frame_ms": 0}}):
            with self.assertRaises(ValueError):
                store.parse_ui({**report, **bad})

    def test_inventory_includes_nested_registrars_and_blocks_partial_coverage(self):
        from scripts import bench_api_inventory as catalog
        report = catalog.inventory(ROOT, api())
        rows = {(item["method"], item["path"]): item for item in report["routes"]}
        self.assertIn(("GET", "/api/home-chat/access"), rows)
        self.assertIn(("POST", "/api/home-chat/turn"), rows)
        self.assertIn(("POST", "/api/show/rundown/advance"), rows)
        self.assertEqual(report["status_counts"]["benchmarked_local"], 1)
        pilot = Path(self.db).with_suffix(".json")
        pilot.write_text(json.dumps(api()))
        check = subprocess.run([sys.executable, str(ROOT / "scripts/bench_api_inventory.py"),
                                "--pilot", str(pilot), "--require-complete"],
                               capture_output=True, text=True)
        self.assertEqual(check.returncode, 2, check.stderr)
        self.assertEqual(json.loads(check.stdout)["unmeasured_business_operations"],
                         report["explicit_business_operations"] - 1)
        with self.assertRaises(ValueError):
            catalog.inventory(ROOT, {**api(), "routes": api()["routes"] * 2})

    def test_capture_normalized_units_and_provenance(self):
        self.assertEqual(self.save(), "recorded")
        run = store.get_run(self.db, "ci-100")
        self.assertEqual((run["scope"], run["scenario"], run["environment_id"], run["source_sha"]),
                         ("local-api-fixture", "api-fixture", "test-linux-1", SHA))
        self.assertRegex(run["recorded_at"], r"Z$")
        self.assertRegex(run["report_digest"], r"^[a-f0-9]{64}$")
        m, rss = run["metrics"]
        self.assertEqual((m["unit"], m["samples"], m["warmups"], m["temperature"], m["stats"]),
                         ("ms", 30, 2, "warm", DIST))
        self.assertEqual((rss["unit"], rss["samples"], rss["stats"]), ("MiB", 1, {"peak": 3}))

    def test_failure_is_not_latency_and_no_sensitive_text_is_saved(self):
        r = api()
        r["routes"].append(dict(method="GET", path="/api/show/ws", metric="ws_initial_message",
                                status="fixture_failed", reason="private-detail-do-not-persist", samples=0, warmups=2))
        self.save(r)
        run = store.get_run(self.db, "ci-100")
        self.assertEqual(run["failed_routes"], [dict(method="GET", path="/api/show/ws", status="fixture_failed",
                                                    samples=0, warmups=2)])
        self.assertNotIn(b"private-detail-do-not-persist", self.db.read_bytes())
        self.assertFalse(any(m["path"] == "/api/show/ws" for m in run["metrics"]))
        self.assertFalse(any(m["path"] == "/api/not-measured" for m in run["metrics"]))

    def test_replay_is_idempotent_conflict_preserves_original(self):
        self.assertEqual(self.save(), "recorded")
        r = api()
        r["routes"][0]["ms"] = dict(reversed(list(DIST.items())))
        self.assertEqual(self.save(r), "already-recorded")
        with self.assertRaisesRegex(ValueError, "different evidence"):
            self.save(sha="a" * 40)
        r["routes"][0]["ms"]["max"] = 8
        with self.assertRaisesRegex(ValueError, "different evidence"):
            self.save(r)
        self.assertEqual(store.get_run(self.db, "ci-100")["metrics"][0]["stats"]["max"], 4)

    def test_concurrent_duplicate_is_atomic(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda _: self.save(), range(3)))
        self.assertCountEqual(results, ["recorded", "already-recorded", "already-recorded"])
        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM runs").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT count(*) FROM metrics").fetchone()[0], 2)

    def test_update_delete_blocked_and_mid_insertion_rolls_back(self):
        self.save()
        with sqlite3.connect(self.db) as c:
            for sql in ("UPDATE runs SET scope='production'", "DELETE FROM metrics"):
                with self.assertRaises(sqlite3.IntegrityError):
                    c.execute(sql)
            c.execute("CREATE TRIGGER refuse_insert BEFORE INSERT ON metrics BEGIN SELECT RAISE(ABORT,'test'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.save(run="later")
        with self.assertRaisesRegex(ValueError, "unknown performance run"):
            store.get_run(self.db, "later")
        self.assertEqual(len(store.get_run(self.db, "ci-100")["metrics"]), 2)

    def test_bad_measurements_fail_before_opening_db(self):
        for field, value in (("samples", 12), ("warmups", True), ("status", "skipped"),
                             ("path", "/api?token=secret"), ("ms", {**DIST, "p50": float("nan")}),
                             ("ms", {**DIST, "p99": -3}), ("ms", {**DIST, "max": 0}),
                             ("ms", {**DIST, "p95": float("inf")})):
            with self.subTest(field=field, value=value):
                r = api()
                r["routes"][0][field] = value
                with self.assertRaises(ValueError):
                    self.save(r)
                self.assertFalse(self.db.exists())
        r = api()
        r["routes"].append(copy.deepcopy(r["routes"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate route"):
            self.save(r)
        with self.assertRaisesRegex(ValueError, "full git SHA"):
            self.save(sha="main")
        with self.assertRaisesRegex(ValueError, "fixture"):
            self.save(dict(api(), fixture="production"))

    def test_read_only_missing_path_and_foreign_meeting_db(self):
        with self.assertRaises(sqlite3.OperationalError):
            store.get_run(self.db, "none")
        self.assertFalse(self.db.exists())
        with sqlite3.connect(self.db) as c:
            c.execute("CREATE TABLE meetings(id TEXT PRIMARY KEY)")
        before = self.db.read_bytes()
        with self.assertRaisesRegex(ValueError, "dedicated"):
            self.save()
        self.assertEqual(self.db.read_bytes(), before)

    def test_registry_and_lifecycle_do_not_claim_live_or_fake_percentiles(self):
        r = {"fixture": store.REGISTRY_FIXTURE, "mode": "list", "meetings": 600, "cues_per_meeting": 12,
             "samples": 25, "warmups": 1, "process_peak_rss_bytes": 2000, "rss_before_warmup_bytes": 1000,
             **{x: DIST for x in ("wall_ms_including_response_decode_and_hash", "max_1ms_heartbeat_gap_per_operation_ms",
                                  "loopback_http_body_complete_ms")}}
        self.save(r, kind="registry", run="registry")
        reg = store.get_run(self.db, "registry")
        self.assertEqual((reg["scope"], reg["scenario"]), ("local-registry-fixture", "registry-list-600x12"))
        self.assertTrue(any(m["metric"] == "loopback_http_body_complete_ms" for m in reg["metrics"]))
        phases = ("programme_prepare_read", "prepare_start", "take_control_advance", "deck_preview_take_decode",
                  "deck_flip_decode", "manual_speech_dispatch", "synthetic_asr_final", "end_write_minutes", "minutes_list_read")
        life = {"phases": {x: {"wall_ms": 10, "operator_http_ms": 1} for x in phases},
                "peak_rss_mib": 51, "total_phase_ms": 90, "minutes_utf8_bytes": 40,
                "http_total": 20, "browser_rgb": [{"page": 1}, {"page": 2}]}
        self.save(life, kind="lifecycle", run="life")
        m = store.get_run(self.db, "life")
        self.assertEqual(m["scope"], "local-lifecycle-stub-media")
        self.assertTrue(all(row["samples"] == 1 and "p95" not in row["stats"] for row in m["metrics"]))
        del life["phases"]["prepare_start"]
        with self.assertRaisesRegex(ValueError, "missing lifecycle"):
            self.save(life, kind="lifecycle", run="partial")

    def test_real_cli_returns_nonzero_for_duplicate_keys(self):
        r = self.db.with_suffix(".json")
        r.write_text('{"samples":30,"samples":5}', encoding="utf-8")
        cmd = [sys.executable, str(ROOT/"scripts/perf_result_store.py"), "record-api", "--db", str(self.db),
               "--run-id", "check", "--source-sha", SHA, "--environment-id", "local", "--report", str(r)]
        bad = subprocess.run(cmd, capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("duplicate JSON key", bad.stderr)
        self.assertFalse(self.db.exists())
        r.write_text(json.dumps(api()), encoding="utf-8")
        good = subprocess.run(cmd, check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(good.stdout), {"run_id": "check", "status": "recorded"})
        show = subprocess.check_output([sys.executable, str(ROOT/"scripts/perf_result_store.py"),
                                        "show", "--db", str(self.db), "--run-id", "check"], text=True)
        self.assertEqual(json.loads(show)["metrics"][1]["stats"], {"peak": 3})


if __name__ == "__main__":
    unittest.main()
