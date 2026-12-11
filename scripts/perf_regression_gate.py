"""Read-only local API performance gate. Never accepts this evidence for domain or venue release."""
import argparse
import hashlib
import json
import math
import re
import sqlite3
import sys
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "docs/performance/gates/local-api-v1.json"
MEMORY = ("PROCESS", "fixture", "peak_process_rss")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def measurement_digest(run):
    """Also pin the SQLite values; ignored JSON metadata must not turn a replay into a new sample."""
    return fingerprint(sorted(run["metrics"], key=lambda m: (m["method"], m["path"], m["metric"])))


def schema(profile):
    return {**{tuple(r): ("ms", "warm", profile["samples"], profile["warmups"], ("p50", "p95"))
               for r in profile["routes"]},
            MEMORY: ("MiB", "unspecified", 1, 0, ("peak",))}


def batch(profile, runs, sha, environment, scope):
    require(scope == profile["scope"] == "local-api-fixture", "no accepted performance profile for scope")
    require(isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{40}", sha), "invalid source SHA")
    require(bool(environment), "missing environment")
    require(len(runs) == profile["rounds"], "wrong number of independent rounds")
    require(len({r["run_id"] for r in runs}) == len(runs), "reused run ID")
    digests = [r["report_digest"] for r in runs]
    require(all(isinstance(d, str) and re.fullmatch(r"[a-f0-9]{64}", d) for d in digests)
            and len(set(digests)) == len(runs), "invalid or reused raw report digest")
    require(len({measurement_digest(r) for r in runs}) == len(runs), "reused measured values")
    expected, result = schema(profile), {}
    for r in runs:
        require((r["source_sha"], r["scope"], r["scenario"], r["environment_id"]) ==
                (sha, scope, profile["scenario"], environment), "source, scope, scenario or runner mismatch")
        require(r["failed_routes"] == [], "fixture contains failed routes")
        seen = set()
        for row in r["metrics"]:
            key = (row["method"], row["path"], row["metric"])
            require(key in expected and key not in seen, f"unexpected or duplicate metric {key}")
            seen.add(key)
            unit, temp, n, warm, stats = expected[key]
            require((row["unit"], row["temperature"], row["samples"], row["warmups"]) ==
                    (unit, temp, n, warm), f"unit, temperature, sample or warmup mismatch: {key}")
            for stat in stats:
                value = row["stats"][stat]
                require(type(value) in (int, float) and math.isfinite(value) and value > 0,
                        f"invalid {stat}: {key}")
                result.setdefault((*key, stat), []).append(value)
            if unit == "ms":
                require(row["stats"]["p50"] <= row["stats"]["p95"], f"invalid quantile order: {key}")
        require(seen == set(expected), f"missing required metrics: {sorted(set(expected) - seen)}")
    return result


def allowance(profile, metric, center):
    limit = profile["limits"][metric]
    return max(limit["floor"], center * limit["fraction"])


def propose(profile, runs, environment, scope):
    values = batch(profile, runs, profile["baseline_source"], environment, scope)
    # At least two reference processes must agree within the configured noise budget.
    for key, samples in values.items():
        center = median(samples)
        require(sum(abs(v-center) <= allowance(profile, key[-1], center) for v in samples) >= 2,
                f"unstable calibration: {key}; do not lock this batch")
    return dict(version=1, scope=scope, environment_id=environment, source_sha=profile["baseline_source"],
                profile_sha256=fingerprint(profile), references=sorted(
                    [dict(run_id=r["run_id"], report_digest=r["report_digest"],
                          measurements_sha256=measurement_digest(r)) for r in runs],
                    key=lambda item: item["run_id"]))


def check(profile, lock, reference, candidate, sha, environment, scope):
    require(lock == propose(profile, reference, environment, scope),
            "baseline lock does not match profile, runner or stored reference data")
    same_ids = {r["run_id"] for r in reference} & {r["run_id"] for r in candidate}
    same_raw = {r["report_digest"] for r in reference} & {r["report_digest"] for r in candidate}
    same_values = {measurement_digest(r) for r in reference} & {measurement_digest(r) for r in candidate}
    require(not same_ids and not same_raw and not same_values, "candidate reuses baseline evidence")
    before = batch(profile, reference, profile["baseline_source"], environment, scope)
    after = batch(profile, candidate, sha, environment, scope)
    rows = []
    for key in sorted(before):
        a, b = median(before[key]), median(after[key])
        ceiling = a + allowance(profile, key[-1], a)
        rows.append(dict(method=key[0], path=key[1], metric=key[2], statistic=key[3],
                         baseline=a, candidate=b, ceiling=ceiling, unit="MiB" if key[:3] == MEMORY else "ms",
                         ok=b <= ceiling))
    return dict(verdict="PASS" if all(row["ok"] for row in rows) else "FAIL", scope=scope,
                environment_id=environment, baseline_lock_sha256=fingerprint(lock),
                source_sha=sha, baseline_run_ids=[r["run_id"] for r in reference],
                candidate_run_ids=[r["run_id"] for r in candidate], metrics=rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    subs = ap.add_subparsers(dest="command", required=True)
    for command in ("propose", "check"):
        p = subs.add_parser(command)
        p.add_argument("--db", type=Path, required=True)
        p.add_argument("--scope", required=True)
        p.add_argument("--environment-id", required=True)
        if command == "propose":
            p.add_argument("--reference", nargs=3, required=True)
        else:
            p.add_argument("--baseline-lock", type=Path, required=True)
            p.add_argument("--candidate", nargs=3, required=True)
            p.add_argument("--source-sha", required=True)
    args = ap.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    from scripts.perf_result_store import get_run
    try:
        profile = json.loads(PROFILE.read_text())
        require(args.scope == profile["scope"], "no accepted performance profile for scope")
        if args.command == "propose":
            ref = [get_run(args.db, k) for k in args.reference]
            out = propose(profile, ref, args.environment_id, args.scope)
        else:
            lock = json.loads(args.baseline_lock.read_text())
            require(len(lock["references"]) == profile["rounds"], "invalid baseline lock")
            ref = [get_run(args.db, k["run_id"]) for k in lock["references"]]
            cand = [get_run(args.db, k) for k in args.candidate]
            out = check(profile, lock, ref, cand, args.source_sha, args.environment_id, args.scope)
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        print(json.dumps(dict(verdict="BLOCKED", scope=args.scope, reason=str(exc))))
        return 2
    print(json.dumps(out, ensure_ascii=False, allow_nan=False, indent=2))
    return 1 if out.get("verdict") == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
