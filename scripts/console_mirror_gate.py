#!/usr/bin/env python3
"""Console live-mirror functional + browser performance gate.

The director console embeds the real stage page as a read-only viewer during
live meetings. This gate proves (1) the functional contract and (2) that the
embedded monitor stays inside a measured browser resource envelope, never
grabs the stage slot, and never asks for a second audio/render session.

Modes
-----
  --functional-only   service-free Playwright functional regressions (paths are
                      rewritten under /kunyu/ like the public proxy).
  --perf              direct browser measurement of monitor-off (A) vs
                      monitor-on (B) fixture rounds, compared with
                      tests/baseline/20261224_console_mirror/perf.json.
                      --record-baseline writes measured centers/limits.
  both flags          run sequentially; any FAIL exits 1.

Evidence: tests/baseline/gates/CONSOLE-MIRROR-<id>.json / .GATE.md (with --id).
Baseline values only come from direct measurements, never estimates.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import mimetypes
import os
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deploy.relay.kunyu_path_proxy import rewrite_text  # noqa: E402

BASELINE_DIR = ROOT / "tests/baseline/20261224_console_mirror"
PERF_FILE = BASELINE_DIR / "perf.json"
FUNCTIONAL_FILE = BASELINE_DIR / "functional.json"
GATES_DIR = ROOT / "tests/baseline/gates"
ORIGIN = "https://perf.test"
BASE = ORIGIN + "/kunyu"

FUNCTIONAL_MODULES = (
    "tests.test_console_live_mirror",
    "tests.test_stage_monitor_mode",
    "tests.test_console_mirror_proxy",
    "tests.test_director_guide_ux",
    "tests.test_show_state.ShowStateTest.test_stage_bigscreen_is_reported_and_reset_per_stage_page",
)
EXPECTED_FUNCTIONAL_IDS = [
    "live_stage_online_real_monitor",
    "live_deck_hides_private_pager",
    "live_stage_offline_fallback_label",
    "stage_offline_teardown",
    "local_stage_no_second_viewer",
    "rollback_live_mirror_disable",
    "monitor_follows_stage_bigscreen",
    "monitor_projects_captions",
    "monitor_postmessage_ready",
    "monitor_no_fullscreen_no_stage_slot",
    "plain_viewer_unchanged",
    "kunyu_proxy_relative_paths",
    "kunyu_proxy_real_relay",
    "preview_audio_button_toggle",
    "monitor_audio_parent_toggle",
    "viewer_unbuffered_latest_frame",
]

LIMIT_RULES = {
    "ready_ms": {"fraction": 0.5, "floor": 800},
    "heap_delta_mb": {"fraction": 0.5, "floor": 20},
    "nodes_delta": {"fraction": 0.5, "floor": 1200},
    "task_delta_ms_per_s": {"fraction": 0.5, "floor": 120},
    "long_tasks_delta": {"fraction": 0.5, "floor": 5},
    "requests_delta": {"fraction": 0.5, "floor": 12},
    "cycle_heap_mb": {"fraction": 0.5, "floor": 20},
}

PARENT = """<!doctype html><meta charset='utf-8'><title>mirror-perf</title>
<body style="margin:0;background:#000">
<script>
window.__mirrorLoads = 0; window.__mirrorReadyAt = 0;
addEventListener('message', e => {
  if (e.origin === location.origin && e.data && e.data.source === 'kunyu-monitor' && e.data.type === 'ready')
    window.__mirrorReadyAt = performance.now();
});
window.__make = function () {
  const old = document.getElementById('monitor');
  if (old) old.remove();
  const f = document.createElement('iframe');
  f.id = 'monitor';
  f.src = './index.html?role=viewer&director_monitor=1&v=perf';
  f.style.cssText = 'width:640px;height:360px;border:0';
  window.__mirrorReadyAt = 0;
  window.__mirrorLoads += 1;
  document.body.append(f);
};
window.__drop = function () {
  const f = document.getElementById('monitor');
  if (f) f.remove();
};
if (new URLSearchParams(location.search).get('mirror') === '1') window.__make();
</script></body>"""

LONG_TASKS_INIT = """
window.__longTasks = [];
try {
  new PerformanceObserver(list => {
    for (const e of list.getEntries()) if (e.duration > 50) window.__longTasks.push(e.duration);
  }).observe({entryTypes: ['longtask']});
} catch (_) {}
"""


def snapshot(revision=7):
    return {
        "revision": revision,
        "program": {"scene": "lower_third", "data": {"name": "性能监视器", "title": ""}},
        "preview": {"scene": "avatar_live", "data": {}},
        "graphic": {"preview": None, "program": None},
        "captions": {"visible": True, "mode": "all", "recent":
                     [{"t": 1700000000000, "speaker": "host", "text": "大屏字幕投影性能样句"}]},
        "audio": {"muted": False},
        "display": {"bigscreen": False},
        "avatar": {"desired": "disconnected", "sessionid": None, "conn": "idle",
                   "video": {"presented": False}},
        "meeting": {"running": True, "state": "discussing", "instance_id": "perf-instance"},
        "stage": {"online": True, "page": "index.html", "stale": False, "bigscreen": True,
                  "viewport": {"visible": True, "width": 1920, "height": 1080}},
    }


def host_status():
    return {"running": True, "started_at": 1700000000,
            "brain": {"state": "discussing", "agenda": [{"title": "茶歇", "type": "break"}],
                      "current": 0, "item_remaining_sec": 300}}


class Fixture:
    def __init__(self, *, mirror: bool, seconds: float, browser):
        self.mirror = mirror
        self.seconds = seconds
        self.browser = browser
        self.state = snapshot()
        self.requests = []
        self.ws_roles = []
        self.offers = []
        self.posts = []
        self.outside = []
        self.errors = []
        self.context = None
        self.page = None

    async def open(self):
        self.context = await self.browser.new_context(viewport={"width": 800, "height": 480})
        await self.context.add_init_script(LONG_TASKS_INIT)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(8000)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        await self.context.route("**/*", self.route)
        await self.page.route_web_socket("**/api/show/ws*", self.open_socket)
        url = BASE + "/perf-parent.html?mirror=" + ("1" if self.mirror else "0")
        await self.page.goto(url)
        if self.mirror:
            await self.page.wait_for_function("window.__mirrorReadyAt > 0", timeout=8000)
            frame = await self.monitor_frame()
            await frame.wait_for_function(
                "window.ShowAgent && ShowAgent.status().viewer && ShowAgent.status().applied_revision === 7")
            await frame.wait_for_function(
                "document.body.classList.contains('bigscreen-on') && "
                "document.getElementById('bigscreenCaption').classList.contains('show')")
        await self.page.wait_for_timeout(700)

    async def monitor_frame(self):
        for _ in range(160):
            for frame in self.page.frames:
                if frame is self.page.main_frame:
                    continue
                try:
                    if await frame.evaluate("!!window.ShowAgent"):
                        return frame
                except Exception:
                    pass
            await asyncio.sleep(0.05)
        raise RuntimeError("monitor iframe did not load")

    async def route(self, route):
        req = route.request
        url = urlsplit(req.url)
        if url.hostname != "perf.test" or not url.path.startswith("/kunyu/"):
            self.outside.append(req.url)
            return await route.abort()
        key = url.path[len("/kunyu/"):]
        self.requests.append({"method": req.method, "path": key})
        if req.method != "GET":
            body = None
            try:
                body = req.post_data_json
            except Exception:
                body = req.post_data
            self.posts.append({"method": req.method, "path": key, "body": body})
            if key == "offer":
                self.offers.append(body if isinstance(body, dict) else {})
                return await route.fulfill(status=400, json={"code": 400, "message": "perf fixture"})
            if key == "api/rtc/viewer-leave":
                return await route.fulfill(status=204, body="")
            return await route.fulfill(status=200, json={"code": 0, "data": {}})
        if key == "perf-parent.html":
            return await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=PARENT)
        if key == "api/show/state":
            return await route.fulfill(json={"code": 0, "data": self.state})
        if key == "api/host/status":
            return await route.fulfill(json={"code": 0, "data": host_status()})
        if key == "api/show/meeting-session":
            return await route.fulfill(json={"code": 0, "data": None})
        if key.startswith("api/"):
            return await route.fulfill(json={"code": 0, "data": {}})
        path = (WEB / key).resolve()
        if WEB not in path.parents or not path.is_file():
            return await route.fulfill(status=404, body="missing")
        mime = mimetypes.guess_type(key)[0] or "application/octet-stream"
        body = path.read_bytes()
        if mime in ("text/html", "text/javascript", "application/javascript", "text/css"):
            body = rewrite_text(body, "/kunyu", mime, BASE)
        return await route.fulfill(status=200, content_type=mime, body=body)

    async def open_socket(self, ws):
        url = urlsplit(ws.url)
        query = url.query or ""
        role = "viewer" if "role=viewer" in query else "stage"
        self.ws_roles.append(role)
        ws.on_message(lambda text: None)
        ws.send(json.dumps({"type": "hello", "data": {"state": self.state, "viewer": role == "viewer"}}))
        # viewer sockets only subscribe; the fixture state is immutable.

    async def cdp_metrics(self, cdp):
        result = await cdp.send("Performance.getMetrics")
        return {row["name"]: row["value"] for row in result.get("metrics", [])}

    async def dom_nodes(self):
        return await self.page.evaluate("""() => {
          let n = document.getElementsByTagName('*').length;
          const f = document.getElementById('monitor');
          if (f && f.contentDocument) n += f.contentDocument.getElementsByTagName('*').length;
          return n;
        }""")

    async def long_tasks(self):
        total = 0
        for frame in self.page.frames:
            try:
                total += await frame.evaluate("window.__longTasks ? window.__longTasks.length : 0")
            except Exception:
                pass
        return total

    async def measure(self):
        cdp = await self.context.new_cdp_session(self.page)
        await cdp.send("Performance.enable")
        m0 = await self.cdp_metrics(cdp)
        n0 = await self.dom_nodes()
        lt0 = await self.long_tasks()
        await asyncio.sleep(self.seconds)
        m1 = await self.cdp_metrics(cdp)
        n1 = await self.dom_nodes()
        lt1 = await self.long_tasks()
        return {
            "heap_mb": m1.get("JSHeapUsedSize", 0.0) / (1024 * 1024),
            "nodes": n1,
            "task_ms_per_s": (m1.get("TaskDuration", 0.0) - m0.get("TaskDuration", 0.0)) * 1000.0 / self.seconds,
            "layout_count": m1.get("LayoutCount", 0.0) - m0.get("LayoutCount", 0.0),
            "long_tasks": max(0, lt1 - lt0),
            "requests": len(self.requests),
            "dom_growth_nodes": n1 - n0,
        }

    async def lifecycle_cycles(self, cdp):
        for _ in range(3):
            await self.page.evaluate("window.__drop()")
            await self.page.wait_for_timeout(150)
            await self.page.evaluate("window.__make()")
            await self.page.wait_for_function("window.__mirrorReadyAt > 0", timeout=8000)
            await self.page.wait_for_timeout(350)
        m = await self.cdp_metrics(cdp)
        remaining = await self.page.evaluate("document.querySelectorAll('#monitor').length")
        return m.get("JSHeapUsedSize", 0.0) / (1024 * 1024), remaining

    def protocol_issues(self):
        issues = []
        if self.outside:
            issues.append(f"requests outside /kunyu/: {self.outside[:3]}")
        if self.mirror:
            if any(role != "viewer" for role in self.ws_roles):
                issues.append(f"non-viewer socket roles: {self.ws_roles}")
            if not self.ws_roles:
                issues.append("viewer socket missing")
            if not self.offers:
                issues.append("display offer missing")
            for body in self.offers:
                if not isinstance(body, dict) or body.get("role") != "display":
                    issues.append(f"offer role mismatch: {body}")
                if any(k in body for k in ("new_session", "resume", "refaudio")):
                    issues.append(f"display offer carries session controls: {sorted(body)}")
            for post in self.posts:
                if post["path"] not in ("offer", "api/rtc/viewer-leave"):
                    issues.append(f"unexpected POST {post['path']}")
        else:
            if self.ws_roles or self.offers:
                issues.append(f"monitor-off scenario still used media: {self.ws_roles} {len(self.offers)}")
        if self.errors:
            issues.append(f"page errors: {self.errors[:3]}")
        return issues


async def perf_rounds(browser, seconds, rounds):
    samples = []
    for i in range(rounds):
        a = Fixture(mirror=False, seconds=seconds, browser=browser)
        await a.open()
        cdp_a = await a.context.new_cdp_session(a.page)
        await cdp_a.send("Performance.enable")
        am = await a.measure()
        await a.context.close()
        b = Fixture(mirror=True, seconds=seconds, browser=browser)
        await b.open()
        ready_ms = await b.page.evaluate("window.__mirrorReadyAt")
        cdp_b = await b.context.new_cdp_session(b.page)
        await cdp_b.send("Performance.enable")
        bm = await b.measure()
        cycle_heap, remaining = await b.lifecycle_cycles(cdp_b)
        bm["cycle_heap_mb"] = cycle_heap
        issues = a.protocol_issues() + b.protocol_issues()
        if remaining != 1:
            issues.append(f"expected one monitor after cycles, got {remaining}")
        await b.context.close()
        samples.append({
            "round": i + 1,
            "a": am,
            "b": bm,
            "ready_ms": ready_ms,
            "issues": issues,
        })
    return samples


def medians(samples):
    def med(values):
        return round(statistics.median(values), 3)

    a_heap = med([s["a"]["heap_mb"] for s in samples])
    b_heap = med([s["b"]["heap_mb"] for s in samples])
    return {
        "ready_ms": med([s["ready_ms"] for s in samples]),
        "heap_delta_mb": round(b_heap - a_heap, 3),
        "nodes_delta": med([s["b"]["nodes"] - s["a"]["nodes"] for s in samples]),
        "task_delta_ms_per_s": round(med([s["b"]["task_ms_per_s"] for s in samples])
                                     - med([s["a"]["task_ms_per_s"] for s in samples]), 3),
        "long_tasks_delta": med([s["b"]["long_tasks"] - s["a"]["long_tasks"] for s in samples]),
        "requests_delta": med([s["b"]["requests"] - s["a"]["requests"] for s in samples]),
        "cycle_heap_mb": med([s["b"]["cycle_heap_mb"] for s in samples]),
        "a_heap_mb": a_heap,
        "b_heap_mb": b_heap,
        "a_task_ms_per_s": med([s["a"]["task_ms_per_s"] for s in samples]),
        "b_task_ms_per_s": med([s["b"]["task_ms_per_s"] for s in samples]),
        "a_nodes": med([s["a"]["nodes"] for s in samples]),
        "b_nodes": med([s["b"]["nodes"] for s in samples]),
    }


def limit_max(center, rule):
    return round(center + max(rule["floor"], abs(center) * rule["fraction"]), 3)


async def measure_perf(seconds, rounds):
    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        opts = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        browser = await pw.chromium.launch(**opts)
        try:
            samples = await perf_rounds(browser, seconds, rounds)
        finally:
            await browser.close()
    return samples, medians(samples)


def functional_checks():
    cmd = [sys.executable, "-m", "unittest", *FUNCTIONAL_MODULES]
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=600)
    output = (proc.stdout or "") + (proc.stderr or "")
    checks = [{"id": "functional_regressions", "status": "PASS" if proc.returncode == 0 and "skipped=" not in output
               and "Ran 0 tests" not in output else "FAIL", "detail": output[-1200:]}]
    if not FUNCTIONAL_FILE.is_file():
        checks.append({"id": "functional_baseline", "status": "FAIL", "detail": "missing functional.json"})
    else:
        try:
            data = json.loads(FUNCTIONAL_FILE.read_text(encoding="utf-8"))
            ids = [row.get("id") for row in data.get("matrix", []) if isinstance(row, dict)]
            missing = [x for x in EXPECTED_FUNCTIONAL_IDS if x not in ids]
            checks.append({"id": "functional_baseline", "status": "PASS" if not missing else "FAIL",
                           "detail": f"matrix={len(ids)}" if not missing else f"missing {missing}"})
        except Exception as exc:
            checks.append({"id": "functional_baseline", "status": "FAIL", "detail": str(exc)})
    return checks, output


def write_artifacts(run_id, status, checks, metrics, failures):
    GATES_DIR.mkdir(parents=True, exist_ok=True)
    data = {
        "schema": "kunyu.console_mirror_gate.v1",
        "run": run_id,
        "status": status,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "baseline": str(PERF_FILE.relative_to(ROOT)),
        "checks": checks,
        "metrics": metrics,
        "failures": failures,
    }
    (GATES_DIR / f"{run_id}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    rows = [f"# CONSOLE-MIRROR gate {run_id}", "", f"- status: **{status}**",
            f"- created: {data['created_at']}", f"- baseline: `{data['baseline']}`", "", "| check | status | detail |",
            "|---|---|---|"]
    for c in checks:
        detail = str(c.get("detail", "")).replace("\n", " ")[:180]
        rows.append(f"| {c.get('id')} | {c.get('status')} | {detail} |")
    if metrics:
        rows += ["", "## metrics", "", "```json", json.dumps(metrics, ensure_ascii=False, indent=2), "```"]
    if failures:
        rows += ["", "## failures", "", *[f"- {x}" for x in failures]]
    (GATES_DIR / f"{run_id}.GATE.md").write_text("\n".join(rows) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--functional-only", action="store_true")
    ap.add_argument("--perf", action="store_true")
    ap.add_argument("--record-baseline", action="store_true", help="write perf.json from a direct measurement")
    ap.add_argument("--id", default="")
    ap.add_argument("--seconds", type=float, default=None)
    ap.add_argument("--rounds", type=int, default=None)
    args = ap.parse_args()
    if not args.functional_only and not args.perf:
        args.functional_only = args.perf = True

    if args.seconds is None or args.rounds is None:
        saved = {}
        if PERF_FILE.is_file() and not args.record_baseline:
            try:
                saved = json.loads(PERF_FILE.read_text(encoding="utf-8"))
            except Exception:
                saved = {}
        if args.seconds is None:
            args.seconds = float(saved.get("sample_seconds", 3.0))
        if args.rounds is None:
            args.rounds = int(saved.get("rounds", 2))

    checks, failures = [], []
    metrics, samples = {}, []
    if args.functional_only:
        fchecks, fout = functional_checks()
        checks += fchecks
        print(fout[-800:])
        failures += [c["detail"] for c in fchecks if c["status"] == "FAIL"]

    if args.perf:
        try:
            samples, measured = asyncio.run(measure_perf(args.seconds, args.rounds))
        except Exception as exc:
            checks.append({"id": "perf_measure", "status": "FAIL", "detail": f"{type(exc).__name__}: {exc}"})
            failures.append(f"perf_measure: {exc}")
            measured = {}
        if measured:
            metrics = measured
            issues = sorted({issue for row in samples for issue in row["issues"]})
            checks.append({"id": "protocol_invariants", "status": "PASS" if not issues else "FAIL",
                           "detail": "; ".join(issues[:5]) or "viewer-only, no stage slot, display offer, teardown ok"})
            if issues:
                failures.extend(issues)
            if args.record_baseline:
                limits = {}
                for name, rule in LIMIT_RULES.items():
                    center = measured[name]
                    limits[name] = {**rule, "center": center, "max": limit_max(center, rule)}
                BASELINE_DIR.mkdir(parents=True, exist_ok=True)
                PERF_FILE.write_text(json.dumps({
                    "version": 1,
                    "scope": "console-live-mirror-browser-fixture",
                    "measured_at": datetime.now(timezone.utc).isoformat(),
                    "sample_seconds": args.seconds,
                    "rounds": args.rounds,
                    "metrics": measured,
                    "limits": limits,
                    "raw_samples": samples,
                }, ensure_ascii=False, indent=2), encoding="utf-8")
                checks.append({"id": "perf_baseline_recorded", "status": "PASS",
                               "detail": str(PERF_FILE.relative_to(ROOT))})
            else:
                if not PERF_FILE.is_file():
                    checks.append({"id": "perf_baseline", "status": "FAIL", "detail": "missing perf.json"})
                    failures.append("perf_baseline: missing perf.json")
                else:
                    baseline = json.loads(PERF_FILE.read_text(encoding="utf-8"))
                    limits = baseline.get("limits", {})
                    for name in LIMIT_RULES:
                        if name not in measured:
                            continue
                        limit = limits.get(name)
                        if not isinstance(limit, dict) or limit.get("max") is None:
                            checks.append({"id": f"perf_{name}", "status": "FAIL", "detail": "baseline missing limit"})
                            failures.append(f"perf_{name}: baseline missing limit")
                            continue
                        ok = measured[name] <= float(limit["max"])
                        detail = f"measured={measured[name]} max={limit['max']} center={limit['center']}"
                        checks.append({"id": f"perf_{name}", "status": "PASS" if ok else "FAIL", "detail": detail})
                        if not ok:
                            failures.append(f"perf_{name}: {detail}")

    status = "FAIL" if failures or any(c["status"] == "FAIL" for c in checks) else "PASS"
    if args.id:
        write_artifacts(args.id, status, checks, metrics, failures)
        print(f"[console-mirror-gate] {status} -> tests/baseline/gates/{args.id}.GATE.md")
    print(json.dumps({"status": status, "checks": checks, "metrics": metrics, "failures": failures},
                     ensure_ascii=False, indent=2))
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
