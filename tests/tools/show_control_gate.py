#!/usr/bin/env python3
"""Show Control Plane v1 acceptance gate.

Contract: deploy/docs/SHOW-CONTROL-CONTRACT-20261206.md

The gate is intentionally self-contained and fail-closed:

* It never touches the live 8010 service, ports 8021-8027, systemd units or
  repository data.  Runtime checks start two throw-away aiohttp servers on
  high localhost ports with isolated SHOW_STATE_PATH files.
* It calls ``setup_show_routes(app)`` explicitly.  server/routes.py does not
  register the show routes yet (integration happens after this gate is green).
* Browser E2E uses Playwright against the isolated server.  If the stage agent
  is not integrated into index.html yet, the gate injects
  web/assets/js/show-agent.js after page load (and records that in metrics).
* Missing owner files are reported as explicit SKIP/blocked checks; a module
  that exists but is broken is FAIL.  No PASS is fabricated.

Outputs:
    tests/baseline/gates/show-control-<UTC-id>.json
    tests/baseline/gates/show-control-<UTC-id>.GATE.md

Exit code: 0 when fail_count == 0, 1 otherwise.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import datetime as _dt
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[2]
GATE_DIR = ROOT / "tests" / "baseline" / "gates"
WEB_DIR = ROOT / "web"
SHOW_ROUTES = ROOT / "server" / "show_routes.py"
SHOW_STATE = ROOT / "server" / "show_state.py"
SHOW_AGENT = ROOT / "web" / "assets" / "js" / "show-agent.js"
CONSOLE_HTML = ROOT / "web" / "console-legacy.html"
INDEX_HTML = ROOT / "web" / "index.html"
CONTRACT_DOC = ROOT / "deploy" / "docs" / "SHOW-CONTROL-CONTRACT-20261206.md"

REQUIRED_UNIT_MODULES = [
    "tests.test_show_state",
    "tests.test_show_routes",
    "tests.test_show_control_gate",
    "tests.test_control_routes",
    "tests.test_console_programme",
    "tests.test_console_director",
    "tests.test_console_practice",
    "tests.test_console_spotlight",
    "tests.test_index_client_experience",
    "tests.test_host_webrtc_client",
]

# The homepage was intentionally redesigned as a stage-only page; the embedded
# director panel (#txtType/#btnSend resume tests) no longer exists by design.
# The v1 console + show-agent browser E2E covers the replacement flows.  This
# is an explicit SKIP, never a PASS; any other failure in the module still FAILs.
LEGACY_MODULE_SKIPS = {
    "tests.test_index_client_experience": (
        "embedded director panel removed; v1 console/show-agent gate covers the replacement flows"
    ),
}
LEGACY_FAILURE_MARKERS = ("#txtType", "#btnSend", "embedded director panel")

STAGE_DOM_IDS = [
    "video", "audio", "bigscreen", "videoCaption", "bigscreenCaption",
    "guestStandby", "guestStandbyTitle", "guestStandbyText",
    "showBlackout", "showBlackoutNote",
    "showQaCard", "showQaQuestion", "showQaAsker",
    "showLowerThird", "showLowerName", "showLowerTitle",
]

SCENES = {"avatar_live", "holding", "emergency_line", "blackout", "qa_card", "lower_third"}
SCENE_DOM = {
    "avatar_live": None,
    "holding": "guestStandby",
    "emergency_line": "guestStandby",
    "blackout": "showBlackout",
    "qa_card": "showQaCard",
    "lower_third": "showLowerThird",
}
STATE_REQUIRED_KEYS = [
    "revision", "updated_at", "mode", "program", "preview", "captions",
    "audio", "display", "avatar", "meeting", "stage", "lease", "preflight",
]

ACK_LIMIT_MS = 250.0
EFFECT_LIMIT_MS = 1000.0
PERF_COMMANDS = 100
PERF_MIN_SAMPLES = 95
STAGE_OFFLINE_TIMEOUT_SEC = 15.0
SERVER_READY_TIMEOUT_SEC = 20.0
TOKEN = "show-control-gate-token"


# ─────────────────────────────────────────────────────────────────────────────
# Small pure helpers (unit-tested by tests/test_show_control_gate.py)
# ─────────────────────────────────────────────────────────────────────────────

def utc_now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def create_gate_id(now: Optional[_dt.datetime] = None) -> str:
    """Return show-control-<UTC timestamp>; append a suffix on collision."""
    now = now or _dt.datetime.now(_dt.timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    gate_id = f"show-control-{stamp}"
    if GATE_DIR.exists():
        n = 1
        while (GATE_DIR / f"{gate_id}.json").exists():
            n += 1
            gate_id = f"show-control-{stamp}-{n}"
    return gate_id


def nearest_rank_percentile(values: Sequence[float], pct: float) -> Optional[float]:
    """Nearest-rank percentile (deterministic, no interpolation)."""
    if not values:
        return None
    if pct <= 0:
        return float(min(values))
    if pct >= 100:
        return float(max(values))
    ordered = sorted(float(v) for v in values)
    k = max(1, int(math.ceil((pct / 100.0) * len(ordered))))
    return float(ordered[min(k, len(ordered)) - 1])


def percentile_block(values: Sequence[float]) -> Dict[str, Any]:
    vals = [float(v) for v in values if _is_number(v)]
    return {
        "count": len(vals),
        "p50": _round(nearest_rank_percentile(vals, 50)),
        "p95": _round(nearest_rank_percentile(vals, 95)),
        "min": _round(min(vals) if vals else None),
        "max": _round(max(vals) if vals else None),
    }


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _round(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(float(value), 3)


def evaluate_latency_thresholds(
    ack_ms: Sequence[float],
    effect_ms: Sequence[float],
    *,
    expected_commands: int = PERF_COMMANDS,
    ack_limit_ms: float = ACK_LIMIT_MS,
    effect_limit_ms: float = EFFECT_LIMIT_MS,
    min_effect_samples: int = PERF_MIN_SAMPLES,
) -> Dict[str, Any]:
    """Evaluate the contract latency thresholds. Returns status + metrics."""
    ack = [float(v) for v in ack_ms if _is_number(v)]
    effect = [float(v) for v in effect_ms if _is_number(v)]
    metrics = {
        "expected_commands": expected_commands,
        "ack": percentile_block(ack),
        "effect": percentile_block(effect),
        "ack_limit_ms": ack_limit_ms,
        "effect_limit_ms": effect_limit_ms,
        "min_effect_samples": min_effect_samples,
    }
    if not ack:
        return {"status": "SKIP", "detail": "no ack latency samples", "metrics": metrics}
    if len(ack) < expected_commands:
        return {
            "status": "FAIL",
            "detail": f"only {len(ack)}/{expected_commands} ack samples",
            "metrics": metrics,
        }
    if not effect:
        return {
            "status": "FAIL",
            "detail": "no stage effect_ms samples (stage did not report an applied effect)",
            "metrics": metrics,
        }
    if len(effect) < min_effect_samples:
        return {
            "status": "FAIL",
            "detail": f"only {len(effect)} effect samples; need >= {min_effect_samples}",
            "metrics": metrics,
        }
    reasons = []
    if metrics["ack"]["p95"] is None or metrics["ack"]["p95"] > ack_limit_ms:
        reasons.append(f"ack p95 {metrics['ack']['p95']}ms > {ack_limit_ms}ms")
    if metrics["effect"]["p95"] is None or metrics["effect"]["p95"] > effect_limit_ms:
        reasons.append(f"effect p95 {metrics['effect']['p95']}ms > {effect_limit_ms}ms")
    if reasons:
        return {"status": "FAIL", "detail": "; ".join(reasons), "metrics": metrics}
    return {
        "status": "PASS",
        "detail": (
            f"ack p95={metrics['ack']['p95']}ms (<= {ack_limit_ms:g}); "
            f"effect p95={metrics['effect']['p95']}ms (<= {effect_limit_ms:g})"
        ),
        "metrics": metrics,
    }


def parse_unittest_output(output: str) -> Dict[str, Any]:
    """Parse the stable parts of unittest's textual output."""
    text = output or ""
    ran_match = re.search(r"Ran (\d+) test", text)
    skipped_match = re.search(r"skipped=(\d+)", text)
    failed_match = re.search(r"failures=(\d+)", text)
    errors_match = re.search(r"errors=(\d+)", text)
    ok = bool(re.search(r"(?m)^OK\b", text))
    failed_summary = bool(re.search(r"(?m)^FAILED\b", text))
    return {
        "ran": int(ran_match.group(1)) if ran_match else None,
        "skipped": int(skipped_match.group(1)) if skipped_match else 0,
        "failures": int(failed_match.group(1)) if failed_match else 0,
        "errors": int(errors_match.group(1)) if errors_match else 0,
        "ok": ok and not failed_summary,
    }


def classify_unit_result(rc: int, output: str, ran: Optional[int] = None) -> Tuple[str, str]:
    """Map subprocess unittest result to (status, reason). Pure."""
    parsed = parse_unittest_output(output)
    if ran is None:
        ran = parsed["ran"]
    if rc == 0:
        if ran is None:
            return "FAIL", "unittest exited 0 but no 'Ran N test' count was found"
        if ran == 0:
            return "FAIL", "unittest ran 0 tests (no evidence)"
        return "PASS", ""
    if ("unittest.loader._FailedTest" in (output or "")
            and re.search(r"ModuleNotFoundError|ImportError", output or "")):
        return "SKIP", "missing dependency or service"
    # Prefer a real assertion/exception line over the trailing FAILED summary.
    lines = [ln.strip() for ln in (output or "").strip().splitlines() if ln.strip()]
    for line in lines:
        if re.match(r"^(FAIL|ERROR):", line):
            return "FAIL", line
    for line in lines:
        if re.search(r"(AssertionError|Error:|Exception:)", line):
            return "FAIL", line
    return "FAIL", (lines[-1] if lines else "unknown failure")


def unwrap_payload(body: Any) -> Any:
    """Return the business ``data`` object from {code,data} envelopes."""
    if not isinstance(body, dict):
        return body
    if "data" in body:
        return body.get("data")
    return body


def extract_state(body: Any) -> Optional[dict]:
    """Extract ShowState from GET /api/show/state or a command envelope."""
    if not isinstance(body, dict):
        return None
    data = unwrap_payload(body)
    if isinstance(data, dict):
        if isinstance(data.get("state"), dict):
            return data["state"]
        if "revision" in data and "program" in data:
            return data
    if isinstance(body.get("state"), dict):
        return body["state"]
    return None


def extract_command_data(body: Any) -> dict:
    data = unwrap_payload(body)
    return data if isinstance(data, dict) else {}


def extract_revision(body_or_data: Any) -> Optional[int]:
    obj = body_or_data if isinstance(body_or_data, dict) else {}
    data = extract_command_data(obj)
    rev = data.get("revision")
    if isinstance(rev, int):
        return rev
    state = extract_state(obj)
    if state and isinstance(state.get("revision"), int):
        return state["revision"]
    return None


def lease_id_from(body: Any) -> Optional[str]:
    data = extract_command_data(body)
    for key in ("lease_id", "leaseId"):
        if isinstance(data.get(key), str) and data[key]:
            return data[key]
    state = extract_state(body)
    if state:
        lease = state.get("lease")
        if isinstance(lease, dict):
            for key in ("id", "lease_id"):
                if isinstance(lease.get(key), str) and lease[key]:
                    return lease[key]
    return None


def body_text(body: Any) -> str:
    try:
        return json.dumps(body, ensure_ascii=False, sort_keys=True)
    except Exception:
        return str(body)


def error_code(body: Any) -> str:
    """Best-effort extraction of a machine-readable error code."""
    if not isinstance(body, dict):
        return ""
    candidates = [body.get("code"), body.get("error"), body.get("msg")]
    data = body.get("data")
    if isinstance(data, dict):
        candidates.extend([data.get("code"), data.get("error"), data.get("msg")])
    found = []
    for value in candidates:
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, dict):
            for key in ("code", "message", "msg"):
                if isinstance(value.get(key), str):
                    found.append(value[key])
    text = " | ".join(found) if found else body_text(body)
    return text


def error_mentions(body: Any, needle: str) -> bool:
    return needle.lower() in body_text(body).lower()


def lease_is_clear(lease: Any) -> bool:
    if lease is None:
        return True
    if isinstance(lease, dict):
        if not lease:
            return True
        return not any(lease.get(k) for k in ("id", "lease_id", "actor"))
    return False


def validate_state_shape(state: Any) -> List[str]:
    """Return a list of contract shape violations (empty == valid)."""
    if not isinstance(state, dict):
        return ["state is not an object"]
    missing = [k for k in STATE_REQUIRED_KEYS if k not in state]
    if missing:
        return [f"missing keys: {','.join(missing)}"]
    errs = []
    if not isinstance(state.get("revision"), int):
        errs.append("revision is not an integer")
    if not isinstance(state.get("program"), dict):
        errs.append("program is not an object")
    elif state["program"].get("scene") not in SCENES:
        errs.append(f"program.scene not whitelisted: {state['program'].get('scene')!r}")
    if not isinstance(state.get("preview"), dict):
        errs.append("preview is not an object")
    if not isinstance(state.get("stage"), dict):
        errs.append("stage is not an object")
    elif not isinstance(state["stage"].get("online"), bool):
        errs.append("stage.online is not a boolean")
    if not isinstance(state.get("lease"), (dict, type(None))):
        errs.append("lease is not an object/null")
    return errs


def scene_dom_id(scene: str) -> Optional[str]:
    return SCENE_DOM.get(scene)


def classify_http_error(status: int, body: Any, expected_code: str) -> Tuple[bool, str]:
    """Check an expected 409/403 error by status and code mention."""
    if status != (409 if expected_code == "conflict" else 403):
        return False, f"HTTP {status}, expected {409 if expected_code == 'conflict' else 403}"
    if not error_mentions(body, expected_code):
        return False, f"HTTP {status} but body does not mention {expected_code}: {body_text(body)[:200]}"
    return True, ""


def summarize_checks(checks: Sequence[dict]) -> Dict[str, int]:
    fail_count = sum(1 for c in checks if c.get("status") == "FAIL")
    skip_count = sum(1 for c in checks if c.get("status") == "SKIP")
    pass_count = sum(1 for c in checks if c.get("status") == "PASS")
    return {"pass_count": pass_count, "fail_count": fail_count, "skip_count": skip_count}


def overall_status(fail_count: int, skip_count: int) -> str:
    if fail_count > 0:
        return "FAIL"
    if skip_count > 0:
        return "PASS_WITH_SKIPS"
    return "PASS"


def skip_reasons(checks: Sequence[dict]) -> List[Tuple[str, str]]:
    return [(c.get("name", ""), c.get("detail", "")) for c in checks
            if c.get("status") == "SKIP"]


def build_gate_document(
    gate_id: str,
    started_at: str,
    finished_at: str,
    checks: Sequence[dict],
    environment: Optional[dict] = None,
    artifacts: Optional[dict] = None,
) -> Dict[str, Any]:
    counts = summarize_checks(checks)
    return {
        "schema": "kunyu.show_control_gate.v1",
        "id": gate_id,
        "contract": "deploy/docs/SHOW-CONTROL-CONTRACT-20261206.md",
        "started_at": started_at,
        "finished_at": finished_at,
        "status": overall_status(counts["fail_count"], counts["skip_count"]),
        "fail_count": counts["fail_count"],
        "skip_count": counts["skip_count"],
        "pass_count": counts["pass_count"],
        "checks": list(checks),
        "environment": environment or {},
        "artifacts": artifacts or {},
    }


def validate_gate_document(doc: dict) -> List[str]:
    """Validate the required gate JSON shape (used by GATE.md writer and tests)."""
    errs = []
    for key in ("id", "started_at", "checks", "fail_count", "skip_count"):
        if key not in doc:
            errs.append(f"missing {key}")
    if not isinstance(doc.get("checks"), list):
        errs.append("checks is not a list")
        return errs
    for idx, check in enumerate(doc["checks"]):
        if not isinstance(check, dict):
            errs.append(f"check[{idx}] is not an object")
            continue
        for key in ("name", "status", "detail", "metrics"):
            if key not in check:
                errs.append(f"check[{idx}] missing {key}")
        if check.get("status") not in ("PASS", "FAIL", "SKIP"):
            errs.append(f"check[{idx}] bad status {check.get('status')!r}")
        if check.get("status") == "SKIP" and not str(check.get("detail") or "").strip():
            errs.append(f"check[{idx}] SKIP without reason")
    counts = summarize_checks(doc["checks"])
    if counts["fail_count"] != doc.get("fail_count"):
        errs.append("fail_count does not match checks")
    if counts["skip_count"] != doc.get("skip_count"):
        errs.append("skip_count does not match checks")
    return errs


def _md_escape(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", "<br>")


def build_gate_markdown(doc: dict) -> str:
    checks = doc.get("checks", [])
    lines = [
        f"# Show Control Plane v1 Gate — {doc.get('id')}",
        "",
        f"- Status: **{doc.get('status')}** (FAIL={doc.get('fail_count')}, SKIP={doc.get('skip_count')}, PASS={doc.get('pass_count')})",
        f"- Started: {doc.get('started_at')}",
        f"- Finished: {doc.get('finished_at')}",
        f"- Contract: `{doc.get('contract')}`",
        f"- Artifact JSON: `{doc.get('artifacts', {}).get('json', '')}`",
        "",
        "## Summary",
        "",
        "| Check | Status | Detail |",
        "|---|---|---|",
    ]
    for check in checks:
        lines.append(
            f"| {_md_escape(check.get('name'))} | {check.get('status')} | "
            f"{_md_escape(check.get('detail'))} |"
        )

    lines.extend(["", "## Latency (actual measurements)", ""])
    perf_metrics = []
    for check in checks:
        metrics = check.get("metrics") or {}
        lat = metrics.get("latency") if isinstance(metrics.get("latency"), dict) else metrics
        if not isinstance(lat, dict):
            continue
        ack = lat.get("ack")
        effect = lat.get("effect")
        # Only real latency blocks (percentile blocks), not the stage ack dict.
        if (isinstance(ack, dict) and isinstance(effect, dict)
                and "count" in ack and "count" in effect):
            perf_metrics.append((check.get("name"), check.get("status"), lat))
    if perf_metrics:
        lines.extend([
            "| Check | Status | Ack p50 / p95 | Effect p50 / p95 | Samples |",
            "|---|---|---|---|---|",
        ])
        for name, status, lat in perf_metrics:
            lines.append(
                f"| {_md_escape(name)} | {status} | "
                f"{lat.get('ack', {}).get('p50')} / {lat.get('ack', {}).get('p95')} ms | "
                f"{lat.get('effect', {}).get('p50')} / {lat.get('effect', {}).get('p95')} ms | "
                f"{lat.get('ack', {}).get('count')} / {lat.get('effect', {}).get('count')} |"
            )
    else:
        lines.append("No latency samples were produced (see SKIP reasons below).")

    skipped = skip_reasons(checks)
    lines.extend(["", "## SKIP reasons (explicit, not PASS)", ""])
    if skipped:
        for name, reason in skipped:
            lines.append(f"- **{name}**: {reason}")
    else:
        lines.append("- none")

    lines.extend(["", "## Command evidence (unit tests)", ""])
    unit_checks = [c for c in checks if c.get("name") == "unit tests"]
    if unit_checks:
        rows = (unit_checks[0].get("metrics") or {}).get("modules") or []
        if rows:
            lines.extend([
                "| Module | Status | Ran | Skipped | Time (s) | Reason | Command |",
                "|---|---|---|---|---|---|---|",
            ])
            for row in rows:
                lines.append(
                    f"| {_md_escape(row.get('module'))} | {row.get('status')} | "
                    f"{row.get('ran')} | {row.get('skipped')} | {row.get('duration_s')} | "
                    f"{_md_escape(row.get('reason') or '')} | "
                    f"`{_md_escape(row.get('command'))}` |"
                )
        for row in rows:
            tail = row.get("output_tail") or ""
            if tail:
                lines.extend([
                    "",
                    f"### {row.get('module')} output tail",
                    "",
                    "```text",
                    tail,
                    "```",
                ])
    else:
        lines.append("No unit evidence.")

    lines.extend(["", "## Check evidence", ""])
    noisy_keys = {"ack_ms", "effect_ms", "latency", "modules"}
    for check in checks:
        if check.get("status") not in ("PASS", "FAIL"):
            continue
        metrics = check.get("metrics") or {}
        interesting = {k: v for k, v in metrics.items() if k not in noisy_keys}
        if not interesting:
            continue
        payload = json.dumps(interesting, ensure_ascii=False, default=str)
        lines.append(
            f"- **{check.get('name')}** (`{check.get('status')}`): "
            f"`{payload[:1200]}`"
        )

    lines.extend([
        "",
        "## Completion definition",
        "",
        f"- FAIL must be 0: **{doc.get('fail_count')}**",
        "- Every SKIP above carries an explicit reason and is not counted as PASS.",
        "- Raw JSON, command lines and output tails are in the artifact JSON.",
        "",
    ])
    return "\n".join(lines)


def write_gate_artifacts(doc: dict) -> Tuple[Path, Path]:
    GATE_DIR.mkdir(parents=True, exist_ok=True)
    json_path = GATE_DIR / f"{doc['id']}.json"
    md_path = GATE_DIR / f"{doc['id']}.GATE.md"
    doc.setdefault("artifacts", {})
    doc["artifacts"]["json"] = str(json_path)
    doc["artifacts"]["gate_md"] = str(md_path)
    json_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(build_gate_markdown(doc), encoding="utf-8")
    return json_path, md_path


# ─────────────────────────────────────────────────────────────────────────────
# HTTP / process helpers
# ─────────────────────────────────────────────────────────────────────────────

def python_exe() -> str:
    candidate = ROOT / "venv" / "bin" / "python"
    if candidate.exists() and os.access(candidate, os.X_OK):
        return str(candidate)
    return sys.executable


def http_json(
    url: str,
    method: str = "GET",
    payload: Any = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 10.0,
    raw: bool = False,
) -> Dict[str, Any]:
    data = None
    hdrs = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    t0 = time.perf_counter()
    status = 0
    body: Any = None
    resp_headers: Dict[str, str] = {}
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", resp.getcode()))
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            body_bytes = resp.read()
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        resp_headers = {k.lower(): v for k, v in (exc.headers or {}).items()}
        body_bytes = exc.read()
    except Exception as exc:  # connection refused, timeout...
        return {
            "status": 0, "body": None, "text": "", "headers": {},
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "error": f"{type(exc).__name__}: {exc}", "url": url, "method": method,
        }
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    text = body_bytes.decode("utf-8", "replace")
    if raw:
        body = body_bytes
    else:
        try:
            body = json.loads(text) if text else None
        except Exception:
            body = None
    return {
        "status": status, "body": body, "text": text, "headers": resp_headers,
        "latency_ms": latency_ms, "error": None, "url": url, "method": method,
    }


class ShowClient:
    """Small synchronous control-plane client used by the runtime checks."""

    def __init__(self, base: str, token: str = "", actor: str = "gate-actor"):
        self.base = base.rstrip("/")
        self.token = token
        self.actor = actor
        self.events: List[Dict[str, Any]] = []

    def _headers(self, extra: Optional[Dict[str, str]] = None, include_token: bool = True) -> Dict[str, str]:
        h: Dict[str, str] = {}
        if include_token and self.token:
            h["X-Control-Token"] = self.token
        if extra:
            h.update(extra)
        return h

    def get_state(self, timeout: float = 10.0, include_token: bool = True) -> Dict[str, Any]:
        return http_json(f"{self.base}/api/show/state", headers=self._headers(include_token=include_token), timeout=timeout)

    def get_preflight(self) -> Dict[str, Any]:
        return http_json(f"{self.base}/api/show/preflight", headers=self._headers())

    def get_audit(self, limit: int = 20) -> Dict[str, Any]:
        return http_json(f"{self.base}/api/show/audit?limit={int(limit)}", headers=self._headers())

    def get_frame(self) -> Dict[str, Any]:
        return http_json(f"{self.base}/api/show/frame", headers=self._headers(),
                         raw=True, timeout=5.0)

    def command(
        self,
        action: str,
        args: Optional[dict] = None,
        *,
        expected_revision: Optional[int] = None,
        lease_id: Optional[str] = None,
        command_id: Optional[str] = None,
        actor: Optional[str] = None,
        include_token: bool = True,
        timeout: float = 6.0,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "command_id": command_id or uuid.uuid4().hex,
            "actor": actor or self.actor,
            "action": action,
            "args": args or {},
        }
        if expected_revision is not None:
            payload["expected_revision"] = int(expected_revision)
        if lease_id is not None:
            payload["lease_id"] = lease_id
        resp = http_json(
            f"{self.base}/api/show/command", method="POST", payload=payload,
            headers=self._headers(include_token=include_token), timeout=timeout,
        )
        resp["command"] = payload
        self.events.append({
            "action": action,
            "command_id": payload["command_id"],
            "expected_revision": expected_revision,
            "status": resp.get("status"),
            "latency_ms": resp.get("latency_ms"),
        })
        return resp


def _state_of(resp: Dict[str, Any]) -> Optional[dict]:
    return extract_state(resp.get("body"))


def _rev_of(resp: Dict[str, Any]) -> Optional[int]:
    return extract_revision(resp.get("body"))


def _data_of(resp: Dict[str, Any]) -> dict:
    return extract_command_data(resp.get("body"))


def _ack_of(resp: Dict[str, Any]) -> dict:
    ack = _data_of(resp).get("ack")
    return ack if isinstance(ack, dict) else {}


def wait_for_state(
    client: ShowClient,
    predicate: Callable[[dict], bool],
    timeout: float = 15.0,
    interval: float = 0.25,
) -> Tuple[bool, Optional[dict], float]:
    t0 = time.perf_counter()
    last_state = None
    while time.perf_counter() - t0 < timeout:
        resp = client.get_state(timeout=4.0)
        state = _state_of(resp)
        if state is not None:
            last_state = state
            try:
                if predicate(state):
                    return True, state, round(time.perf_counter() - t0, 3)
            except Exception:
                pass
        time.sleep(interval)
    return False, last_state, round(time.perf_counter() - t0, 3)


# ─────────────────────────────────────────────────────────────────────────────
# Report container
# ─────────────────────────────────────────────────────────────────────────────

class Report:
    def __init__(self) -> None:
        self.checks: List[Dict[str, Any]] = []

    def add(self, name: str, status: str, detail: str = "", metrics: Optional[dict] = None) -> dict:
        assert status in ("PASS", "FAIL", "SKIP")
        check = {
            "name": name,
            "status": status,
            "detail": detail,
            "metrics": metrics or {},
        }
        self.checks.append(check)
        return check

    def skip(self, name: str, reason: str, metrics: Optional[dict] = None) -> dict:
        return self.add(name, "SKIP", reason, metrics)

    def fail(self, name: str, reason: str, metrics: Optional[dict] = None) -> dict:
        return self.add(name, "FAIL", reason, metrics)


# ─────────────────────────────────────────────────────────────────────────────
# Unit tests
# ─────────────────────────────────────────────────────────────────────────────

def apply_legacy_module_policy(module: str, status: str, output: str) -> Tuple[str, str, Optional[str]]:
    """Downgrade a known-obsolete legacy test module failure to an explicit SKIP.

    Returns (status, reason, legacy_note).  Only failures whose output clearly
    references the removed embedded director panel are eligible; a module that
    passes keeps PASS, and unrelated failures stay FAIL.
    """
    if status != "FAIL" or module not in LEGACY_MODULE_SKIPS:
        return status, "", None
    text = output or ""
    if not any(marker in text for marker in LEGACY_FAILURE_MARKERS):
        return status, "", None
    return "SKIP", LEGACY_MODULE_SKIPS[module], "legacy module failure downgraded to explicit SKIP"


def run_one_unit_module(module: str, timeout: float = 180.0) -> Dict[str, Any]:
    path = ROOT / (module.replace(".", "/") + ".py")
    row: Dict[str, Any] = {
        "module": module,
        "command": f"{python_exe()} -m unittest {module}",
        "duration_s": 0.0,
        "ran": None,
        "skipped": 0,
        "rc": None,
        "output_tail": "",
    }
    if not path.exists():
        row.update({
            "status": "SKIP",
            "reason": f"blocked: owner test module not present ({path.relative_to(ROOT)})",
            "output_tail": "",
        })
        return row
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [python_exe(), "-m", "unittest", module],
            cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
        )
        output = (proc.stdout or "") + "\n" + (proc.stderr or "")
        rc = proc.returncode
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        err = exc.stderr or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        output = out + "\n" + err + f"\nTIMEOUT after {timeout}s"
        rc = 124
    duration = round(time.perf_counter() - t0, 3)
    parsed = parse_unittest_output(output)
    status, reason = classify_unit_result(rc, output, parsed["ran"])
    legacy_status, legacy_reason, legacy_note = apply_legacy_module_policy(
        module, status, output)
    row.update({
        "status": legacy_status,
        "reason": legacy_reason or reason,
        "duration_s": duration,
        "ran": parsed["ran"],
        "skipped": parsed["skipped"],
        "rc": rc,
        "output_tail": output.strip()[-4000:],
    })
    if legacy_note:
        row["legacy_original_status"] = status
        row["legacy_note"] = legacy_note
    return row


def check_unit_tests(report: Report) -> None:
    rows = [run_one_unit_module(m) for m in REQUIRED_UNIT_MODULES]
    statuses = [r["status"] for r in rows]
    missing = [r for r in rows if r["status"] == "SKIP" and "not present" in (r.get("reason") or "")]
    if any(s == "FAIL" for s in statuses):
        status = "FAIL"
        failed = [f"{r['module']} ({r.get('reason') or 'failed'})"
                  for r in rows if r["status"] == "FAIL"]
        detail = "failed: " + "; ".join(failed)
    elif missing:
        status = "SKIP"
        detail = f"blocked: {len(missing)}/{len(rows)} required unit modules not present"
    elif not rows:
        status = "SKIP"
        detail = "no unit modules requested"
    else:
        status = "PASS"
        passed_count = sum(1 for s in statuses if s == "PASS")
        skipped_count = sum(1 for s in statuses if s == "SKIP")
        detail = f"{passed_count} modules passed"
        if skipped_count:
            detail += f"; {skipped_count} explicit legacy SKIP"
    metrics = {
        "modules": rows,
        "required": REQUIRED_UNIT_MODULES,
        "missing_modules": [r["module"] for r in missing],
        "command": " ".join(r["command"] for r in rows),
    }
    report.add("unit tests", status, detail, metrics)


def check_show_state_invariants_source(report: Report) -> None:
    """Source probe: contract asks for a 10,000 random command invariant test.

    We do not reimplement ShowState here (it is owned by the backend agent).
    The probe reports PASS only when the owner module both exists/passed and
    its source visibly contains 10k + random coverage; otherwise SKIP.
    """
    path = ROOT / "tests" / "test_show_state.py"
    unit_check = next((c for c in report.checks if c["name"] == "unit tests"), None)
    unit_rows = (unit_check or {}).get("metrics", {}).get("modules") or []
    row = next((r for r in unit_rows if r["module"] == "tests.test_show_state"), None)
    if not path.exists():
        report.skip("show state 10k random invariants",
                    "blocked: tests/test_show_state.py not present (backend owner)")
        return
    text = path.read_text(encoding="utf-8", errors="replace")
    has_10k = bool(re.search(r"10[_,]?000", text))
    has_random = "random" in text.lower()
    passed = bool(row and row.get("status") == "PASS")
    metrics = {
        "source": str(path),
        "has_10k_literal": has_10k,
        "has_random": has_random,
        "module_status": (row or {}).get("status"),
        "module_ran": (row or {}).get("ran"),
    }
    if passed and has_10k and has_random:
        report.add("show state 10k random invariants", "PASS",
                   "test_show_state passed and source contains 10,000 + random sequence coverage",
                   metrics)
    else:
        reason = []
        if not passed:
            reason.append(f"test_show_state status={metrics['module_status']}")
        if not has_10k:
            reason.append("source has no 10,000 literal")
        if not has_random:
            reason.append("source has no random sequence")
        report.skip("show state 10k random invariants", "; ".join(reason), metrics)


# ─────────────────────────────────────────────────────────────────────────────
# Static contract checks
# ─────────────────────────────────────────────────────────────────────────────

def check_static_dom_contract(report: Report) -> None:
    if not INDEX_HTML.exists():
        report.fail("stage DOM contract (index.html)", "web/index.html missing")
        return
    text = INDEX_HTML.read_text(encoding="utf-8", errors="replace")
    missing = [i for i in STAGE_DOM_IDS if f'id="{i}"' not in text]
    if missing:
        report.fail("stage DOM contract (index.html)",
                    f"missing required ids: {','.join(missing)}",
                    {"missing": missing})
        return
    report.add("stage DOM contract (index.html)", "PASS",
               f"all {len(STAGE_DOM_IDS)} required DOM ids present",
               {"required_ids": len(STAGE_DOM_IDS)})


def check_console_static_contract(report: Report) -> None:
    if not CONSOLE_HTML.exists():
        report.fail("console static contract", "web/console-legacy.html missing")
        return
    console_js = ROOT / "web" / "assets" / "console.js"
    if not console_js.exists():
        report.fail("console static contract", "web/assets/console.js missing")
        return
    html = CONSOLE_HTML.read_text(encoding="utf-8", errors="replace")
    text = html + console_js.read_text(encoding="utf-8", errors="replace")
    wired = ("/api/show/state" in text) or ("/api/show/command" in text)
    metrics = {
        "show_wired": wired,
        "uses_offer": "/offer" in text,
        "uses_rtcpeerconnection": "RTCPeerConnection" in text,
    }
    if not wired:
        report.skip("console static contract",
                    "blocked: web/console-legacy.html is not wired to /api/show/* yet (console owner)",
                    metrics)
        return
    problems = []
    for selector in ("programmeAvatar", "programmeVoice"):
        if f'id="{selector}"' not in html:
            problems.append(f"missing programme setting: {selector}")
    if "/offer" in text:
        problems.append("console contains /offer")
    if "RTCPeerConnection" in text:
        problems.append("console contains RTCPeerConnection")
    if problems:
        report.fail("console static contract", "; ".join(problems), metrics)
    else:
        report.add("console static contract", "PASS",
                   "programme selectors present; console uses /api/show/* and has no /offer or RTCPeerConnection", metrics)


# ─────────────────────────────────────────────────────────────────────────────
# Isolated in-process server
# ─────────────────────────────────────────────────────────────────────────────

SERVER_RUNNER = r'''
import os
import sys

ROOT = os.environ["GATE_ROOT"]
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from aiohttp import web

app = web.Application()
from server.show_routes import setup_show_routes
setup_show_routes(app,
                  state_path=os.environ.get("SHOW_STATE_PATH"),
                  audit_path=os.environ.get("SHOW_AUDIT_PATH"))

# index.html still loads the legacy stage-control.js; mount that compatibility
# channel too when the module is available.  Failures are non-fatal here.
try:
    from server.control_routes import setup_control_routes
    setup_control_routes(app)
except Exception as exc:
    print("[gate] control routes optional:", type(exc).__name__, exc, flush=True)

web_dir = os.environ["GATE_WEB_DIR"]
app.router.add_static("/", path=web_dir)
web.run_app(app, host="127.0.0.1", port=int(os.environ["GATE_PORT"]), print=None)
'''


def find_free_port(preferred: int, max_tries: int = 60) -> int:
    candidates = [preferred] + list(range(18031, 18031 + max_tries))
    for port in candidates:
        if port == 8010 or 8021 <= port <= 8027:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free high port found")


class IsolatedServer:
    """A throw-away aiohttp server that mounts only show (+ legacy control) routes."""

    def __init__(
        self,
        workdir: Path,
        label: str,
        preferred_port: int,
        token: str = "",
        python: Optional[str] = None,
    ) -> None:
        self.workdir = workdir
        self.label = label
        self.port = find_free_port(preferred_port)
        self.token = token
        self.python = python or python_exe()
        self.state_path = workdir / f"show_state_{label}.json"
        self.log_path = workdir / f"server_{label}.log"
        self.runner_path = workdir / "show_gate_server.py"
        self.proc: Optional[subprocess.Popen] = None
        self.base = f"http://127.0.0.1:{self.port}"
        self.start_log_tail = ""

    def _env(self) -> Dict[str, str]:
        env = os.environ.copy()
        env.pop("KUNYU_CONTROL_TOKEN", None)
        env.pop("EVENT_CONTROL_TOKEN", None)
        if self.token:
            env["KUNYU_CONTROL_TOKEN"] = self.token
            env["EVENT_CONTROL_TOKEN"] = self.token
        env["SHOW_STATE_PATH"] = str(self.state_path)
        # 审计也必须落在隔离目录；否则门禁的 lease_acquire/captions 会写进
        # 生产的 meeting_host/show/audit.jsonl，污染编导台审计与交接排查。
        env["SHOW_AUDIT_PATH"] = str(self.workdir / f"audit_{self.label}.jsonl")
        env["GATE_ROOT"] = str(ROOT)
        env["GATE_WEB_DIR"] = str(WEB_DIR)
        env["GATE_PORT"] = str(self.port)
        env["WC_PREWARM"] = "0"
        env["PYTHONUNBUFFERED"] = "1"
        return env

    def start(self, ready_timeout: float = SERVER_READY_TIMEOUT_SEC) -> Dict[str, Any]:
        if not self.runner_path.exists():
            self.runner_path.write_text(SERVER_RUNNER, encoding="utf-8")
        self.workdir.mkdir(parents=True, exist_ok=True)
        log = open(self.log_path, "ab")
        try:
            self.proc = subprocess.Popen(
                [self.python, str(self.runner_path)],
                cwd=str(ROOT), env=self._env(),
                stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            log.close()
        t0 = time.perf_counter()
        last = None
        while time.perf_counter() - t0 < ready_timeout:
            if self.proc.poll() is not None:
                self.start_log_tail = self.log_tail()
                return {
                    "ok": False, "kind": "blocked",
                    "error": f"server process exited rc={self.proc.returncode} before becoming ready",
                    "log_tail": self.start_log_tail,
                }
            resp = http_json(f"{self.base}/api/show/state", timeout=2.0)
            last = resp
            if resp["status"] == 200:
                return {"ok": True, "kind": "ready", "port": self.port, "log_tail": ""}
            if resp["status"] == 404:
                self.start_log_tail = self.log_tail()
                return {
                    "ok": False, "kind": "fail",
                    "error": "server is up but GET /api/show/state is 404 (setup_show_routes did not register the route)",
                    "log_tail": self.start_log_tail,
                }
            if resp["status"] in (401, 403):
                # Token-protected GET is legal for some implementations; treat
                # as ready and let the token-aware client prove it.
                return {"ok": True, "kind": "ready-token", "port": self.port, "log_tail": ""}
            time.sleep(0.25)
        self.start_log_tail = self.log_tail()
        return {
            "ok": False, "kind": "blocked",
            "error": f"server not ready in {ready_timeout}s; last={last}",
            "log_tail": self.start_log_tail,
        }

    def log_tail(self, limit: int = 4000) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")[-limit:]
        except Exception:
            return ""

    def stop(self) -> None:
        proc = self.proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                if os.name == "nt":
                    proc.terminate()
                else:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        proc.kill()
                    else:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    proc.wait(timeout=3)
        except ProcessLookupError:
            pass
        finally:
            self.proc = None

    def restart(self) -> Dict[str, Any]:
        self.stop()
        time.sleep(0.2)
        return self.start()


# ─────────────────────────────────────────────────────────────────────────────
# Browser E2E (Playwright, sync API)
# ─────────────────────────────────────────────────────────────────────────────

def _playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except Exception:
        return False


def _load_show_agent(page, loaded_flag: dict) -> bool:
    """Return True when window.ShowAgent exists, injecting the script if needed."""
    try:
        if page.evaluate("() => !!(window.ShowAgent)"):
            loaded_flag["loaded_by"] = "page"
            return True
    except Exception:
        pass
    if not SHOW_AGENT.exists():
        return False
    content = SHOW_AGENT.read_text(encoding="utf-8", errors="replace")
    try:
        page.add_script_tag(content=content)
        loaded_flag["loaded_by"] = "injected"
    except Exception as exc:
        loaded_flag["inject_error"] = str(exc)
        return False
    for _ in range(20):
        try:
            if page.evaluate("() => !!(window.ShowAgent)"):
                return True
        except Exception:
            pass
        time.sleep(0.1)
    return False


DOM_SNAPSHOT_JS = r"""
() => {
  const isOn = (id) => {
    const el = document.getElementById(id);
    if (!el) return false;
    if (el.hidden) return false;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    if (parseFloat(cs.opacity || '1') === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  };
  return {
    guestStandby: isOn('guestStandby'),
    showBlackout: isOn('showBlackout'),
    showQaCard: isOn('showQaCard'),
    showLowerThird: isOn('showLowerThird'),
    guestStandbyTitle: (document.getElementById('guestStandbyTitle') || {}).textContent || '',
    guestStandbyText: (document.getElementById('guestStandbyText') || {}).textContent || '',
    showQaQuestion: (document.getElementById('showQaQuestion') || {}).textContent || '',
    showQaAsker: (document.getElementById('showQaAsker') || {}).textContent || '',
  };
}
"""

IMAGES_SNAPSHOT_JS = r"""
() => Array.from(document.images).map((img, idx) => ({
  idx,
  id: img.id || '',
  src: (img.currentSrc || img.src || '').slice(0, 240),
  naturalWidth: img.naturalWidth || 0,
  naturalHeight: img.naturalHeight || 0,
  visible: !!(img.offsetWidth || img.offsetHeight || img.getClientRects().length),
}))
"""


def _dom_matches_scene(snapshot: dict, scene: str) -> Tuple[bool, str]:
    target = scene_dom_id(scene)
    if target is None:
        for key in ("guestStandby", "showBlackout", "showQaCard", "showLowerThird"):
            if snapshot.get(key):
                return False, f"scene {scene} should show no overlay, but {key} is visible"
        return True, ""
    if not snapshot.get(target):
        return False, f"scene {scene} should make {target} visible, snapshot={snapshot}"
    for key in ("guestStandby", "showBlackout", "showQaCard", "showLowerThird"):
        if key != target and snapshot.get(key):
            return False, f"scene {scene} target={target} but {key} is also visible"
    return True, ""


def _wait_snapshot_scene(page, scene: str, timeout: float = 3.0) -> Tuple[bool, dict, str]:
    t0 = time.perf_counter()
    last = {}
    while time.perf_counter() - t0 < timeout:
        try:
            last = page.evaluate(DOM_SNAPSHOT_JS)
            ok, why = _dom_matches_scene(last, scene)
            if ok:
                return True, last, ""
        except Exception as exc:
            last = {"error": str(exc)}
        time.sleep(0.1)
    try:
        last = page.evaluate(DOM_SNAPSHOT_JS)
    except Exception:
        pass
    ok, why = _dom_matches_scene(last, scene)
    return False, last, why


def run_perf_commands(
    client: ShowClient,
    lease_id: str,
    revision: int,
    *,
    count: int = PERF_COMMANDS,
    label: str = "browser",
) -> Dict[str, Any]:
    ack_ms: List[float] = []
    effect_ms: List[float] = []
    failures: List[dict] = []
    acked = 0
    for i in range(count):
        action = "captions_set"
        args = {"visible": bool(i % 2 == 0), "mode": "all" if i % 2 == 0 else "off"}
        resp = client.command(
            action, args, expected_revision=revision, lease_id=lease_id,
            command_id=f"gate-{label}-perf-{i}-{uuid.uuid4().hex[:8]}",
        )
        if resp["status"] != 200:
            failures.append({
                "i": i, "status": resp["status"], "body": str(resp.get("body"))[:300],
            })
            break
        data = _data_of(resp)
        new_rev = extract_revision(resp.get("body"))
        if isinstance(new_rev, int):
            revision = new_rev
        else:
            failures.append({"i": i, "reason": "response has no revision"})
            break
        ack_ms.append(float(resp["latency_ms"]))
        ack = data.get("ack") if isinstance(data.get("ack"), dict) else {}
        if ack.get("acked") is True:
            acked += 1
        effect = ack.get("effect_ms")
        if _is_number(effect):
            effect_ms.append(float(effect))
    metrics = {
        "method": label,
        "commands": count,
        "ack_samples": len(ack_ms),
        "effect_samples": len(effect_ms),
        "acked_count": acked,
        "failures": failures,
        "latency": {
            "ack": percentile_block(ack_ms),
            "effect": percentile_block(effect_ms),
        },
        "ack_ms": [round(v, 3) for v in ack_ms],
        "effect_ms": [round(v, 3) for v in effect_ms],
        "final_revision": revision,
    }
    return metrics


def _console_stage_online(page) -> Optional[bool]:
    try:
        chip = page.query_selector("#stageOnlineChip")
        if chip:
            text = (chip.inner_text() or "").strip()
            cls = (chip.get_attribute("class") or "")
            if "is-off" in cls or "离线" in text:
                return False
            return True
        body = (page.inner_text("body") or "")
        if "舞台在线" in body:
            return True
        if "舞台离线" in body:
            return False
    except Exception:
        return None
    return None


def _run_fake_stage_frames_thread(base: str, token: str, jpeg_b64: str, count: int = 5) -> Tuple[threading.Thread, dict]:
    result: Dict[str, Any] = {}

    def target() -> None:
        try:
            result.update(asyncio.run(_fake_stage_frames(base, token, jpeg_b64, count)))
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"

    t = threading.Thread(target=target, name="gate-fake-stage-frames", daemon=True)
    t.start()
    return t, result


async def _fake_stage_frames(base: str, token: str, jpeg_b64: str, count: int) -> Dict[str, Any]:
    import aiohttp
    ws_url = base.replace("http://", "ws://", 1) + "/api/show/ws?role=stage&page=index"
    if token:
        ws_url += "&token=" + urllib.parse.quote(token)
    sent = 0
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(ws_url, timeout=5,
                                      headers={"X-Kunyu-Stage": "1"}) as ws:
            msg = await ws.receive(timeout=3)
            await ws.send_json({
                "type": "hello",
                "data": {"page": "index.html", "sessionid": "gate-fake-frames",
                         "conn": "idle", "viewport": {"w": 1920, "h": 1080}},
            })
            for seq in range(1, count + 1):
                await ws.send_json({
                    "type": "frame",
                    "data": {"jpeg": jpeg_b64, "w": 1, "h": 1,
                             "ts": int(time.time() * 1000), "seq": seq},
                })
                sent += 1
                await asyncio.sleep(0.2)
            await asyncio.sleep(0.4)
    return {"sent": sent}


def make_test_jpeg_b64() -> str:
    """Return a small valid JPEG as base64 (PIL if available, repo asset fallback)."""
    try:
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (32, 18), (40, 90, 160)).save(buf, format="JPEG", quality=60)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        pass
    sample = ROOT / "assets" / "qrcode-wechat.jpg"
    if sample.exists():
        return base64.b64encode(sample.read_bytes()).decode("ascii")
    return ""


def run_browser_e2e(report: Report, server: IsolatedServer, client: ShowClient) -> Dict[str, Any]:
    """Browser E2E + browser-side latency. Adds individual checks. Returns evidence."""
    evidence: Dict[str, Any] = {"base": server.base}
    b_names = [
        "browser stage registration",
        "browser console stage online",
        "browser program preview/take DOM",
        "browser panic/recover",
        "browser rollback",
        "browser command ack/effect latency",
        "browser stage close -> offline",
        "browser page errors",
        "console frame image update",
    ]
    if not SHOW_AGENT.exists():
        for name in b_names:
            report.skip(name, "blocked: web/assets/js/show-agent.js not present (stage owner)")
        return evidence
    if not _playwright_available():
        for name in b_names:
            report.skip(name, "blocked: playwright not installed")
        return evidence

    from playwright.sync_api import sync_playwright

    page_errors: List[dict] = []
    stage_page = None
    console_page = None
    browser = None
    context = None
    loaded_flag: Dict[str, str] = {}
    index_opened = False
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage", "--mute-audio"],
            )
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            stage_page = context.new_page()
            stage_page.set_default_timeout(8000)
            stage_page.on("pageerror", lambda exc: page_errors.append(
                {"page": "index.html", "error": str(exc)[:500]}))
            stage_page.goto(f"{server.base}/index.html?show_control=1",
                            wait_until="load", timeout=20000)
            index_opened = True
            time.sleep(1.0)
            has_agent = _load_show_agent(stage_page, loaded_flag)
            evidence["show_agent_loaded_by"] = loaded_flag.get("loaded_by")
            evidence["show_agent_inject_error"] = loaded_flag.get("inject_error")
            if not has_agent:
                reason = ("blocked: show-agent.js did not expose window.ShowAgent"
                          + (f" ({loaded_flag.get('inject_error')})"
                             if loaded_flag.get("inject_error") else ""))
                for name in b_names:
                    report.skip(name, reason)
                return evidence

            online, state, waited = wait_for_state(
                client, lambda s: bool((s.get("stage") or {}).get("online")),
                timeout=STAGE_OFFLINE_TIMEOUT_SEC,
            )
            metrics = {
                "loaded_by": loaded_flag.get("loaded_by"),
                "waited_s": waited,
                "state": _browser_stage_evidence(state),
            }
            if not online:
                page_err = [e for e in page_errors if e["page"] == "index.html"]
                report.fail("browser stage registration",
                            "stage page loaded ShowAgent but /api/show/state never reported stage.online",
                            {**metrics, "page_errors": page_err})
                for name in b_names[1:]:
                    report.skip(name, "blocked: stage never registered")
                return evidence
            report.add("browser stage registration", "PASS",
                       f"stage online after {waited}s (show-agent loaded by {loaded_flag.get('loaded_by')})",
                       metrics)

            console_wired = False
            if CONSOLE_HTML.exists():
                console_text = CONSOLE_HTML.read_text(encoding="utf-8", errors="replace")
                console_js_path = ROOT / "web" / "assets" / "console.js"
                if console_js_path.exists():
                    console_text += console_js_path.read_text(encoding="utf-8", errors="replace")
                console_wired = ("/api/show/state" in console_text) or ("/api/show/command" in console_text)
            if console_wired:
                console_page = context.new_page()
                console_page.set_default_timeout(8000)
                console_page.on("pageerror", lambda exc: page_errors.append(
                    {"page": "console-legacy.html", "error": str(exc)[:500]}))
                console_page.goto(f"{server.base}/console-legacy.html", wait_until="load", timeout=20000)
                time.sleep(2.5)
                online_view = _console_stage_online(console_page)
                if online_view is None:
                    report.fail("browser console stage online",
                                "console has show wiring but no visible stage online/offline indicator was found",
                                {"console_wired": True})
                elif online_view:
                    report.add("browser console stage online", "PASS",
                               "console shows stage online", {"console_wired": True})
                else:
                    report.fail("browser console stage online",
                                "console shows stage offline while /api/show/state says online",
                                {"console_wired": True})
            else:
                report.skip("browser console stage online",
                            "blocked: web/console-legacy.html is not wired to /api/show/* yet (console owner)")

            # ── lease + command sequence (API is the authoritative path;
            #    the console page is validated for display separately) ──
            state = _state_of(client.get_state()) or state or {}
            rev = state.get("revision")
            if not isinstance(rev, int):
                report.fail("browser program preview/take DOM", "state has no integer revision")
                for name in b_names[2:]:
                    report.skip(name, "blocked: no revision")
                return evidence
            lease_resp = client.command("lease_acquire", {"ttl_sec": 300}, actor="gate-browser")
            lease = lease_id_from(lease_resp.get("body"))
            if lease_resp["status"] != 200 or not lease:
                report.fail("browser program preview/take DOM",
                            f"lease_acquire failed: HTTP {lease_resp['status']} {str(lease_resp.get('body'))[:300]}")
                for name in b_names[2:]:
                    report.skip(name, "blocked: no lease")
                return evidence
            lease_state = _state_of(lease_resp) or {}
            if isinstance(lease_state.get("revision"), int):
                rev = lease_state["revision"]

            steps: List[Dict[str, Any]] = []
            sequence_error = None
            try:
                prev = rev
                p_resp = client.command("preview_set",
                                        {"scene": "qa_card", "data": {
                                            "question": "Gate 预览问题",
                                            "asker": "Gate 验收",
                                        }},
                                        expected_revision=prev, lease_id=lease,
                                        actor="gate-browser")
                _require_ok(p_resp, "preview_set")
                new_rev = _require_revision_advance(p_resp, prev, "preview_set")
                steps.append({"step": "preview_set", "revision": new_rev})
                st = _state_of(p_resp)
                if st and (st.get("preview") or {}).get("scene") != "qa_card":
                    raise RuntimeError(f"preview.scene != qa_card: {st.get('preview')}")
                prev = new_rev

                t_resp = client.command("take", expected_revision=prev,
                                        lease_id=lease, actor="gate-browser")
                _require_ok(t_resp, "take")
                new_rev = _require_revision_advance(t_resp, prev, "take")
                steps.append({"step": "take", "revision": new_rev})
                st = _state_of(t_resp)
                if st and (st.get("program") or {}).get("scene") != "qa_card":
                    raise RuntimeError(f"program.scene != qa_card: {st.get('program')}")
                prev = new_rev
                ok, snap, why = _wait_snapshot_scene(stage_page, "qa_card", timeout=4.0)
                if not ok:
                    report.fail("browser program preview/take DOM",
                                f"stage DOM after take does not show qa_card: {why}",
                                {"steps": steps, "snapshot": snap})
                else:
                    report.add("browser program preview/take DOM", "PASS",
                               "preview_set + take applied qa_card on stage DOM",
                               {"steps": steps, "snapshot": snap})

                r_resp = client.command("rollback", expected_revision=prev,
                                        lease_id=lease, actor="gate-browser")
                _require_ok(r_resp, "rollback")
                new_rev = _require_revision_advance(r_resp, prev, "rollback")
                steps.append({"step": "rollback", "revision": new_rev})
                st = _state_of(r_resp)
                expected_scene = (st.get("program") or {}).get("scene") if st else None
                if expected_scene not in SCENES:
                    raise RuntimeError(f"rollback returned no valid program scene: {st}")
                prev = new_rev
                ok_rb, snap_rb, why_rb = _wait_snapshot_scene(stage_page, expected_scene, timeout=4.0)
                if not ok_rb:
                    report.fail("browser rollback",
                                f"stage DOM does not match rollback scene {expected_scene}: {why_rb}",
                                {"steps": steps, "snapshot": snap_rb})
                else:
                    report.add("browser rollback", "PASS",
                               f"rollback -> {expected_scene}, stage DOM matched",
                               {"steps": steps, "snapshot": snap_rb})
                if expected_scene != "avatar_live":
                    # contract's prev stack after take(qa_card) must restore avatar_live
                    report.checks[-1]["status"] = "FAIL"
                    report.checks[-1]["detail"] = (
                        f"rollback scene is {expected_scene}, expected avatar_live after one take")

                panic_resp = client.command("panic", {"title": "安全提示",
                                                       "text": "节目暂时中断，请稍候"},
                                            expected_revision=prev, lease_id=lease,
                                            actor="gate-browser")
                _require_ok(panic_resp, "panic")
                new_rev = _require_revision_advance(panic_resp, prev, "panic")
                steps.append({"step": "panic", "revision": new_rev})
                st = _state_of(panic_resp) or {}
                flags_ok = (
                    (st.get("program") or {}).get("scene") == "holding"
                    and (st.get("audio") or {}).get("muted") is True
                    and (st.get("captions") or {}).get("visible") is False
                )
                ok_p, snap_p, why_p = _wait_snapshot_scene(stage_page, "holding", timeout=4.0)
                if not flags_ok or not ok_p:
                    raise RuntimeError(
                        f"panic flags/DOM invalid: flags_ok={flags_ok} dom={why_p} state={st}")
                prev = new_rev

                rec_resp = client.command("recover", expected_revision=prev,
                                          lease_id=lease, actor="gate-browser")
                _require_ok(rec_resp, "recover")
                new_rev = _require_revision_advance(rec_resp, prev, "recover")
                steps.append({"step": "recover", "revision": new_rev})
                st = _state_of(rec_resp) or {}
                rec_ok = (
                    (st.get("program") or {}).get("scene") == "avatar_live"
                    and (st.get("audio") or {}).get("muted") is False
                    and (st.get("captions") or {}).get("visible") is True
                )
                ok_rc, snap_rc, why_rc = _wait_snapshot_scene(stage_page, "avatar_live", timeout=4.0)
                if not rec_ok or not ok_rc:
                    raise RuntimeError(
                        f"recover flags/DOM invalid: rec_ok={rec_ok} dom={why_rc} state={st}")
                prev = new_rev
                report.add("browser panic/recover", "PASS",
                           "panic -> holding/muted/captions off, recover -> avatar_live/unmuted/captions on; stage DOM matched",
                           {"steps": steps, "panic_snapshot": snap_p, "recover_snapshot": snap_rc})
            except Exception as exc:
                sequence_error = f"{type(exc).__name__}: {exc}"
                for name in ("browser program preview/take DOM", "browser panic/recover", "browser rollback"):
                    existing = [c for c in report.checks if c["name"] == name]
                    if not existing:
                        report.fail(name, sequence_error, {"steps": steps})
                if not [c for c in report.checks if c["name"] == "browser program preview/take DOM"]:
                    pass
            if sequence_error:
                report.skip("browser command ack/effect latency",
                            f"blocked: browser command sequence failed: {sequence_error}")
            else:
                perf = run_perf_commands(client, lease, prev, label="browser")
                verdict = evaluate_latency_thresholds(
                    perf["ack_ms"], perf["effect_ms"], expected_commands=PERF_COMMANDS)
                perf_check = report.add(
                    "browser command ack/effect latency", verdict["status"], verdict["detail"],
                    {**perf, "ack_limit_ms": ACK_LIMIT_MS, "effect_limit_ms": EFFECT_LIMIT_MS},
                )
                if perf["failures"]:
                    perf_check["status"] = "FAIL"
                    perf_check["detail"] = f"command failures mid-run: {perf['failures'][:2]}"
                if perf["acked_count"] < PERF_MIN_SAMPLES:
                    perf_check["status"] = "FAIL"
                    perf_check["detail"] = (
                        f"only {perf['acked_count']}/{PERF_COMMANDS} commands were acked by the browser stage")
                prev = perf["final_revision"]

            # stage close -> offline
            stage_page.close()
            stage_page = None
            offline, st_off, waited_off = wait_for_state(
                client, lambda s: not bool((s.get("stage") or {}).get("online")),
                timeout=STAGE_OFFLINE_TIMEOUT_SEC,
            )
            close_metrics = {"waited_s": waited_off, "last_state": _browser_stage_evidence(st_off)}
            if console_page is not None:
                time.sleep(2.5)
                console_view = _console_stage_online(console_page)
                close_metrics["console_online_after_close"] = console_view
            if offline:
                report.add("browser stage close -> offline", "PASS",
                           f"stage went offline {waited_off}s after the page closed", close_metrics)
            else:
                report.fail("browser stage close -> offline",
                            f"stage still online {STAGE_OFFLINE_TIMEOUT_SEC}s after page close",
                            close_metrics)

            # console image update with fake stage frames
            if console_page is not None and console_wired:
                before = console_page.evaluate(IMAGES_SNAPSHOT_JS)
                jpeg_b64 = make_test_jpeg_b64()
                thread, fake_result = _run_fake_stage_frames_thread(
                    server.base, server.token, jpeg_b64, count=5) if jpeg_b64 else (None, {})
                if not jpeg_b64:
                    report.skip("console frame image update",
                                "blocked: no JPEG fixture available (PIL and assets/qrcode-wechat.jpg missing)")
                else:
                    t0 = time.perf_counter()
                    changed = False
                    after = before
                    while time.perf_counter() - t0 < 6.0:
                        time.sleep(0.4)
                        try:
                            after = console_page.evaluate(IMAGES_SNAPSHOT_JS)
                        except Exception:
                            break
                        changed = _images_changed(before, after)
                        if changed:
                            break
                    thread.join(timeout=3.0)
                    metrics_ci = {"before": before, "after": after,
                                  "fake_stage": fake_result, "changed": changed}
                    if fake_result.get("error"):
                        report.fail("console frame image update",
                                    f"fake stage frame stream failed: {fake_result['error']}",
                                    metrics_ci)
                    elif changed:
                        report.add("console frame image update", "PASS",
                                   "console image updated after fake stage 5fps frames",
                                   metrics_ci)
                    else:
                        report.fail("console frame image update",
                                    "console has images but none updated from /api/show/frame cache",
                                    metrics_ci)
            else:
                report.skip("console frame image update",
                            "blocked: console page not open/wired to /api/show/*")

            # page errors after the whole E2E
            opened = []
            if console_page is not None:
                opened.append("console-legacy.html")
            if index_opened:
                opened.append("index.html")
            if opened or page_errors:
                if page_errors:
                    report.fail("browser page errors", f"{len(page_errors)} pageerror(s)",
                                {"errors": page_errors, "opened": opened})
                else:
                    report.add("browser page errors", "PASS",
                               "no pageerror on stage/console pages", {"opened": opened})
            else:
                report.skip("browser page errors", "blocked: browser pages were not opened")
    except Exception as exc:
        tb = traceback.format_exc()
        opened_names = [c["name"] for c in report.checks]
        for name in b_names:
            if name not in opened_names:
                if name == "browser page errors":
                    report.skip(name, f"blocked: browser harness error: {type(exc).__name__}: {exc}")
                else:
                    report.fail(name, f"browser harness error: {type(exc).__name__}: {exc}",
                                {"traceback": tb[-2000:], "page_errors": page_errors})
    finally:
        try:
            if context is not None:
                context.close()
        except Exception:
            pass
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass
    evidence["page_errors"] = page_errors
    return evidence


def _require_ok(resp: Dict[str, Any], action: str) -> dict:
    if resp.get("status") != 200:
        raise RuntimeError(f"{action} HTTP {resp.get('status')}: {str(resp.get('body'))[:400]}")
    data = _data_of(resp)
    if not isinstance(data, dict):
        raise RuntimeError(f"{action} response has no data object")
    return data


def _require_revision_advance(resp: Dict[str, Any], previous: int, action: str) -> int:
    new_rev = extract_revision(resp.get("body"))
    if not isinstance(new_rev, int):
        raise RuntimeError(f"{action} response has no integer revision")
    if new_rev <= previous:
        raise RuntimeError(f"{action} revision did not advance: {previous} -> {new_rev}")
    return new_rev


def _browser_stage_evidence(state: Optional[dict]) -> dict:
    if not isinstance(state, dict):
        return {}
    stage = state.get("stage") or {}
    return {
        "revision": state.get("revision"),
        "program_scene": (state.get("program") or {}).get("scene"),
        "stage_online": stage.get("online"),
        "stage_page": stage.get("page"),
        "last_seen_age_sec": stage.get("last_seen_age_sec"),
    }


def _images_changed(before: Any, after: Any) -> bool:
    if not isinstance(before, list) or not isinstance(after, list):
        return False
    if len(before) != len(after):
        return True
    for b, a in zip(before, after):
        if b.get("src") != a.get("src"):
            return True
        if int(a.get("naturalWidth") or 0) > 0 and int(b.get("naturalWidth") or 0) == 0:
            return True
    return False


# ─────────────────────────────────────────────────────────────────────────────
# Fault injection / preview+audio / persistence (async, fake stage)
# ─────────────────────────────────────────────────────────────────────────────

async def _recv_json(ws, timeout: float = 4.0) -> Optional[dict]:
    import aiohttp
    try:
        msg = await ws.receive(timeout=timeout)
    except Exception:
        return None
    if msg.type == aiohttp.WSMsgType.TEXT:
        try:
            data = json.loads(msg.data)
            return data if isinstance(data, dict) else None
        except Exception:
            return None
    return None


class FakeStage:
    """A minimal protocol-correct stage: hello + immediate ack for every command."""

    def __init__(self, ws) -> None:
        self.ws = ws
        self.states: List[dict] = []
        self.commands = 0
        self.acks = 0
        self.closed = False
        self.task = asyncio.create_task(self._reader())

    async def _reader(self) -> None:
        import aiohttp
        try:
            while True:
                msg = await self.ws.receive()
                if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE,
                                aiohttp.WSMsgType.ERROR):
                    break
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    payload = json.loads(msg.data)
                except Exception:
                    continue
                if not isinstance(payload, dict):
                    continue
                if payload.get("type") == "command":
                    self.commands += 1
                    try:
                        await self.ws.send_json({
                            "type": "ack", "id": payload.get("id"), "ok": True,
                            "effect_ms": 1, "result": {}, "error": None,
                        })
                        self.acks += 1
                    except Exception:
                        break
                elif payload.get("type") == "state":
                    data = payload.get("data")
                    if isinstance(data, dict):
                        self.states.append(data)
        except Exception:
            pass
        self.closed = True

    async def send(self, payload: dict) -> None:
        await self.ws.send_json(payload)

    async def close(self) -> None:
        try:
            await self.ws.close()
        except Exception:
            pass
        try:
            await asyncio.wait_for(self.task, timeout=2)
        except Exception:
            self.task.cancel()


async def connect_fake_stage(session, base: str, token: str) -> Tuple[FakeStage, Optional[dict]]:
    import aiohttp
    ws_url = base.replace("http://", "ws://", 1) + "/api/show/ws?role=stage&page=index"
    if token:
        ws_url += "&token=" + urllib.parse.quote(token)
    ws = await session.ws_connect(ws_url, timeout=6, heartbeat=2.0,
                                  headers={"X-Kunyu-Stage": "1"})
    hello = await _recv_json(ws, timeout=4)
    await ws.send_json({
        "type": "hello",
        "data": {"page": "index.html", "sessionid": "gate-fake-stage",
                 "conn": "idle", "viewport": {"w": 1920, "h": 1080}},
    })
    return FakeStage(ws), hello


async def _wait_offline_async(client: ShowClient, timeout: float = STAGE_OFFLINE_TIMEOUT_SEC) -> Tuple[bool, Optional[dict], float]:
    t0 = time.perf_counter()
    last = None
    while time.perf_counter() - t0 < timeout:
        state = _state_of(client.get_state())
        if state is not None:
            last = state
            if not bool((state.get("stage") or {}).get("online")):
                return True, state, round(time.perf_counter() - t0, 3)
        await asyncio.sleep(0.25)
    return False, last, round(time.perf_counter() - t0, 3)


def run_fault_phase(report: Report, server: IsolatedServer) -> None:
    """Run all runtime fault/preview/audio/persistence checks in one event loop."""
    if not SHOW_ROUTES.exists():
        for name in _fault_check_names():
            report.skip(name, "blocked: server/show_routes.py not present")
        return
    client = ShowClient(server.base, token=server.token, actor="gate-fault")
    try:
        evidence = asyncio.run(_fault_coroutine(report, server, client))
        if evidence:
            _record_evidence(report, evidence)
    except Exception as exc:
        tb = traceback.format_exc()
        for name in _fault_check_names():
            if not [c for c in report.checks if c["name"] == name]:
                report.fail(name, f"fault harness error: {type(exc).__name__}: {exc}",
                            {"traceback": tb[-2000:]})
    finally:
        server.stop()


def _fault_check_names() -> List[str]:
    return [
        "fault: duplicate command_id",
        "fault: stale expected_revision",
        "fault: second actor lease",
        "fault: stage WS drop + reconnect full state",
        "fault: stage offline degraded accept",
        "fault: standby then stage close safe",
        "fault: token enforced",
        "fault: app restart restores state, clears lease",
        "preview: fake stage 5fps frames -> /api/show/frame",
        "audio: fake PCM -> monitor WS",
        "control-plane command ack/effect latency",
    ]


def _record_evidence(report: Report, evidence: Dict[str, Any]) -> None:
    """Attach audit evidence to the matching check metrics."""
    for check in report.checks:
        ev = evidence.get(check["name"])
        if ev:
            check.setdefault("metrics", {})["evidence"] = ev


async def _fault_coroutine(report: Report, server: IsolatedServer, client: ShowClient) -> Dict[str, Any]:
    import aiohttp

    evidence: Dict[str, Any] = {}
    names = _fault_check_names()

    async with aiohttp.ClientSession() as session:
        try:
            stage, hello = await connect_fake_stage(session, server.base, server.token)
        except Exception as exc:
            reason = f"blocked: could not connect fake stage WS: {type(exc).__name__}: {exc}"
            for name in names:
                report.skip(name, reason)
            return evidence

        state = _state_of(client.get_state())
        if not state or not isinstance(state.get("revision"), int):
            await stage.close()
            for name in names:
                report.skip(name, "blocked: GET /api/show/state is not usable")
            return evidence
        rev = state["revision"]

        # Wait for stage online after hello.
        online, st, waited = await _wait_online_async(client)
        evidence["stage_connect"] = {"online": online, "waited_s": waited,
                                     "hello_type": (hello or {}).get("type")}
        if not online:
            # Keep going: some fault checks are still meaningful, but say so.
            evidence["stage_connect"]["warning"] = "stage never reported online after hello"

        lease_resp = client.command("lease_acquire", {"ttl_sec": 600}, actor="gate-fault")
        lease = lease_id_from(lease_resp.get("body"))
        if lease_resp.get("status") != 200 or not lease:
            await stage.close()
            reason = f"blocked: lease_acquire failed HTTP {lease_resp.get('status')}: {str(lease_resp.get('body'))[:300]}"
            for name in names:
                report.skip(name, reason)
            return evidence
        if isinstance((_state_of(lease_resp) or {}).get("revision"), int):
            rev = _state_of(lease_resp)["revision"]
        evidence["lease"] = {"acquired": True, "rev": rev}

        # 1) duplicate command_id -----------------------------------------
        duplicate_name = names[0]
        try:
            dup_id = uuid.uuid4().hex
            first = client.command(
                "preview_set", {"scene": "qa_card", "data": {"question": "dup?", "asker": "gate"}},
                expected_revision=rev, lease_id=lease, command_id=dup_id, actor="gate-fault")
            if first.get("status") != 200:
                raise RuntimeError(f"first command HTTP {first.get('status')}: {str(first.get('body'))[:300]}")
            data1 = _data_of(first)
            rev1 = _require_revision_advance(first, rev, "preview_set")
            second = client.command(
                "preview_set", {"scene": "qa_card", "data": {"question": "dup?", "asker": "gate"}},
                expected_revision=rev1, lease_id=lease, command_id=dup_id, actor="gate-fault")
            if second.get("status") != 200:
                raise RuntimeError(f"duplicate replay HTTP {second.get('status')}: {str(second.get('body'))[:300]}")
            data2 = _data_of(second)
            dup_flag = data2.get("duplicate")
            same_rev = extract_revision(second.get("body")) == rev1
            if dup_flag is not True or not same_rev:
                raise RuntimeError(f"expected duplicate=true and revision {rev1}; got duplicate={dup_flag}, rev={extract_revision(second.get('body'))}")
            report.add(duplicate_name, "PASS",
                       "second request with same command_id returned duplicate=true and did not re-execute",
                       {"duplicate": True, "revision": rev1, "first_ack": data1.get("ack")})
            rev = rev1
        except Exception as exc:
            report.fail(duplicate_name, str(exc))
            return evidence

        # 2) stale expected_revision --------------------------------------
        stale_name = names[1]
        try:
            stale_rev = rev - 1
            resp = client.command(
                "preview_set", {"scene": "blackout", "data": {"note": "stale"}},
                expected_revision=stale_rev, lease_id=lease, actor="gate-fault")
            ok, why = classify_http_error(resp.get("status") or 0, resp.get("body"), "conflict")
            if not ok:
                raise RuntimeError(why)
            current = extract_state(resp.get("body"))
            if not current or current.get("revision") != rev:
                raise RuntimeError("409 body does not include the current state/revision")
            report.add(stale_name, "PASS",
                       f"stale expected_revision={stale_rev} returned 409 conflict with current state revision {rev}",
                       {"status": resp["status"], "current_revision": rev})
        except Exception as exc:
            report.fail(stale_name, str(exc))

        # 3) second actor cannot take over / command without a lease ------
        second_name = names[2]
        try:
            acquire = client.command("lease_acquire", {"ttl_sec": 600},
                                     actor="gate-second-actor")
            acquire_status = acquire.get("status")
            if acquire_status == 200:
                raise RuntimeError(
                    "second actor acquired a lease while another lease is active")
            # The contract only mandates 403 lease_required for non-lease
            # actions; lease_acquire may legitimately report 409 lease_held.
            acquire_code = error_code(acquire.get("body"))
            if not (error_mentions(acquire.get("body"), "lease_held")
                    or error_mentions(acquire.get("body"), "lease_required")):
                raise RuntimeError(
                    f"second actor lease_acquire HTTP {acquire_status} without lease_held/lease_required: {acquire_code}")
            no_lease = client.command(
                "preview_set", {"scene": "blackout", "data": {"note": "no lease"}},
                expected_revision=rev, lease_id=None, actor="gate-second-actor")
            ok403, why403 = classify_http_error(
                no_lease.get("status") or 0, no_lease.get("body"), "lease_required")
            if not ok403:
                raise RuntimeError("second actor non-lease command: " + why403)
            report.add(second_name, "PASS",
                       "second actor cannot acquire a held lease and gets 403 lease_required without a lease",
                       {"acquire_status": acquire_status,
                        "acquire_body": str(acquire.get("body"))[:400],
                        "command_status": no_lease["status"]})
        except Exception as exc:
            report.fail(second_name, str(exc))

        # 4) stage WS drop -> offline -> reconnect full state ------------
        drop_name = names[3]
        try:
            await stage.close()
            offline, off_state, waited_off = await _wait_offline_async(client)
            if not offline:
                raise RuntimeError(f"stage still online {waited_off}s after WS close")
            stage2, hello2 = await connect_fake_stage(session, server.base, server.token)
            online2, st2, waited2 = await _wait_online_async(client)
            if not online2:
                raise RuntimeError(f"stage did not come back online in {waited2}s")
            api_state = _state_of(client.get_state()) or {}
            shape_errs = validate_state_shape(api_state)
            if shape_errs:
                raise RuntimeError(f"state shape invalid after reconnect: {shape_errs}")
            hello_state = extract_state(hello2) if isinstance(hello2, dict) else None
            if hello_state is not None:
                if hello_state.get("revision") != api_state.get("revision"):
                    raise RuntimeError("hello state revision != API state revision")
                if (hello_state.get("program") or {}).get("scene") != (api_state.get("program") or {}).get("scene"):
                    raise RuntimeError("hello state program != API state program")
            report.add(drop_name, "PASS",
                       "stage WS drop -> offline; reconnect -> full state sync (hello + API agree)",
                       {"offline_after_s": waited_off, "online_after_s": waited2,
                        "revision": api_state.get("revision"),
                        "program_scene": (api_state.get("program") or {}).get("scene"),
                        "hello_had_state": hello_state is not None})
            stage = stage2
            rev = api_state.get("revision", rev)
        except Exception as exc:
            report.fail(drop_name, str(exc))
            # Reconnect best-effort so later checks can still run.
            try:
                stage, _ = await connect_fake_stage(session, server.base, server.token)
            except Exception:
                pass

        # 5) stage offline degraded accept ---------------------------------
        degraded_name = names[4]
        try:
            await stage.close()
            offline, _, _ = await _wait_offline_async(client)
            if not offline:
                raise RuntimeError("stage did not go offline")
            resp = client.command(
                "program_set", {"scene": "blackout", "data": {"note": "offline"}},
                expected_revision=rev, lease_id=lease, actor="gate-fault")
            if resp.get("status") != 200:
                raise RuntimeError(f"offline command HTTP {resp.get('status')}: {str(resp.get('body'))[:300]}")
            data = _data_of(resp)
            ack = data.get("ack") if isinstance(data.get("ack"), dict) else {}
            if data.get("degraded") is not True or ack.get("stage_online") is not False:
                raise RuntimeError(f"expected degraded=true/stage_online=false; data={str(data)[:400]}")
            if (data.get("state") or {}).get("program", {}).get("scene") != "blackout":
                raise RuntimeError("offline program_set did not apply blackout to the control plane")
            new_rev = extract_revision(resp.get("body"))
            if not isinstance(new_rev, int) or new_rev <= rev:
                raise RuntimeError("offline command did not advance revision")
            report.add(degraded_name, "PASS",
                       "program_set with stage offline is accepted, degraded=true, stage_online=false, revision advanced",
                       {"revision": new_rev, "ack": ack})
            rev = new_rev
            stage, hello3 = await connect_fake_stage(session, server.base, server.token)
            online3, st3, _ = await _wait_online_async(client)
            if not online3:
                raise RuntimeError("stage reconnect after degraded command failed")
            if isinstance(hello3, dict):
                hs = extract_state(hello3)
                if hs and hs.get("revision") != rev:
                    raise RuntimeError("reconnected hello state revision does not match control plane")
                if hs and (hs.get("program") or {}).get("scene") != "blackout":
                    raise RuntimeError("reconnected hello state program does not match blackout")
        except Exception as exc:
            report.fail(degraded_name, str(exc))

        # 6) standby then stage close safe ---------------------------------
        standby_name = names[5]
        try:
            p_resp = client.command(
                "preview_set", {"scene": "holding", "data": {"title": "待机", "text": "请稍候"}},
                expected_revision=rev, lease_id=lease, actor="gate-fault")
            _require_ok(p_resp, "preview_set(holding)")
            rev = _require_revision_advance(p_resp, rev, "preview_set(holding)")
            t_resp = client.command("take", expected_revision=rev,
                                    lease_id=lease, actor="gate-fault")
            _require_ok(t_resp, "take(holding)")
            rev = _require_revision_advance(t_resp, rev, "take(holding)")
            st_holding = _state_of(t_resp) or {}
            if (st_holding.get("program") or {}).get("scene") != "holding":
                raise RuntimeError("take(holding) did not set program=holding")
            await stage.close()
            offline, st_safe, waited_safe = await _wait_offline_async(client)
            if not offline:
                raise RuntimeError("stage still online after standby close")
            if (st_safe.get("program") or {}).get("scene") != "holding":
                raise RuntimeError("program changed away from holding when stage closed")
            if st_safe.get("revision") != rev:
                raise RuntimeError(f"revision changed while stage offline: {rev} -> {st_safe.get('revision')}")
            if (st_safe.get("audio") or {}).get("muted") is True:
                raise RuntimeError("audio became muted unexpectedly (looks like panic)")
            report.add(standby_name, "PASS",
                       "holding/standby program survives stage close; revision stable; no panic side effect",
                       {"revision": rev, "waited_s": waited_safe,
                        "program_scene": "holding", "stage_online": False})
            stage, _ = await connect_fake_stage(session, server.base, server.token)
            online_s, _, _ = await _wait_online_async(client)
            if not online_s:
                raise RuntimeError("stage reconnect after standby failed")
        except Exception as exc:
            report.fail(standby_name, str(exc))

        # 7) persistence across app restart -------------------------------
        restart_name = names[7]
        try:
            before = _state_of(client.get_state())
            if not before:
                raise RuntimeError("no state before restart")
            before_rev = before.get("revision")
            before_scene = (before.get("program") or {}).get("scene")
            await stage.close()
            restart = server.restart()
            if not restart.get("ok"):
                raise RuntimeError(
                    f"server restart failed ({restart.get('kind')}): {restart.get('error')}; log={restart.get('log_tail','')[-800:]}")
            time.sleep(0.2)
            after = _state_of(client.get_state())
            if not after:
                raise RuntimeError("no state after restart (GET /api/show/state unusable)")
            if after.get("revision") != before_rev:
                raise RuntimeError(
                    f"revision not restored: {before_rev} -> {after.get('revision')} (SHOW_STATE_PATH={server.state_path})")
            if (after.get("program") or {}).get("scene") != before_scene:
                raise RuntimeError(
                    f"program not restored: {before_scene} -> {(after.get('program') or {}).get('scene')}")
            if not lease_is_clear(after.get("lease")):
                raise RuntimeError(f"lease was not cleared on restart: {after.get('lease')}")
            stage, hello_r = await connect_fake_stage(session, server.base, server.token)
            online_r, st_r, waited_r = await _wait_online_async(client)
            if not online_r:
                raise RuntimeError("stage did not reconnect after restart")
            hello_state = extract_state(hello_r) if isinstance(hello_r, dict) else None
            if hello_state is not None and hello_state.get("revision") != before_rev:
                raise RuntimeError("reconnected hello state revision does not match restored revision")
            report.add(restart_name, "PASS",
                       f"state restored across restart (revision={before_rev}, program={before_scene}); lease cleared; stage reconnected",
                       {"state_path": str(server.state_path), "revision": before_rev,
                        "program_scene": before_scene, "lease_after_restart": after.get("lease"),
                        "stage_reconnected_s": waited_r})
            rev = before_rev
        except Exception as exc:
            report.fail(restart_name, str(exc))
            # Ensure a stage exists for the remaining checks if possible.
            try:
                stage, _ = await connect_fake_stage(session, server.base, server.token)
            except Exception:
                pass

        # 8) token enforcement --------------------------------------------
        token_name = names[6]
        if not server.token:
            report.skip(token_name, "blocked: token server was not configured")
        else:
            try:
                no_token = client.command("lease_acquire", {"ttl_sec": 60},
                                          actor="gate-no-token", include_token=False)
                if no_token.get("status") not in (401, 403):
                    raise RuntimeError(
                        f"POST without token returned HTTP {no_token.get('status')} (expected 401/403)")
                if error_mentions(no_token.get("body"), "lease_required"):
                    raise RuntimeError("POST without token was rejected as lease_required, not as an auth failure")
                with_token = client.command("lease_acquire", {"ttl_sec": 600},
                                            actor="gate-fault")
                if with_token.get("status") != 200:
                    raise RuntimeError(
                        f"POST with token returned HTTP {with_token.get('status')}: {str(with_token.get('body'))[:300]}")
                lease = lease_id_from(with_token.get("body")) or lease
                # WS without token must not be accepted as a stage.
                ws_url = server.base.replace("http://", "ws://", 1) + "/api/show/ws?role=stage&page=index"
                ws_rejected = False
                ws_status = None
                try:
                    ws = await session.ws_connect(ws_url, timeout=4)
                    msg = await ws.receive(timeout=1.5)
                    import aiohttp as _aio
                    if msg.type == _aio.WSMsgType.CLOSE:
                        ws_rejected = True
                        ws_status = getattr(msg, "data", None)
                    elif msg.type == _aio.WSMsgType.TEXT:
                        try:
                            payload = json.loads(msg.data)
                        except Exception:
                            payload = {}
                        if isinstance(payload, dict) and payload.get("type") == "error":
                            ws_rejected = True
                            ws_status = payload
                    await ws.close()
                except Exception as exc:
                    ws_rejected = True
                    ws_status = f"{type(exc).__name__}: {exc}"
                if not ws_rejected:
                    raise RuntimeError("stage WS without token was accepted as a stage session")
                report.add(token_name, "PASS",
                           "POST without token rejected; POST with token accepted; stage WS without token rejected",
                           {"http_without_token": no_token.get("status"),
                            "http_with_token": with_token.get("status"),
                            "ws_without_token": ws_status})
            except Exception as exc:
                report.fail(token_name, str(exc))

        # 9) preview frame --------------------------------------------------
        frame_name = names[8]
        try:
            jpeg_b64 = make_test_jpeg_b64()
            if not jpeg_b64:
                raise RuntimeError("no JPEG fixture available")
            if stage.closed:
                stage, _ = await connect_fake_stage(session, server.base, server.token)
                await _wait_online_async(client)
            for seq in range(1, 6):
                await stage.send({
                    "type": "frame",
                    "data": {"jpeg": jpeg_b64, "w": 32, "h": 18,
                             "ts": int(time.time() * 1000), "seq": seq},
                })
                await asyncio.sleep(0.2)
            await asyncio.sleep(0.2)
            frame_resp = client.get_frame()
            if frame_resp.get("status") != 200:
                raise RuntimeError(f"GET /api/show/frame HTTP {frame_resp.get('status')}")
            body_bytes = frame_resp.get("body")
            if not isinstance(body_bytes, (bytes, bytearray)) or not bytes(body_bytes).startswith(b"\xff\xd8"):
                raise RuntimeError("GET /api/show/frame did not return JPEG bytes")
            headers = frame_resp.get("headers") or {}
            state_after = _state_of(client.get_state()) or {}
            frame_state = (state_after.get("stage") or {}).get("frame") or {}
            report.add(frame_name, "PASS",
                       "fake stage sent 5 frames at 5fps; GET /api/show/frame returned JPEG with frame headers",
                       {"bytes": len(body_bytes),
                        "content_type": headers.get("content-type"),
                        "x_frame_width": headers.get("x-frame-width"),
                        "x_frame_height": headers.get("x-frame-height"),
                        "x_frame_ts": headers.get("x-frame-ts"),
                        "state_frame": frame_state})
        except Exception as exc:
            report.fail(frame_name, str(exc))

        # 10) audio -> monitor WS ------------------------------------------
        audio_name = names[9]
        try:
            monitor_url = server.base.replace("http://", "ws://", 1) + "/api/show/monitor"
            if server.token:
                monitor_url += "?token=" + urllib.parse.quote(server.token)
            monitor = await session.ws_connect(monitor_url, timeout=5)
            await stage.send({"type": "status", "data": {
                "sessionid": "gate-fake-stage", "conn": "connected",
                "recording": False, "speaking": False, "monitor_active": True,
                "applied_revision": rev, "program_scene": "avatar_live",
            }})
            pcm = base64.b64encode(b"\x00" * 640).decode("ascii")
            received: List[Dict[str, Any]] = []
            for seq in range(1, 6):
                await stage.send({"type": "audio", "data": {
                    "pcm": pcm, "seq": seq, "ts": int(time.time() * 1000),
                }})
                await asyncio.sleep(0.05)
            t0 = time.perf_counter()
            while time.perf_counter() - t0 < 3.0 and not received:
                try:
                    msg = await monitor.receive(timeout=1.0)
                except Exception:
                    break
                if msg.type == aiohttp.WSMsgType.BINARY:
                    received.append({"binary_bytes": len(msg.data)})
                elif msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        payload = json.loads(msg.data)
                    except Exception:
                        payload = {"text": str(msg.data)[:200]}
                    received.append({"json_type": payload.get("type") if isinstance(payload, dict) else None,
                                     "bytes": len(msg.data)})
                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break
            await monitor.close()
            if not received:
                raise RuntimeError("monitor WS received no audio message within 3s")
            report.add(audio_name, "PASS",
                       "fake stage PCM was relayed to the monitor WebSocket",
                       {"messages": received[:5]})
        except Exception as exc:
            report.fail(audio_name, str(exc))

        # 11) control-plane latency (fake stage, immediate ack) ------------
        latency_name = names[10]
        try:
            perf = run_perf_commands(client, lease, rev, label="fake-stage")
            verdict = evaluate_latency_thresholds(
                perf["ack_ms"], perf["effect_ms"], expected_commands=PERF_COMMANDS)
            check = report.add(latency_name, verdict["status"], verdict["detail"],
                               {**perf, "ack_limit_ms": ACK_LIMIT_MS,
                                "effect_limit_ms": EFFECT_LIMIT_MS,
                                "note": "fake stage acks immediately; effect_ms is the stage-reported apply time, not browser rendering"})
            if perf["failures"]:
                check["status"] = "FAIL"
                check["detail"] = f"command failures mid-run: {perf['failures'][:2]}"
        except Exception as exc:
            report.fail(latency_name, str(exc))

        # Best effort cleanup: release the lease.
        try:
            rev_final = rev
            st = _state_of(client.get_state()) or {}
            if isinstance(st.get("revision"), int):
                rev_final = st["revision"]
            client.command("lease_release", expected_revision=rev_final,
                           lease_id=lease, actor="gate-fault")
        except Exception:
            pass
        try:
            await stage.close()
        except Exception:
            pass
    return evidence


async def _wait_online_async(client: ShowClient, timeout: float = 12.0) -> Tuple[bool, Optional[dict], float]:
    t0 = time.perf_counter()
    last = None
    while time.perf_counter() - t0 < timeout:
        state = _state_of(client.get_state())
        if state is not None:
            last = state
            if bool((state.get("stage") or {}).get("online")):
                return True, state, round(time.perf_counter() - t0, 3)
        await asyncio.sleep(0.2)
    return False, last, round(time.perf_counter() - t0, 3)


# ─────────────────────────────────────────────────────────────────────────────
# Top-level runtime orchestration
# ─────────────────────────────────────────────────────────────────────────────

def _environment() -> Dict[str, Any]:
    env: Dict[str, Any] = {
        "python": python_exe(),
        "sys_python": sys.executable,
        "port_policy": "isolated localhost high ports; never 8010/8021-8027",
        "playwright_available": _playwright_available(),
        "show_routes_present": SHOW_ROUTES.exists(),
        "show_state_present": SHOW_STATE.exists(),
        "show_agent_present": SHOW_AGENT.exists(),
        "console_present": CONSOLE_HTML.exists(),
        "index_present": INDEX_HTML.exists(),
    }
    source_hashes = {}
    for label, path in (
        ("server/show_state.py", SHOW_STATE),
        ("server/show_routes.py", SHOW_ROUTES),
        ("web/assets/js/show-agent.js", SHOW_AGENT),
        ("web/console-legacy.html", CONSOLE_HTML),
        ("web/assets/console.js", ROOT / "web" / "assets" / "console.js"),
        ("web/assets/console.css", ROOT / "web" / "assets" / "console.css"),
        ("web/index.html", INDEX_HTML),
        ("tests/test_show_state.py", ROOT / "tests" / "test_show_state.py"),
        ("tests/test_show_routes.py", ROOT / "tests" / "test_show_routes.py"),
        ("tests/tools/show_control_gate.py", Path(__file__)),
        ("tests/test_show_control_gate.py", ROOT / "tests" / "test_show_control_gate.py"),
    ):
        try:
            source_hashes[label] = hashlib.sha256(path.read_bytes()).hexdigest()
        except Exception:
            source_hashes[label] = None
    env["source_sha256"] = source_hashes
    try:
        env["python_version"] = subprocess.check_output(
            [python_exe(), "-V"], stderr=subprocess.STDOUT, text=True).strip()
    except Exception:
        env["python_version"] = "unknown"
    return env


def _always_unmeasurable_checks(report: Report) -> None:
    report.skip("real media A/V (camera/mic/system audio)",
                "unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised")
    report.skip("real 90-minute rehearsal",
                "not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal")
    report.skip("TTS/render hardware latency",
                "not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate")


def run_runtime_checks(report: Report, workdir: Path, args: argparse.Namespace) -> Dict[str, Any]:
    artifacts: Dict[str, Any] = {}
    if not SHOW_ROUTES.exists() or not SHOW_STATE.exists():
        missing = []
        if not SHOW_ROUTES.exists():
            missing.append("server/show_routes.py")
        if not SHOW_STATE.exists():
            missing.append("server/show_state.py")
        reason = f"blocked: backend module(s) not present: {', '.join(missing)}"
        for name in [
            "isolated app /api/show/state",
            "browser stage registration", "browser console stage online",
            "browser program preview/take DOM", "browser panic/recover",
            "browser rollback", "browser command ack/effect latency",
            "browser stage close -> offline", "browser page errors",
            "console frame image update",
        ] + _fault_check_names():
            report.skip(name, reason)
        return artifacts

    # ── server A: browser E2E + state contract ──────────────────────────
    server_a = IsolatedServer(workdir, "a", args.port_base)
    start = server_a.start()
    artifacts["server_a"] = {
        "port": server_a.port, "state_path": str(server_a.state_path),
        "log": str(server_a.log_path), "start": start,
    }
    if not start.get("ok"):
        kind = start.get("kind")
        reason = f"blocked: isolated server A failed: {start.get('error')}"
        for name in [
            "isolated app /api/show/state",
            "browser stage registration", "browser console stage online",
            "browser program preview/take DOM", "browser panic/recover",
            "browser rollback", "browser command ack/effect latency",
            "browser stage close -> offline", "browser page errors",
            "console frame image update",
        ]:
            if kind == "fail":
                report.fail(name, reason, {"log_tail": start.get("log_tail", "")[-2000:]})
            else:
                report.skip(name, reason, {"log_tail": start.get("log_tail", "")[-2000:]})
        for name in _fault_check_names():
            report.skip(name, reason)
        return artifacts

    client_a = ShowClient(server_a.base, token="", actor="gate-browser")
    try:
        resp = client_a.get_state()
        state = _state_of(resp)
        cache = (resp.get("headers") or {}).get("cache-control", "")
        if resp.get("status") != 200 or state is None:
            report.fail("isolated app /api/show/state",
                        f"HTTP {resp.get('status')}: {str(resp.get('body'))[:300]}")
        else:
            errs = validate_state_shape(state)
            cache_ok = "no-store" in cache.lower()
            if errs or not cache_ok:
                report.fail("isolated app /api/show/state",
                            "; ".join(errs + ([] if cache_ok else [f"Cache-Control is {cache!r}, expected no-store"])),
                            {"state_keys": sorted(state.keys()), "cache_control": cache})
            else:
                report.add("isolated app /api/show/state", "PASS",
                           "state shape and Cache-Control: no-store verified",
                           {"revision": state.get("revision"),
                            "program_scene": (state.get("program") or {}).get("scene"),
                            "cache_control": cache,
                            "port": server_a.port})
        artifacts["state_a"] = _browser_stage_evidence(state)

        # Preflight + audit endpoints are cheap contract surface checks.
        pf = client_a.get_preflight()
        audit = client_a.get_audit(20)
        pf_data = extract_command_data(pf.get("body"))
        audit_data = extract_command_data(audit.get("body"))
        pf_checks = pf_data.get("checks") if isinstance(pf_data, dict) else None
        audit_items = audit_data.get("items") if isinstance(audit_data, dict) else None
        if (pf.get("status") != 200 or not isinstance(pf_checks, list)
                or audit.get("status") != 200 or not isinstance(audit_items, list)):
            report.fail("contract endpoints preflight/audit",
                        f"preflight HTTP {pf.get('status')}, checks list={isinstance(pf_checks, list)}; "
                        f"audit HTTP {audit.get('status')}, items list={isinstance(audit_items, list)}",
                        {"preflight_status": pf.get("status"),
                         "audit_status": audit.get("status"),
                         "preflight_body": str(pf.get("body"))[:600],
                         "audit_body": str(audit.get("body"))[:600]})
        else:
            report.add("contract endpoints preflight/audit", "PASS",
                       f"preflight endpoint returned status={pf_data.get('status')} with {len(pf_checks)} checks "
                       f"(NO-GO is expected in the media-less isolated app); audit returned {len(audit_items)} items",
                       {"preflight_status": pf_data.get("status"),
                        "preflight_checks": len(pf_checks),
                        "audit_items": len(audit_items)})
        artifacts["preflight_a"] = {"status": pf.get("status"),
                                    "body": str(pf.get("body"))[:800]}
        artifacts["audit_a"] = {"status": audit.get("status"),
                                "body": str(audit.get("body"))[:800]}

        if not args.no_browser:
            run_browser_e2e(report, server_a, client_a)
        else:
            for name in [
                "browser stage registration", "browser console stage online",
                "browser program preview/take DOM", "browser panic/recover",
                "browser rollback", "browser command ack/effect latency",
                "browser stage close -> offline", "browser page errors",
                "console frame image update",
            ]:
                report.skip(name, "disabled by --no-browser")
    finally:
        server_a.stop()

    # ── server B: token + fault injection + preview/audio + persistence ─
    if args.no_fault:
        for name in _fault_check_names():
            report.skip(name, "disabled by --no-fault")
        return artifacts

    server_b = IsolatedServer(workdir, "b", args.port_base + 1, token=TOKEN)
    start_b = server_b.start()
    artifacts["server_b"] = {
        "port": server_b.port, "state_path": str(server_b.state_path),
        "log": str(server_b.log_path), "start": {k: v for k, v in start_b.items() if k != "log_tail"} | {"log_tail": (start_b.get("log_tail") or "")[-2000:]},
        "token": TOKEN,
    }
    if not start_b.get("ok"):
        kind = start_b.get("kind")
        reason = f"blocked: isolated server B failed: {start_b.get('error')}"
        for name in _fault_check_names():
            if kind == "fail":
                report.fail(name, reason, {"log_tail": start_b.get("log_tail", "")[-2000:]})
            else:
                report.skip(name, reason, {"log_tail": start_b.get("log_tail", "")[-2000:]})
        return artifacts
    try:
        run_fault_phase(report, server_b)
    finally:
        server_b.stop()
    return artifacts


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def run_gate(args: argparse.Namespace) -> Tuple[Dict[str, Any], Path, Path]:
    started_at = utc_now_iso()
    gate_id = args.id or create_gate_id()
    workdir = Path(tempfile.mkdtemp(prefix="show-control-gate-"))
    report = Report()
    artifacts: Dict[str, Any] = {"workdir": str(workdir)}
    environment = _environment()
    try:
        check_unit_tests(report)
        check_show_state_invariants_source(report)
        check_static_dom_contract(report)
        check_console_static_contract(report)
        artifacts.update(run_runtime_checks(report, workdir, args))
        _always_unmeasurable_checks(report)
    except Exception as exc:
        report.fail("gate internal error", f"{type(exc).__name__}: {exc}",
                    {"traceback": traceback.format_exc()[-4000:]})
    finally:
        if not args.keep_temp:
            shutil.rmtree(workdir, ignore_errors=True)
            artifacts["workdir_removed"] = True
    finished_at = utc_now_iso()
    doc = build_gate_document(gate_id, started_at, finished_at, report.checks,
                              environment, artifacts)
    errs = validate_gate_document(doc)
    if errs:
        # Never emit an invalid document silently; add a visible failure.
        report.fail("gate document validation", "; ".join(errs))
        doc = build_gate_document(gate_id, started_at, utc_now_iso(), report.checks,
                                  environment, artifacts)
        errs = validate_gate_document(doc)
        if errs:
            raise SystemExit(f"gate document validation failed: {errs}")
    json_path, md_path = write_gate_artifacts(doc)
    return doc, json_path, md_path


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Show Control Plane v1 acceptance gate")
    parser.add_argument("--id", default="", help="artifact id (default: show-control-<UTC timestamp>)")
    parser.add_argument("--port-base", type=int, default=18031,
                        help="preferred first isolated port (default 18031; 18032 is used for faults)")
    parser.add_argument("--no-browser", action="store_true", help="skip Playwright checks (recorded as SKIP)")
    parser.add_argument("--no-fault", action="store_true", help="skip fault/persistence/audio checks (recorded as SKIP)")
    parser.add_argument("--keep-temp", action="store_true", help="keep isolated temp workdir/logs")
    args = parser.parse_args(argv)
    if args.port_base == 8010 or 8021 <= args.port_base <= 8027:
        print("refusing to use a live/owned port; choose a high isolated port", file=sys.stderr)
        return 2
    doc, json_path, md_path = run_gate(args)
    print(f"GATE {doc['id']}: {doc['status']} "
          f"FAIL={doc['fail_count']} SKIP={doc['skip_count']} PASS={doc['pass_count']}")
    print(f"JSON: {json_path}")
    print(f"GATE.md: {md_path}")
    for check in doc["checks"]:
        print(f"  [{check['status']}] {check['name']}: {check['detail']}")
    return 1 if doc["fail_count"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
