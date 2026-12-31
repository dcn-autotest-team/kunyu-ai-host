#!/usr/bin/env python3
"""Console program-mirror functional + browser performance gate.

The live preview is a state-driven read-only projection (director-mirror.js):
no second stage page, no iframe, no RTC/display peer. This gate proves
(1) the functional contract (captions.current, scene/bigscreen follow, no RTC)
and (2) that the projection polling stays inside a measured browser envelope.

Modes
-----
  --functional-only   service-free Playwright functional regressions.
  --perf              direct browser measurement of idle (A) vs active mirror
                      (B) fixture rounds, compared with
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
    "tests.test_stage_live_caption",
    "tests.test_console_mirror_proxy",
    "tests.test_console_mirror_static",
    "tests.test_director_guide_ux",
    "tests.test_show_state.ShowStateTest.test_stage_bigscreen_is_reported_and_reset_per_stage_page",
)
EXPECTED_FUNCTIONAL_IDS = [
    "live_preview_state_projection",
    "live_preview_no_second_stage",
    "live_caption_current_projects_and_clears",
    "caption_scope_and_visibility",
    "background_stage_preview_label",
    "live_stage_offline_no_onair",
    "bigscreen_and_scene_follow_state",
    "preview_audio_readonly_channel",
    "stage_caption_live_relay",
    "plain_viewer_unchanged",
    "kunyu_proxy_relative_paths",
    "kunyu_proxy_real_relay",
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
<div id='guideSurface' style='position:relative;width:640px;height:360px;background:#000'>
  <img id='guideArt' hidden><div id='guideCard' class='kt-title-card' hidden><b></b></div>
  <div id='guideDeckPager' hidden></div><div id='agendaProgrammeStage'></div>
  <span id='guideFallback'></span><button id='guideImageRetry' hidden></button>
  <button id='guideEnlarge'></button>
</div>
<script src='./assets/js/stage-sidebar.js?v=perf'></script>
<script src='./assets/js/a924-geometry.js?v=perf'></script>
<script data-rehearsal-preview src='./assets/js/a924-stage-presenter.js?v=perf'></script>
<script src='./assets/js/director-mirror.js?v=perf'></script>
<script>
window.__active = false;
window.KunyuDirectorGuide = { sync: () => {
  if (window.__active) {
    window.__rendered = KunyuDirectorMirror.render({
      active: true, visible: true, surface: document.getElementById('guideSurface'),
      state: null, avatarId: '',
    });
  } else if (window.KunyuDirectorMirror) {
    KunyuDirectorMirror.deactivate();
  }
}};
window.__make = () => { window.__activatedAt = performance.now(); window.__active = true; window.KunyuDirectorGuide.sync(); };
window.__drop = () => { window.__active = false; window.KunyuDirectorGuide.sync(); };
if (new URLSearchParams(location.search).get('mirror') === '1') window.__make();
</script></body>"""

UPDATE_CAPTION = "大屏字幕同步性能样句（状态更新），请各位注意时间，稍后见。"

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
        "program": {"scene": "avatar_live", "data": {}},
        "preview": {"scene": "avatar_live", "data": {}},
        "graphic": {"preview": None, "program": None},
        "captions": {"visible": True, "mode": "all",
                     "current": {"text": "大屏字幕同步性能样句，请各位注意时间，稍后见。",
                                 "speaker": "小泰", "from_user": False, "t": 1, "seq": 1},
                     "recent": []},
        "audio": {"muted": False},
        "display": {"presenter": "a924-glide-b", "bigscreen": False, "voice": "zh_meet_m01"},
        "voice": "zh_meet_m01",
        "voice_theme": "female",
        "avatar": {"desired": "connected", "sessionid": "sid-perf", "conn": "connected",
                   "speaking": False, "video": {"presented": True}},
        "meeting": {"running": True, "state": "discussing", "instance_id": "perf-instance"},
        "stage": {"online": True, "page": "index.html", "stale": False, "bigscreen": True,
                  "applied_revision": revision,
                  "viewport": {"visible": True, "width": 1920, "height": 1080}},
    }


class Fixture:
    def __init__(self, *, active: bool, seconds: float, browser, fault_after_first: bool = False):
        self.want_active = active
        self.seconds = seconds
        self.browser = browser
        self.fault_after_first = fault_after_first
        self.state = snapshot()
        self.requests = []
        self.errors = []
        self.state_calls = []
        self.context = None
        self.page = None
        self.ready_ms = 0.0
        self.renderer = {}
        self.renderer_error = ""
        self.projection = {}
        self.update_projected = False
        self.updated_revision = None
        self.renderer_ready_ms = None
        self.render_paints = 0

    async def open(self):
        self.context = await self.browser.new_context(viewport={"width": 800, "height": 480})
        await self.context.add_init_script(LONG_TASKS_INIT)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(8000)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        await self.context.route("**/*", self.route)
        url = BASE + "/perf-parent.html?mirror=" + ("1" if self.want_active else "0")
        await self.page.goto(url)
        if self.want_active:
            await self.page.wait_for_function(
                "!!(window.KunyuDirectorMirror && window.KunyuDirectorMirror.state())", timeout=8000)
            self.ready_ms = max(0.0, float(await self.page.evaluate(
                "performance.now() - (window.__activatedAt || 0)")))
            try:
                await self.page.wait_for_function(
                    """() => {
                        const c = document.querySelector('#agendaProgrammeStage canvas');
                        return !!(c && c.hasAttribute('data-tai') && c.style.visibility === 'visible'
                                  && c.dataset.layer === 'assets');
                    }""", timeout=8000)
                self.renderer_ready_ms = max(0.0, float(await self.page.evaluate(
                    "performance.now() - (window.__activatedAt || 0)")))
            except Exception as exc:
                self.renderer_error = "%s: %s" % (type(exc).__name__, exc)
        await self.page.wait_for_timeout(350)
        if self.want_active:
            self.renderer = await self.renderer_state()

    async def route(self, route):
        req = route.request
        url = urlsplit(req.url)
        if url.hostname != "perf.test" or not url.path.startswith("/kunyu/"):
            self.errors.append("outside:" + req.url)
            return await route.abort()
        key = url.path[len("/kunyu/"):]
        self.requests.append({"method": req.method, "path": key})
        if req.method != "GET":
            self.errors.append("unexpected method:" + req.method + ":" + key)
            return await route.fulfill(status=405, body="")
        if key == "perf-parent.html":
            return await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=PARENT)
        if key == "api/show/state":
            sent = len(self.state_calls) + 1
            if self.fault_after_first and sent > 1:
                self.state_calls.append({"t": time.monotonic(), "status": 503})
                return await route.fulfill(status=503, json={"code": 503})
            self.state_calls.append({"t": time.monotonic(), "status": 200})
            return await route.fulfill(json={"code": 0, "data": self.state})
        if key.startswith("api/"):
            return await route.fulfill(status=404, json={"code": 404})
        path = (WEB / key).resolve()
        if WEB not in path.parents or not path.is_file():
            return await route.fulfill(status=404, body="missing")
        mime = mimetypes.guess_type(key)[0] or "application/octet-stream"
        body = path.read_bytes()
        if mime in ("text/html", "text/javascript", "application/javascript", "text/css"):
            body = rewrite_text(body, "/kunyu", mime, BASE)
        return await route.fulfill(status=200, content_type=mime, body=body)

    async def cdp_metrics(self, cdp):
        result = await cdp.send("Performance.getMetrics")
        return {row["name"]: row["value"] for row in result.get("metrics", [])}

    async def dom_nodes(self):
        return await self.page.evaluate("() => document.getElementsByTagName('*').length")

    async def long_tasks(self):
        return await self.page.evaluate("window.__longTasks ? window.__longTasks.length : 0")

    async def renderer_state(self):
        return await self.page.evaluate("""() => {
            const c = document.querySelector('#agendaProgrammeStage canvas');
            if (!c) return {ready: false, reason: 'no canvas'};
            const r = c.getBoundingClientRect();
            let pixels = 0;
            try {
                const probe = document.createElement('canvas');
                probe.width = 4; probe.height = 4;
                const x = probe.getContext('2d');
                x.drawImage(c, 0, 0, 4, 4);
                const d = x.getImageData(0, 0, 4, 4).data;
                for (let i = 0; i < d.length; i += 4) pixels += d[i] + d[i + 1] + d[i + 2];
            } catch (e) {
                return {ready: false, reason: 'sample:' + (e && e.name), layer: c.dataset.layer || ''};
            }
            const layer = c.dataset.layer || '';
            return {
                ready: c.hasAttribute('data-tai') && c.style.visibility === 'visible'
                    && layer === 'assets' && r.width > 0 && r.height > 0 && pixels > 0,
                layer, paints: Number(c.dataset.paints || 0),
                width: c.width, height: c.height,
                cssWidth: r.width, cssHeight: r.height, pixels,
            };
        }""")

    async def projection_state(self):
        return await self.page.evaluate("""() => {
            const cap = document.querySelector('#guideMirrorCaption .gm-cap-text');
            const state = window.KunyuDirectorMirror && window.KunyuDirectorMirror.state
                ? window.KunyuDirectorMirror.state() : null;
            return {
                revision: state && state.revision != null ? state.revision : null,
                caption: cap ? String(cap.textContent || '') : '',
                marker: !!(cap && String(cap.textContent || '').includes('状态更新')),
            };
        }""")

    def advance_state(self):
        revision = int(self.state.get("revision", 7)) + 1
        self.state = snapshot(revision=revision)
        self.state["captions"]["current"]["text"] = UPDATE_CAPTION
        self.state["captions"]["current"]["seq"] = 2
        self.updated_revision = revision

    async def measure(self, base_requests):
        cdp = await self.context.new_cdp_session(self.page)
        await cdp.send("Performance.enable")
        m0 = await self.cdp_metrics(cdp)
        n0 = await self.dom_nodes()
        lt0 = await self.long_tasks()
        paints0 = await self.page.evaluate(
            "Number(document.querySelector('#agendaProgrammeStage canvas')?.dataset.paints || 0)")
        update_task = None
        if self.want_active:
            async def update_later():
                await asyncio.sleep(max(0.2, self.seconds * 0.4))
                self.advance_state()
            update_task = asyncio.create_task(update_later())
        await asyncio.sleep(self.seconds)
        m1 = await self.cdp_metrics(cdp)
        n1 = await self.dom_nodes()
        lt1 = await self.long_tasks()
        paints1 = await self.page.evaluate(
            "Number(document.querySelector('#agendaProgrammeStage canvas')?.dataset.paints || 0)")
        self.render_paints = max(0, int(paints1) - int(paints0))
        requests_during = len(self.requests) - base_requests
        if update_task:
            if not update_task.done():
                await update_task
            try:
                await self.page.wait_for_function(
                    """(rev) => {
                        const cap = document.querySelector('#guideMirrorCaption .gm-cap-text');
                        const state = window.KunyuDirectorMirror && window.KunyuDirectorMirror.state
                            ? window.KunyuDirectorMirror.state() : null;
                        return !!(state && Number(state.revision) >= rev
                                  && cap && String(cap.textContent || '').includes('状态更新'));
                    }""", arg=self.updated_revision, timeout=2500)
                self.update_projected = True
            except Exception:
                self.update_projected = False
            self.projection = await self.projection_state()
            self.renderer = await self.renderer_state()
        return {
            "heap_mb": m1.get("JSHeapUsedSize", 0.0) / (1024 * 1024),
            "nodes": n1,
            "task_ms_per_s": (m1.get("TaskDuration", 0.0) - m0.get("TaskDuration", 0.0)) * 1000.0 / self.seconds,
            "long_tasks": max(0, lt1 - lt0),
            "requests": requests_during,
        }

    async def lifecycle_cycles(self, cdp):
        await self.page.evaluate("""() => {
            const orig = window.fetch.bind(window);
            window.__cycle = 0;
            window.__origFetch = orig;
        }""")
        for _ in range(3):
            await self.page.evaluate("window.__drop()")
            await self.page.wait_for_timeout(150)
            await self.page.evaluate("window.__make()")
            await self.page.wait_for_timeout(350)
        m = await self.cdp_metrics(cdp)
        return m.get("JSHeapUsedSize", 0.0) / (1024 * 1024)

    def protocol_summary(self):
        statuses = [c["status"] for c in self.state_calls]
        ok_times = [c["t"] for c in self.state_calls if c["status"] == 200]
        age_ms = round((time.monotonic() - max(ok_times)) * 1000.0, 1) if ok_times else None
        return {
            "state_calls": len(statuses),
            "state_ok": statuses.count(200),
            "state_failures": len(statuses) - statuses.count(200),
            "state_last_ok_age_ms": age_ms,
            "renderer": self.renderer,
            "renderer_ready_ms": None if self.renderer_ready_ms is None else round(self.renderer_ready_ms, 1),
            "render_paints": self.render_paints,
            "renderer_error": self.renderer_error,
            "projection": self.projection,
            "update_projected": self.update_projected,
        }

    def protocol_issues(self):
        issues = []
        if self.errors:
            issues.append("errors: %s" % self.errors[:3])
        if self.renderer_error:
            issues.append("renderer wait: %s" % self.renderer_error)
        api = [r["path"] for r in self.requests if r["path"].startswith("api/")]
        if self.want_active:
            bad = [p for p in api if p != "api/show/state"]
            if bad:
                issues.append("unexpected api: %s" % sorted(set(bad)))
            summary = self.protocol_summary()
            if not summary["state_calls"]:
                issues.append("active fixture never polled state")
            if summary["state_failures"]:
                issues.append("state poll failures: %s/%s non-200" % (
                    summary["state_failures"], summary["state_calls"]))
            if summary["state_last_ok_age_ms"] is None or summary["state_last_ok_age_ms"] > 2000:
                issues.append("state projection stale: last_ok_age_ms=%s" % summary["state_last_ok_age_ms"])
            renderer = summary["renderer"] or {}
            if not renderer.get("ready"):
                issues.append("default renderer not initialized: %s" % renderer)
            if not summary["update_projected"]:
                issues.append("known state update not projected: %s" % summary["projection"])
        else:
            if api:
                issues.append("idle fixture polled api: %s" % sorted(set(api)))
        for p in self.requests:
            if any(x in p["path"] for x in ("offer", "viewer-leave", "show/ws", "show/audio")):
                issues.append("media endpoint used: %s" % p["path"])
        return issues


async def perf_rounds(browser, seconds, rounds):
    samples = []
    for i in range(rounds):
        a = Fixture(active=False, seconds=seconds, browser=browser)
        await a.open()
        base_a = len(a.requests)
        cdp_a = await a.context.new_cdp_session(a.page)
        await cdp_a.send("Performance.enable")
        am = await a.measure(base_a)
        await a.context.close()
        b = Fixture(active=True, seconds=seconds, browser=browser)
        await b.open()
        base_b = len(b.requests)
        cdp_b = await b.context.new_cdp_session(b.page)
        await cdp_b.send("Performance.enable")
        bm = await b.measure(base_b)
        bm["cycle_heap_mb"] = await b.lifecycle_cycles(cdp_b)
        issues = a.protocol_issues() + b.protocol_issues()
        protocol = b.protocol_summary()
        await b.context.close()
        samples.append({
            "round": i + 1,
            "a": am,
            "b": bm,
            "ready_ms": round(b.ready_ms, 3),
            "protocol": protocol,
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
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=900)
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
        "schema": "kunyu.console_mirror_gate.v2",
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
                           "detail": "; ".join(issues[:5]) or "state poll only, no iframe/ws/offer/audio"})
            if issues:
                failures.extend(issues)
            protocol_rows = [row.get("protocol") or {} for row in samples]
            renderer_ok = bool(protocol_rows) and all((p.get("renderer") or {}).get("ready") for p in protocol_rows)
            renderer_detail = json.dumps([
                dict(p.get("renderer") or {}, ready_ms=p.get("renderer_ready_ms"),
                     render_paints=p.get("render_paints")) for p in protocol_rows
            ], ensure_ascii=False)[:300]
            checks.append({"id": "renderer_initialized", "status": "PASS" if renderer_ok else "FAIL",
                           "detail": renderer_detail})
            update_ok = bool(protocol_rows) and all(p.get("update_projected") for p in protocol_rows)
            checks.append({"id": "known_update_projected", "status": "PASS" if update_ok else "FAIL",
                           "detail": "revision+caption update reflected in DOM" if update_ok
                           else json.dumps([p.get("projection") for p in protocol_rows], ensure_ascii=False)[:300]})
            state_ok = bool(protocol_rows) and all(
                p.get("state_calls", 0) > 0 and p.get("state_failures", 0) == 0
                and p.get("state_last_ok_age_ms") is not None and p.get("state_last_ok_age_ms") <= 2000
                for p in protocol_rows)
            checks.append({"id": "state_poll_healthy", "status": "PASS" if state_ok else "FAIL",
                           "detail": json.dumps([{k: p.get(k) for k in
                                                  ("state_calls", "state_ok", "state_failures", "state_last_ok_age_ms")}
                                                 for p in protocol_rows], ensure_ascii=False)[:300]})
            if args.record_baseline:
                limits = {}
                for name, rule in LIMIT_RULES.items():
                    center = measured[name]
                    limits[name] = {**rule, "center": center, "max": limit_max(center, rule)}
                BASELINE_DIR.mkdir(parents=True, exist_ok=True)
                PERF_FILE.write_text(json.dumps({
                    "version": 2,
                    "scope": "console-program-mirror-state-projection-fixture",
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
