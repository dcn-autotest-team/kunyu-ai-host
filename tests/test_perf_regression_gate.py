"""Static contract checks only. Deterministic synthetic timings do not certify a deployment."""
import copy
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from scripts import perf_regression_gate as gate
from scripts import perf_result_store as store


class RegressionGateTests(unittest.TestCase):
    def setUp(self):
        self.p = json.loads(gate.PROFILE.read_text())
        self.sha = "b" * 40
        self.env = "unit-logic-only"
        self.scope = self.p["scope"]
        self.refs = [self.run_row(n, self.p["baseline_source"]) for n in (1, 2, 3)]
        self.cands = [self.run_row(n, self.sha) for n in (4, 5, 6)]
        self.lock = gate.propose(self.p, self.refs, self.env, self.scope)

    def run_row(self, n, source):
        rows = []
        for key, (u, t, samples, warm, stats) in gate.schema(self.p).items():
            rows.append(dict(method=key[0], path=key[1], metric=key[2], unit=u, temperature=t,
                             samples=samples, warmups=warm,
                             stats={stat: (40.0 + n / 100.0 if stat == "peak" else 1.0) for stat in stats}))
        return dict(run_id=str(n), report_digest=f"{n:064x}", source_sha=source,
                    scope=self.scope, scenario=self.p["scenario"], environment_id=self.env,
                    metrics=rows, failed_routes=[])

    def compare(self):
        return gate.check(self.p, self.lock, self.refs, self.cands, self.sha, self.env, self.scope)

    def test_contract_and_noise(self):
        self.assertEqual((22, 45), (len(self.p["routes"]), len(self.compare()["metrics"])))
        self.cands[0]["metrics"][0]["stats"]["p95"] = 100
        self.assertEqual("PASS", self.compare()["verdict"])
        self.cands[1]["metrics"][0]["stats"]["p95"] = 10
        out = self.compare()
        self.assertEqual("FAIL", out["verdict"])
        self.assertEqual(["p95"], [m["statistic"] for m in out["metrics"] if not m["ok"]])

    def test_memory_is_process_peak_and_separate_from_endpoint_latency(self):
        for r in self.cands:
            r["metrics"][-1]["stats"]["peak"] = 60 + int(r["run_id"]) / 100.0
        out = self.compare()
        self.assertEqual([("MiB", "peak")], [(m["unit"], m["statistic"]) for m in out["metrics"] if not m["ok"]])

    def test_missing_wrong_or_failed_evidence_blocks(self):
        bad = [
            lambda r: r["metrics"].pop(), lambda r: r["metrics"].pop(0),
            lambda r: r["metrics"].append(r["metrics"][0]),
            lambda r: r.update(source_sha="f" * 40), lambda r: r.update(environment_id="another-host"),
            lambda r: r.update(scenario="different"), lambda r: r.update(scope="domain"),
            lambda r: r.update(failed_routes=[{"status": "fixture_failed"}]),
            lambda r: r["metrics"][0].update(warmups=0), lambda r: r["metrics"][0].update(samples=1),
            lambda r: r["metrics"][0].update(temperature="cold"),
            lambda r: r["metrics"][0].update(unit="seconds"),
            lambda r: r["metrics"][0]["stats"].pop("p95"),
            lambda r: r["metrics"][0]["stats"].update(p95=float("nan")),
            lambda r: r["metrics"][0]["stats"].update(p95=float("inf")),
            lambda r: r["metrics"][0]["stats"].update(p50=True),
        ]
        for mutate in bad:
            with self.subTest(mutate=mutate):
                rs = copy.deepcopy(self.cands)
                mutate(rs[0])
                with self.assertRaises((KeyError, ValueError)):
                    gate.check(self.p, self.lock, self.refs, rs, self.sha, self.env, self.scope)

    def test_replay_and_baseline_drift_block(self):
        for old in [self.cands[1], self.refs[0]]:
            cs = copy.deepcopy(self.cands)
            cs[0]["report_digest"] = old["report_digest"]
            with self.assertRaises(ValueError):
                gate.check(self.p, self.lock, self.refs, cs, self.sha, self.env, self.scope)
        with self.assertRaises(ValueError):
            gate.check(self.p, self.lock, self.refs, self.cands[:1], self.sha, self.env, self.scope)
        clone = copy.deepcopy(self.cands)
        clone[0]["metrics"] = copy.deepcopy(clone[1]["metrics"])
        with self.assertRaises(ValueError):
            gate.check(self.p, self.lock, self.refs, clone, self.sha, self.env, self.scope)
        self.refs[0]["report_digest"] = "a" * 64
        with self.assertRaises(ValueError):
            self.compare()
        self.refs[0]["report_digest"] = f"{1:064x}"
        self.p["limits"]["peak"]["fraction"] = .9
        with self.assertRaises(ValueError):
            self.compare()

    def test_noisy_reference_not_locked_and_other_scopes_not_accepted(self):
        for j, r in enumerate(self.refs):
            r["metrics"][0]["stats"]["p95"] = [1, 20, 50][j]
        with self.assertRaisesRegex(ValueError, "unstable calibration"):
            gate.propose(self.p, self.refs, self.env, self.scope)
        for other in ["external-domain", "venue-150", "local-registry-fixture", "local-lifecycle-stub-media"]:
            with self.assertRaisesRegex(ValueError, "no accepted"):
                gate.check(self.p, self.lock, self.refs, self.cands, self.sha, self.env, other)

    def test_cli_database_and_lock_are_read_only(self):
        def run(*args):
            with redirect_stdout(io.StringIO()) as out:
                rc = gate.main([str(x) for x in args])
            return rc, json.loads(out.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "perf.sqlite3"
            lock = Path(tmp) / "baseline.json"
            base = ["--scope", self.scope, "--environment-id", self.env, "--db", path]
            # Real parser and SQLite lookup; timing fixture below is never a release reference.
            archived = json.loads((gate.ROOT / "docs/performance/20261211/api.json").read_text())
            for n in range(1, 7):
                raw = copy.deepcopy(archived)
                raw["peak_process_rss_bytes"] += n * 1024
                if n >= 5:
                    raw["routes"][0]["ms"] = {k: 99.0 for k in ("p50", "p95", "p99", "max")}
                report = Path(tmp) / f"raw{n}.json"
                report.write_text(json.dumps(raw))
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(0, store.main(["record-api", "--db", str(path), "--run-id", f"r{n}",
                                                     "--source-sha", self.p["baseline_source"] if n < 4 else self.sha,
                                                     "--environment-id", self.env, "--report", str(report)]))
            db_before = hashlib.sha256(path.read_bytes()).digest()
            rc, proposal = run("propose", *base, "--reference", "r1", "r2", "r3")
            self.assertEqual(0, rc)
            lock.write_text(json.dumps(proposal))
            args = ["check", *base, "--baseline-lock", lock, "--candidate", "r4", "r5", "r6", "--source-sha", self.sha]
            rc, result = run(*args)
            self.assertEqual((1, "FAIL"), (rc, result["verdict"]))
            self.assertEqual(2, run(*args[:-1], "f" * 40)[0])
            self.assertEqual(db_before, hashlib.sha256(path.read_bytes()).digest())
            self.assertEqual(proposal, json.loads(lock.read_text()))
            empty = Path(tmp) / "missing.db"
            rc, _ = run("propose", "--scope", self.scope, "--db", empty, "--environment-id", self.env,
                        "--reference", "x", "y", "z")
            self.assertEqual(2, rc)
            self.assertFalse(empty.exists())


if __name__ == "__main__":
    unittest.main()
