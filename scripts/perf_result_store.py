"""Append-only, offline SQLite ledger for synthetic KUNYU benchmark reports.

This is a test tool, never a migration of the meeting database. Recording a
measurement (including a partial/failed fixture) does not approve a baseline.
Use a persistent filesystem or retain the SQLite file as a CI artifact.
"""
import argparse
import hashlib
import json
import math
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

APP_ID = 0x4B504552  # KPER, distinct from an application/meeting database
VERSION = 1
QUANTILES = ("p50", "p95", "p99", "max")
STAT_COLUMNS = (*QUANTILES, "peak", "value")
API_FIXTURE = ("single process, generated files and SQLite, explicit local token; "
               "HTTP to own socket; no public host/runner/render/auth proxy")
REGISTRY_FIXTURE = "synthetic registry JSON; loopback TestServer; generated once"
API_METRICS = {"http_handler", "ws_initial_message", "ws_handshake_and_injected_first_pcm_message"}
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\Z")
ROUTE = re.compile(r"/(?:[A-Za-z0-9_./{}-]){1,250}\Z")


def require(test, reason):
    if not test:
        raise ValueError(reason)


def number(x):
    require(type(x) in (int, float) and 0 <= x <= 1e16 and math.isfinite(x),
            "expected finite nonnegative measurement")
    return float(x)


def integer(x, low=0, high=1000000):
    require(type(x) is int and low <= x <= high, "invalid count")
    return x


def percentiles(values):
    require(isinstance(values, dict) and set(values) == set(QUANTILES), "invalid percentiles")
    stats = {key: number(values[key]) for key in QUANTILES}
    require(list(stats.values()) == sorted(stats.values()), "non-monotonic percentiles")
    return stats


def metric(method, path, key, unit, stats, samples=1, warmups=0, temperature="unspecified"):
    return dict(method=method, path=path, metric=key, unit=unit, samples=samples,
                warmups=warmups, temperature=temperature, stats=stats)


def parse_api(report):
    require(report["fixture"] == API_FIXTURE, "not a local API fixture")
    total = integer(report["samples"], 5, 200)
    rows = report["routes"]
    require(isinstance(rows, list) and 0 < len(rows) <= 1000, "invalid route count")
    seen, metrics, failed = set(), [], []
    for r in rows:
        method, path, key = r["method"], r["path"], r["metric"]
        require(method in {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"} and
                isinstance(path, str) and ROUTE.fullmatch(path), "invalid route template")
        require((method, path) not in seen, "duplicate route")
        seen.add((method, path))
        n, warm = integer(r["samples"], 0, total), integer(r["warmups"], 0, 1000)
        if r["status"] == "fixture_failed":
            # A failure reason can contain payloads. Keep the identity and the
            # true completed sample count, not the exception text or an invented 0ms.
            require("ms" not in r, "failed route with latency summary")
            failed.append(dict(method=method, path=path, status="fixture_failed", samples=n, warmups=warm))
            continue
        require(r["status"] == "benchmarked_local" and n == total and key in API_METRICS,
                "invalid successful route")
        if key.startswith("ws_"):
            require(r.get("first_event") == ("hello" if key == "ws_initial_message" else "audio"),
                    "missing expected websocket event")
        metrics.append(metric(method, path, key, "ms", percentiles(r["ms"]), n, warm,
                              "warm" if warm else "unspecified"))
    peak = integer(report["peak_process_rss_bytes"], 1, 2**53)
    metrics.append(metric("PROCESS", "fixture", "peak_process_rss", "MiB", {"peak": peak / 2**20}))
    return "local-api-fixture", "api-fixture", metrics, failed


def parse_registry(report):
    require(report["fixture"] == REGISTRY_FIXTURE, "not a local registry fixture")
    mode = report["mode"]
    require(mode in ("list", "tick"), "unknown registry mode")
    count = integer(report["meetings"], 1, 3000)
    cues = integer(report["cues_per_meeting"], 0, 40)
    n, warm = integer(report["samples"], 2, 200), integer(report["warmups"], 1, 1)
    scenario = f"registry-{mode}-{count}x{cues}"
    method, path = ("GET", "/api/meeting/list") if mode == "list" else ("SCHEDULER", "tick")
    fields = ["wall_ms_including_response_decode_and_hash", "max_1ms_heartbeat_gap_per_operation_ms"]
    if mode == "list":
        fields.append("loopback_http_body_complete_ms")
    metrics = [metric(method, path, k, "ms", percentiles(report[k]), n, warm, "warm") for k in fields]
    for key, stat in (("process_peak_rss_bytes", "peak"), ("rss_before_warmup_bytes", "value")):
        value = integer(report[key], 1, 2**53) / 2**20
        metrics.append(metric("PROCESS", "fixture", key.removesuffix("_bytes"), "MiB", {stat: value}))
    return "local-registry-fixture", scenario, metrics, []


def parse_lifecycle(report):
    # Producer emits ONE completed fresh-process lifecycle, not percentile data.
    phases = report["phases"]
    expected = {"programme_prepare_read", "prepare_start", "take_control_advance", "deck_preview_take_decode",
                "deck_flip_decode", "manual_speech_dispatch", "synthetic_asr_final", "end_write_minutes", "minutes_list_read"}
    require(isinstance(phases, dict) and expected.issubset(phases) and len(phases) <= 100, "missing lifecycle phase")
    require(integer(report["minutes_utf8_bytes"], 1) and integer(report["http_total"], 1), "missing lifecycle evidence")
    pages = [x["page"] for x in report["browser_rgb"]]
    require(1 in pages and 2 in pages, "missing browser flip evidence")
    metrics = []
    for phase, values in phases.items():
        require(isinstance(phase, str) and TOKEN.fullmatch(phase), "invalid phase")
        metrics.append(metric("PHASE", phase, "wall", "ms", {"value": number(values["wall_ms"])}))
        metrics.append(metric("PHASE", phase, "operator_http", "ms", {"value": number(values["operator_http_ms"])}))
    metrics.append(metric("RUN", "fixture", "total_phase", "ms", {"value": number(report["total_phase_ms"])}))
    peak = number(report["peak_rss_mib"])
    require(peak > 0, "missing process RSS")
    metrics.append(metric("PROCESS", "fixture", "peak_process_rss", "MiB", {"peak": peak}))
    return "local-lifecycle-stub-media", "meeting-lifecycle", metrics, []


def parse_ui(report):
    """Local touch trace only. No network, physical device or baseline claims."""
    scope = "local-chromium-touch-390-v1"
    require(report.get("scope") == scope and isinstance(report.get("browser"), str)
            and re.fullmatch(r"\d+(?:\.\d+){3}", report["browser"]), "unexpected UI fixture")
    pages = report["pages"]
    require(isinstance(pages, dict) and set(pages) == {"console-next.html", "meeting-agenda.html"},
            "need both director and rehearsal traces")
    metrics = []
    for page, data in pages.items():
        duration = number(data["measured_ms"])
        require(duration > 0 and number(data["scroll_range_px"]) >= 100,
                "swipes did not move the document")
        integer(data["touch_moves"], 4)
        integer(data["scroll_events"], 2)
        frames, tasks = data["frame_intervals_ms"], data["long_tasks_ms"]
        require(isinstance(frames, list) and 2 <= len(frames) <= 10000
                and all(number(dt) > 0 for dt in frames), "invalid frame trace")
        require(isinstance(tasks, list) and len(tasks) <= 10000
                and all(number(dt) >= 50 for dt in tasks), "invalid long tasks")
        ordered = sorted(frames)
        n = len(frames)
        require(sum(frames) + n * .01 >= duration, "incomplete frame trace")
        stats = {k: ordered[math.ceil(n * q) - 1]
                 for k, q in zip(QUANTILES, (.5, .95, .99, 1))}
        metrics.append(metric("SCROLL", page, "frame_interval", "ms", stats, samples=n))
        for key, unit, value in (("duration", "ms", duration),
                                 ("frames_over_50ms", "count", sum(v > 50 for v in frames)),
                                 ("long_tasks", "count", len(tasks)),
                                 ("longest_task", "ms", max(tasks, default=0))):
            metrics.append(metric("SCROLL", page, key, unit, {"value": value}))
    for key in ("first_frame_ms", "first_signal_ms"):
        value = number(report["rehearsal"][key])
        require(value > 0, "missing media onset")
        metrics.append(metric("CLICK", "meeting-agenda.html", key, "ms", {"value": value}))
    return scope, "rehearsal-and-director-" + report["browser"], metrics, []


PARSERS = {"ui": parse_ui, "api": parse_api, "registry": parse_registry, "lifecycle": parse_lifecycle}
DDL = (
    """CREATE TABLE runs(run_id TEXT PRIMARY KEY NOT NULL, source_sha TEXT NOT NULL, environment_id TEXT NOT NULL,
        scope TEXT NOT NULL, scenario TEXT NOT NULL, report_digest TEXT NOT NULL,
        recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')))""",
    """CREATE TABLE metrics(run_id TEXT NOT NULL REFERENCES runs(run_id), method TEXT NOT NULL, path TEXT NOT NULL,
        metric TEXT NOT NULL, unit TEXT NOT NULL, temperature TEXT NOT NULL, samples INTEGER NOT NULL,
        warmups INTEGER NOT NULL, p50 REAL, p95 REAL, p99 REAL, max REAL, peak REAL, value REAL,
        PRIMARY KEY(run_id, method, path, metric))""",
    """CREATE TABLE failed_routes(run_id TEXT NOT NULL REFERENCES runs(run_id), method TEXT NOT NULL, path TEXT NOT NULL,
        status TEXT NOT NULL, samples INTEGER NOT NULL, warmups INTEGER NOT NULL, PRIMARY KEY(run_id, method, path))""",
)


def ensure_schema(c, create):
    ident = c.execute("PRAGMA application_id").fetchone()[0]
    version = c.execute("PRAGMA user_version").fetchone()[0]
    if ident == APP_ID and version == VERSION:
        return
    require(create and ident == 0 and version == 0 and
            not c.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone(),
            "not a supported, dedicated performance ledger")
    for sql in DDL:
        c.execute(sql)
    for table in ("runs", "metrics", "failed_routes"):
        for op in ("UPDATE", "DELETE"):
            c.execute(f"""CREATE TRIGGER no_{op}_{table} BEFORE {op} ON {table}
                          BEGIN SELECT RAISE(ABORT,'performance evidence is append-only'); END""")
    c.execute(f"PRAGMA application_id={APP_ID}")
    c.execute(f"PRAGMA user_version={VERSION}")


def record(db_path, run_id, source_sha, environment_id, kind, report):
    """Atomically insert provenance and all observations, or accept an identical retry."""
    require(isinstance(run_id, str) and TOKEN.fullmatch(run_id), "invalid run id")
    require(isinstance(environment_id, str) and TOKEN.fullmatch(environment_id), "invalid environment id")
    require(isinstance(source_sha, str) and re.fullmatch(r"[0-9a-f]{40}", source_sha), "full git SHA required")
    require(kind in PARSERS and isinstance(report, dict), "unknown report format")
    scope, scenario, metrics, failed = PARSERS[kind](report)
    canonical = json.dumps(report, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    provenance = (source_sha, environment_id, scope, scenario, digest)
    with closing(sqlite3.connect(db_path, timeout=15)) as c, c:
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("BEGIN IMMEDIATE")
        ensure_schema(c, create=True)
        old = c.execute("SELECT source_sha,environment_id,scope,scenario,report_digest FROM runs WHERE run_id=?",
                        (run_id,)).fetchone()
        if old is not None:
            require(old == provenance, "run id already exists with different evidence")
            return "already-recorded"
        c.execute("INSERT INTO runs(run_id,source_sha,environment_id,scope,scenario,report_digest) VALUES (?,?,?,?,?,?)",
                  (run_id, *provenance))
        c.executemany("INSERT INTO metrics VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            (run_id, m["method"], m["path"], m["metric"], m["unit"], m["temperature"], m["samples"], m["warmups"],
             *(m["stats"].get(s) for s in STAT_COLUMNS)) for m in metrics
        ])
        c.executemany("INSERT INTO failed_routes VALUES (?,?,?,?,?,?)", [
            (run_id, r["method"], r["path"], r["status"], r["samples"], r["warmups"]) for r in failed
        ])
    return "recorded"


def get_run(db_path, run_id):
    """Open read-only; unknown databases or runs fail without creating/changing a file."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as c:
        c.row_factory = sqlite3.Row
        ensure_schema(c, create=False)
        run = c.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        require(run is not None, "unknown performance run")
        result = dict(run)
        result["metrics"] = []
        for row in c.execute("SELECT * FROM metrics WHERE run_id=? ORDER BY method,path,metric", (run_id,)):
            obj = dict(row)
            obj.pop("run_id")
            stats = {s: obj.pop(s) for s in STAT_COLUMNS}
            obj["stats"] = {k: v for k, v in stats.items() if v is not None}
            result["metrics"].append(obj)
        result["failed_routes"] = [dict(r) for r in c.execute(
            "SELECT method,path,status,samples,warmups FROM failed_routes WHERE run_id=? ORDER BY method,path", (run_id,))]
        return result


def unique_keys(pairs):
    require(len(dict(pairs)) == len(pairs), "duplicate JSON key")
    return dict(pairs)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(dest="op", required=True)
    for name in ("show", *("record-" + k for k in PARSERS)):
        s = subs.add_parser(name)
        s.add_argument("--db", type=Path, required=True)
        s.add_argument("--run-id", required=True)
        if name != "show":
            s.add_argument("--source-sha", required=True)
            s.add_argument("--environment-id", required=True)
            s.add_argument("--report", type=Path, required=True)
    args = p.parse_args(argv)
    try:
        if args.op == "show":
            result = get_run(args.db, args.run_id)
        else:
            with args.report.open("rb") as fh:
                raw = fh.read(4 * 1024**2 + 1)
            require(len(raw) <= 4 * 1024**2, "report exceeds 4 MiB")
            report = json.loads(raw, object_pairs_hook=unique_keys)
            status = record(args.db, args.run_id, args.source_sha, args.environment_id, args.op[7:], report)
            result = {"run_id": args.run_id, "status": status}
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, KeyError, ValueError, TypeError, sqlite3.Error, RecursionError) as exc:
        print(f"performance ledger: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
