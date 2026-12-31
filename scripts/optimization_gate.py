#!/usr/bin/env python3
"""Regression gate for Kunyu host optimizations.

Every proposed optimization (config change, pipeline change, model swap) must
pass this gate before it is considered deployable.  The gate is deliberately
conservative: it compares *p50/p90* against the committed 150 baseline, never
"best single run", and refuses to pass if evidence is missing.

Typical use
-----------
  # Static validation only (no benchmarks, no service traffic)
  venv/bin/python scripts/optimization_gate.py --dry-run

  # Components + curated unit tests (no E2E)
  venv/bin/python scripts/optimization_gate.py --components asr,tts,llm,render

  # Full gate, including the exclusive E2E run
  venv/bin/python scripts/optimization_gate.py --e2e

  # Optimization target override (absolute seconds for E2E final->audio p50)
  venv/bin/python scripts/optimization_gate.py --e2e --target-final-audio 3.0

  # Curated unit tests only
  venv/bin/python scripts/optimization_gate.py --unit-only

Outputs
-------
  tests/baseline/gates/<timestamp>.json      machine gate result (+ raw measurements)
  tests/baseline/gates/<timestamp>.GATE.md   human report
  tests/baseline/gates/GATE.md               copy of the latest human report
  meeting_host/gates/<timestamp>/            media artifacts (E2E/TTS/render)

Exit codes
----------
  0  all checks PASS or SKIP (warnings allowed)
  1  at least one check/component/unit test FAIL
  2  dry-run/config/baseline validation failed, or bad CLI usage

This script imports and calls the existing helpers in scripts/bench_baseline.py.
It does not modify benchmark code, services, or config.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BENCH_IMPORT_ERROR: Exception | None = None
try:
    from scripts import bench_baseline as bench  # noqa: E402
except Exception as exc:  # pragma: no cover - reported by --dry-run
    bench = None  # type: ignore[assignment]
    BENCH_IMPORT_ERROR = exc

# 唯一基线（AGENTS.md §8，2026-12-08 起）：T16 30fps 实测。旧的
# 20261204_full_clean 是 25fps 历史对照，保留在磁盘但不作为默认——否则不带
# --baseline 时 render fps_tolerance(30 vs 25) 必 FAIL、tts/render 阈值错位。
DEFAULT_BASELINE = ROOT / "tests/baseline/20261208_t16_30fps"
DEFAULT_OUTPUT_DIR = ROOT / "tests/baseline/gates"
QUALITY_DIR = ROOT / "optimization/quality"
QUALITY_THRESHOLDS_FILE = QUALITY_DIR / "thresholds.json"
QUALITY_TTS_PROD_FILE = QUALITY_DIR / "results/tts_bench_prod.json"
QUALITY_VIDEO_GLOB = "results/video_paired_*.json"
LLM_PROD_RESULT_FILE = ROOT / "optimization/llm/results/prod_qwen35b.json"
DEFAULT_REPS = {"asr": 2, "tts": 3, "llm": 2, "render": 3, "e2e": 1}

# TTS duration is comparable only when both sides were synthesized with the
# same voice.  The measurement's request.voice is authoritative; the baseline
# records it in meta.json (new runs), tts.json voice (new runs) or
# tts.json request.voice (historical baselines).
BASELINE_VOICE_UNKNOWN = "unknown"
VOICE_REBUILD_COMMAND = (
    "venv/bin/python scripts/bench_baseline.py all --run <run-id> && "
    "KUNYU_CI_BASELINE=tests/baseline/<run-id> bash scripts/ci.sh gates")

# ── voice-change A/B ──────────────────────────────────────────────
# Product decision: matcha_zh_baker may replace the Qwen production voice only
# with a signed A/B approval.  The old-voice speaker-similarity check is waived
# solely by that signoff; the intelligibility/latency checks below are hard and
# are additionally capped in code so editing thresholds.json cannot weaken
# them silently.
TTS_PROFILES = ("prod_qwen", "matcha_zh_baker")
BASELINE_TTS_PROFILE = "prod_qwen"
VOICE_CHANGE_PROFILE = "matcha_zh_baker"
VOICE_AB_SIGNOFF_FILE = ROOT / "optimization/voice_ab/voice_ab_signoff.json"
VOICE_CHANGE_CEILINGS = {
    # max limits: configured value must be <= the ceiling
    "semantic_cer_max": 0.013,
    "duration_delta_pct_max": 0.15,
    "ttfb_s_max": 0.5,
    "max_chunk_gap_p90_factor_max": 1.0,
    "clipping_ratio_max": 0.005,
    # min limits: configured value must be >= the floor
    "supply_ratio_min": 1.5,
    "speaker_consistency_min": 0.8,
}
COMPONENT_ORDER = ("asr", "tts", "llm", "render", "e2e")
DEFAULT_COMPONENTS = ("asr", "tts", "llm", "render")
E2E_REQUIRED_ACTIONS = ("opening", "answer", "advance", "closing")

# Keywords used by the gate to measure "no worse" LLM content quality.  The
# baseline pass-rate is derived from the committed llm.json per_call texts.
LLM_KEYWORDS = {
    "agenda": ("议程",),
    "citation": ("周三",),
    "risk": ("风险",),
}

# Tests that are known to pass in this 150 venv (checked 2026-12-04).  Tests
# that need a missing service, microphone, or an optional package are excluded
# and listed in KNOWN_TEST_GAPS instead.
CURATED_TESTS = [
    "tests.test_brain_rules",
    "tests.test_tts_markdown_clean",
    "tests.test_tts_first_piece",
    "tests.test_tts_gap",
    "tests.test_omnitts_buffer",
    "tests.test_close_meeting_order",
    "tests.test_turn_detector",
    "tests.test_minutes_engine",
    "tests.test_wav_rehearsal",
    "tests.test_wav_rehearsal_routes",
    "tests.test_wav_rehearsal_worker",
    "tests.test_minutes_list_items",
    "tests.test_brain_kb_wiring",
    "tests.test_meeting_id_isolation",
    "tests.test_host_agenda",
    "tests.test_brain_floor_integration",
    "tests.test_voice_failover",
    "tests.test_backend_validation",
    "tests.test_caption_static",
    "tests.test_speech_gate",
    "tests.test_speech_first",
    "tests.test_speech_mixed_ascii",
    "tests.test_llm_fragments",
    "tests.test_llm_budget_integration",
    "tests.test_host_last_chat",
    "tests.test_programme_routes",
    "tests.test_console_programme",
    "tests.test_rtc_program_voice",
    "tests.test_monitor_live_signals",
    "tests.test_theme_static",
    "tests.test_voiceprint_js",
    "tests.test_voiceprint_static",
    "tests.test_voiceprint_store",
    "tests.test_voiceprint_host_client",
    "tests.optimization.test_optimization_gate",
    # 2026-12-10：补进“之前漏网、但门禁/契约价值高且便宜”的模块。
    # test_stage_sidebar_static 曾因 console.html 变成跳转页而长期失败却没人看见；
    # test_release_agent / test_stage_acceptance_gate 是发布链路自身的契约测试。
    "tests.test_stage_sidebar_static",
    "tests.test_record_endpoint",
    "tests.test_agent_text_refs",
    "tests.test_release_agent",
    "tests.test_stage_acceptance_gate",
    # 2026-12-23 #861：部署脚本 .env 注入与 deploy_150_safe HOLD/共享锁/回滚契约。
    "tests.test_deploy_150_safe",
    "tests.test_deploy_agent_safety",
    "tests.test_restart_gate",
    # 2026-12-10：原先挂在 KNOWN_TEST_GAPS 的三个模块已修好（实测全绿），收进快测集合。
    "tests.test_host_resilience",
    "tests.test_rtc_lifecycle",
    "tests.test_tts_edge_loop",
]

KNOWN_TEST_GAPS = [
    {
        "module": "tests.test_audio_capture",
        "reason": "3 个用例里 2 个需要声卡；150 无头环境下被判 skip（不是失败）。"
                  "保留在清单外，避免把 skip 当成已覆盖；有操作员声卡的机器可单独跑。",
    },
]

TARGET_ALIASES = {
    "final_audio": "final_audio",
    "final_to_audio": "final_audio",
    "opening_audio": "opening_audio",
    "opening": "opening_audio",
    "tts_first_audio": "tts_first_audio",
    "first_audio": "tts_first_audio",
    "tts_prebuffer": "tts_prebuffer",
    "prebuffer": "tts_prebuffer",
    "render_latency": "render_latency",
    "render": "render_latency",
    "asr_latency": "asr_latency",
    "asr": "asr_latency",
}
TARGET_COMPONENT = {
    "final_audio": "e2e",
    "opening_audio": "e2e",
    "tts_first_audio": "tts",
    "tts_prebuffer": "tts",
    "render_latency": "render",
    "asr_latency": "asr",
}


# ── generic helpers ───────────────────────────────────────────────


def _dig(data, *keys, default=None):
    cur = data
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


def _fmt(value, digits: int = 4) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _md(value) -> str:
    return _fmt(value).replace("|", "\\|").replace("\n", " ")


def _finite_number(value):
    """Return a finite float or None.  Bools and non-numeric values are invalid."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def parse_fraction_limit(value, default=None):
    """Parse a fraction-or-percent threshold.

    Values below 1 are fractions (0.15 -> 15%).  Values >=1 are percentages
    (15 -> 15%, 1 -> 1%).  The 1.0 boundary is deliberately read as 1 percent,
    the fail-closed interpretation: a threshold of 1 is never silently widened
    to 100%.  Invalid, negative or non-finite values return None so the caller
    fails the check instead of passing with a missing threshold.
    """
    if value is None:
        return default
    number = _finite_number(value)
    if number is None or number < 0:
        return None
    return number / 100.0 if number >= 1.0 else number


def parse_percent_fraction(value, default=None):
    """Parse a percentage-point value (1.0 -> 0.01).  Invalid values return None."""
    if value is None:
        return default
    number = _finite_number(value)
    if number is None or number < 0:
        return None
    return number / 100.0


def _limit_number(value, default=None):
    """Parse a plain numeric threshold, returning None for invalid values."""
    if value is None:
        return default
    return _finite_number(value)


def _threshold_number(mapping, key, default):
    """Read a threshold from a dict: absent -> default, present-but-None -> None.

    Present-but-None must fail the check rather than silently falling back to a
    looser code default.
    """
    if key not in mapping:
        return default
    return _finite_number(mapping.get(key))


def _compare(measured, threshold, op: str) -> str:
    if measured is None or threshold is None:
        return "FAIL"
    try:
        m = float(measured)
        t = float(threshold)
    except (TypeError, ValueError):
        return "FAIL"
    if op == "<=":
        ok = m <= t
    elif op == ">=":
        ok = m >= t
    elif op == "==":
        ok = abs(m - t) <= 1e-9
    elif op == "<":
        ok = m < t
    else:
        return "FAIL"
    return "PASS" if ok else "FAIL"


def _add(checks, cid, component, metric, measured, threshold, op, *,
         baseline=None, detail="", status=None):
    checks.append({
        "id": cid,
        "component": component,
        "metric": metric,
        "measured": measured,
        "threshold": threshold,
        "op": op,
        "baseline": baseline,
        "detail": detail,
        "status": status or _compare(measured, threshold, op),
    })


def _skip(checks, cid, component, metric, reason):
    checks.append({
        "id": cid,
        "component": component,
        "metric": metric,
        "measured": None,
        "threshold": None,
        "op": "",
        "baseline": None,
        "detail": reason,
        "status": "SKIP",
    })


def _component_status(checks, component: str) -> str:
    subset = [c for c in checks if c["component"] == component]
    if not subset:
        return "SKIP"
    if any(c["status"] == "FAIL" for c in subset):
        return "FAIL"
    # WARN must dominate PASS: a single advisory regression must not be masked
    # by other passing checks at component level.
    if any(c["status"] == "WARN" for c in subset):
        return "WARN"
    if any(c["status"] == "PASS" for c in subset):
        return "PASS"
    return "SKIP"


def _python_exe() -> str:
    venv_python = ROOT / "venv/bin/python"
    return str(venv_python if venv_python.exists() else Path(sys.executable))


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_baseline(path: Path) -> tuple[dict, dict]:
    """Load per-component baseline JSONs. Returns (components, env)."""
    baseline = {}
    for name in COMPONENT_ORDER:
        file = path / f"{name}.json"
        if file.exists():
            baseline[name] = _load_json(file)
    env = _load_json(path / "env.json") if (path / "env.json").exists() else {}
    return baseline, env


def _voice_text(value) -> str | None:
    text = str(value or "").strip()
    return text or None


def resolve_baseline_voice(baseline: dict, baseline_dir: Path | None = None) -> tuple[str | None, str]:
    """Baseline TTS voice and where it came from; (None, 'unknown') if absent."""
    if baseline_dir is not None:
        meta_path = Path(baseline_dir) / "meta.json"
        if meta_path.exists():
            try:
                voice = _voice_text(_load_json(meta_path).get("voice"))
            except Exception:
                voice = None
            if voice:
                return voice, f"{meta_path} voice"
    tts = baseline.get("tts") or {}
    voice = _voice_text(tts.get("voice"))
    if voice:
        return voice, "tts.json voice"
    voice = _voice_text(_dig(tts, "request", "voice"))
    if voice:
        return voice, "tts.json request.voice"
    return None, "unknown"


def resolve_current_voice(meas: dict | None, cfg: dict | None = None) -> tuple[str | None, str]:
    """Voice actually sent by the TTS benchmark; falls back to config REF_FILE."""
    voice = _voice_text(_dig(meas or {}, "request", "voice"))
    if voice:
        return voice, "measurement request.voice"
    voice = _voice_text((cfg or {}).get("REF_FILE"))
    if voice:
        return voice, "config REF_FILE"
    return None, "unknown"


def resolve_programme_voice() -> str | None:
    """Informational: the live /api/programme voice is not what the gate measures."""
    try:
        from server.programme_state import programme_voice
        return _voice_text(programme_voice())
    except Exception:
        return None


def tts_voice_status(meas: dict | None, baseline: dict, *,
                     baseline_dir: Path | None = None, cfg: dict | None = None,
                     programme: str | None = None) -> dict:
    """Voice evidence for the tts.duration comparison.

    voice_match is "match" only when both voices are known and equal; a missing
    baseline/current voice is "unknown" and must not fail the duration check.
    """
    baseline_voice, baseline_source = resolve_baseline_voice(baseline, baseline_dir)
    current_voice, current_source = resolve_current_voice(meas, cfg)
    if current_voice and baseline_voice:
        match = "match" if current_voice.casefold() == baseline_voice.casefold() else "mismatch"
    else:
        match = "unknown"
    if programme is None:
        programme = resolve_programme_voice()
    return {
        "current_voice": current_voice or BASELINE_VOICE_UNKNOWN,
        "baseline_voice": baseline_voice or BASELINE_VOICE_UNKNOWN,
        "voice_match": match,
        "current_voice_source": current_source,
        "baseline_voice_source": baseline_source,
        "programme_voice": programme,
        "rebuild_command": VOICE_REBUILD_COMMAND,
    }


def baseline_version(env: dict) -> str:
    version = ROOT / "VERSION"
    if version.exists():
        return version.read_text(encoding="utf-8").strip()
    return str(env.get("version_file") or "unknown")


def validate_baseline(baseline: dict, components) -> list[str]:
    errs = []
    for name in components:
        if name not in baseline:
            errs.append(f"missing baseline tests/baseline/*/{name}.json")
            continue
        data = baseline[name]
        if name == "asr":
            if _dig(data, "batch", "latency_s", "p50") is None:
                errs.append("asr baseline missing batch.latency_s.p50")
            if _dig(data, "batch", "cer") is None:
                errs.append("asr baseline missing batch.cer")
            if _dig(data, "batch", "segments") is None:
                errs.append("asr baseline missing batch.segments")
            if not data.get("per_call"):
                errs.append("asr baseline missing per_call")
        elif name == "tts":
            for key in ("first_audio_s", "prebuffer_ready_s", "supply_ratio", "max_chunk_gap_s"):
                if _dig(data, "aggregate", key) is None:
                    errs.append(f"tts baseline missing aggregate.{key}")
            if not data.get("by_label"):
                errs.append("tts baseline missing by_label")
            if not data.get("per_call"):
                errs.append("tts baseline missing per_call")
        elif name == "llm":
            if _dig(data, "aggregate", "ttft_s", "p50") is None:
                errs.append("llm baseline missing aggregate.ttft_s.p50")
            if _dig(data, "aggregate", "total_s", "p50") is None:
                errs.append("llm baseline missing aggregate.total_s.p50")
            if not data.get("per_call"):
                errs.append("llm baseline missing per_call")
        elif name == "render":
            if _dig(data, "aggregate", "latency_s", "p50") is None:
                errs.append("render baseline missing aggregate.latency_s.p50")
            if not data.get("per_call"):
                errs.append("render baseline missing per_call")
        elif name == "e2e":
            if _dig(data, "host_speech", "final_to_audio_s", "p50") is None:
                errs.append("e2e baseline missing host_speech.final_to_audio_s.p50")
            if _dig(data, "asr", "cer") is None:
                errs.append("e2e baseline missing asr.cer")
            if data.get("transcript_count") is None:
                errs.append("e2e baseline missing transcript_count")
            if not data.get("host_actions"):
                errs.append("e2e baseline missing host_actions")
    return errs


def validate_config() -> list[str]:
    errs = []
    try:
        cfg = bench.read_config()
    except Exception as exc:
        return [f"cannot read config.yaml: {exc}"]
    for key in ("REF_FILE", "llm_model", "tts", "model"):
        if not cfg.get(key):
            errs.append(f"config.yaml missing {key}")
    if cfg.get("tts") != "omnitts":
        errs.append(f"config.yaml tts={cfg.get('tts')!r}, expected 'omnitts'")
    for key in ("omni_tts_prebuffer_sec", "omni_tts_initial_codec_chunk_frames"):
        if cfg.get(key) is None:
            errs.append(f"config.yaml missing {key}")
    return errs


def validate_runtime_imports(components) -> list[str]:
    import importlib
    modules = ["numpy", "requests", "soundfile", "yaml"]
    if "render" in components:
        modules.append("av")
    if "tts" in components:
        modules.append("resampy")
    if "e2e" in components:
        modules += ["aiohttp", "aiortc"]
    if "tts" in components or "asr" in components or "render" in components:
        modules.append("optimization.quality.eval_quality")
    if "llm" in components:
        modules += ["optimization.llm.bench_llm", "host.minutes.prompts"]
    errs = []
    for module in modules:
        try:
            importlib.import_module(module)
        except Exception as exc:
            errs.append(f"cannot import {module}: {exc}")
    return errs


def load_quality_thresholds() -> dict:
    if not QUALITY_THRESHOLDS_FILE.exists():
        return {}
    try:
        return _load_json(QUALITY_THRESHOLDS_FILE)
    except Exception:
        return {}


def _quality_module():
    try:
        from optimization.quality import eval_quality
        return eval_quality
    except Exception:
        return None


def _minutes_module():
    try:
        from optimization.llm import bench_llm
        return bench_llm
    except Exception:
        return None


def _production_minutes_baseline() -> dict | None:
    if not LLM_PROD_RESULT_FILE.exists():
        return None
    try:
        result = _load_json(LLM_PROD_RESULT_FILE)
    except Exception:
        return None
    rows = [r for r in (result.get("records") or [])
            if r.get("scenario") == "minutes_json" and r.get("ok") is True]
    if not rows:
        return None
    n = len(rows)

    def rate(key, truthy=True):
        if truthy:
            return sum(1 for r in rows if r.get(key) is True) / n
        return sum(1 for r in rows if r.get(key) is truthy) / n

    return {
        "source": str(LLM_PROD_RESULT_FILE.relative_to(ROOT)),
        "n": n,
        "json_valid_rate": rate("json_ok"),
        "schema_valid_rate": rate("schema_ok"),
        "finish_reason_length_rate": sum(
            1 for r in rows if r.get("finish_reason") == "length") / n,
        "keyword_rate": sum(
            (r.get("kw_hit") or 0) / (r.get("kw_total") or 1) for r in rows) / n,
        "owner_rate": rate("structured_owner_hit"),
        "due_rate": rate("structured_due_hit"),
        "max_chars": max((r.get("chars") or 0) for r in rows),
        "max_tokens": 600,
        "finish_reason_stop_rate": sum(
            1 for r in rows if r.get("finish_reason") == "stop") / n,
    }


def augment_baseline(baseline: dict, components, thresholds: dict) -> dict:
    """Attach completed workstream evidence to the in-memory baseline.

    Nothing is written to the committed baseline directory.  The gate JSON
    records every external source it used.
    """
    evidence = {"sources": {}, "warnings": [], "values": {}}
    if not thresholds:
        evidence["warnings"].append(
            "quality thresholds missing/unreadable; gate used its fail-closed "
            "code defaults")
    status = str(thresholds.get("status") or "")
    if status:
        evidence["sources"]["quality_thresholds"] = str(
            QUALITY_THRESHOLDS_FILE.relative_to(ROOT))
        evidence["values"]["quality_threshold_status"] = status
        if "PROPOSED" in status.upper():
            evidence["warnings"].append(
                "quality thresholds are PROPOSED (not product-approved); "
                "gate uses them as proposed acceptance limits")
    vc_status = str(_dig(thresholds, "voice_change", "status") or "")
    if vc_status:
        evidence["values"]["voice_change_threshold_status"] = vc_status
        if "PROPOSED" in vc_status.upper():
            evidence["warnings"].append(
                "voice_change thresholds are PROPOSED; the matcha_zh_baker "
                "old-voice similarity waiver is a product decision recorded in "
                "optimization/voice_ab/voice_ab_signoff.json")

    if "tts" in components and baseline.get("tts") is not None:
        sem = None
        source = None
        prod = None
        if QUALITY_TTS_PROD_FILE.exists():
            try:
                prod = _load_json(QUALITY_TTS_PROD_FILE)
                sem = _dig(prod, "aggregate", "cer_semantic_mean")
                source = str(QUALITY_TTS_PROD_FILE.relative_to(ROOT))
            except Exception as exc:
                evidence["warnings"].append(f"cannot read {QUALITY_TTS_PROD_FILE}: {exc}")
        if sem is None:
            sem = _dig(thresholds, "tts", "baseline_cer_semantic")
            source = "thresholds.json tts.baseline_cer_semantic"
        sem_value = _finite_number(sem)
        if sem_value is not None:
            baseline["tts"]["roundtrip_asr"] = {
                "cer": round(sem_value, 3),
                "semantic": True,
                "source": source,
                "raw": sem_value,
                "n": _dig(prod, "aggregate", "runs") if prod else None,
            }
            evidence["sources"]["tts_roundtrip_baseline"] = source
            evidence["values"]["tts_roundtrip_semantic_cer"] = round(sem_value, 3)
        elif sem is not None:
            evidence["warnings"].append(
                f"TTS round-trip semantic CER baseline is not numeric: {sem!r}; "
                "round-trip check will fail closed")

    if "llm" in components and baseline.get("llm") is not None:
        prod = _production_minutes_baseline()
        if prod:
            baseline["llm"]["minutes_json_baseline"] = prod
            baseline["llm"]["json_validity"] = prod["json_valid_rate"]
            evidence["sources"]["llm_minutes_baseline"] = prod["source"]
            evidence["values"]["llm_minutes_baseline"] = {
                k: prod[k] for k in ("n", "json_valid_rate", "schema_valid_rate",
                                     "finish_reason_length_rate", "keyword_rate",
                                     "owner_rate", "due_rate", "max_chars")
            }
        else:
            evidence["warnings"].append(
                "production LLM minutes baseline missing; using definitional 100% thresholds")
            baseline["llm"]["minutes_json_baseline"] = {
                "source": "definitional", "n": 0,
                "json_valid_rate": 1.0, "schema_valid_rate": 1.0,
                "finish_reason_length_rate": 0.0, "keyword_rate": 1.0,
                "owner_rate": 1.0, "due_rate": 1.0, "max_chars": None,
            }
    return evidence


def _baseline_minutes_probe(baseline: dict) -> dict | None:
    minutes = _dig(baseline, "llm", "minutes_json_baseline")
    if not minutes:
        return None
    n = int(minutes.get("n") or 0)
    if n <= 0:
        return None

    def count(rate):
        return int(round(float(rate or 0) * n))

    return {
        "reps": n,
        "valid": count(minutes.get("json_valid_rate")),
        "json_validity": float(minutes.get("json_valid_rate") or 0),
        "schema_validity": float(minutes.get("schema_valid_rate") or 0),
        "keyword_rate": float(minutes.get("keyword_rate") or 0),
        "owner_rate": float(minutes.get("owner_rate") or 0),
        "due_rate": float(minutes.get("due_rate") or 0),
        "finish_reasons": ["stop"] * (n - count(minutes.get("finish_reason_length_rate"))),
        "length_count": count(minutes.get("finish_reason_length_rate")),
        "max_chars": minutes.get("max_chars"),
        "synthetic_from_baseline": True,
        "source": minutes.get("source"),
    }


def _baseline_roundtrip(baseline: dict) -> dict | None:
    rt = _dig(baseline, "tts", "roundtrip_asr")
    if not rt:
        return None
    return {
        "cer": rt.get("cer"),
        "cer_semantic": rt.get("cer") if rt.get("semantic") else None,
        "n": rt.get("n"),
        "source": rt.get("source"),
        "synthetic_from_baseline": True,
    }


# ── component checkers ────────────────────────────────────────────


def evaluate_asr(meas, baseline, targets, thresholds=None) -> list[dict]:
    checks: list[dict] = []
    comp = "asr"
    if not meas or meas.get("error"):
        _add(checks, "asr.run", comp, "benchmark completed", None, None, "==",
             status="FAIL", detail=(meas or {}).get("error", "no measurement"))
        return checks

    b = _dig(baseline, "asr", "batch") or {}
    base_lat = _dig(b, "latency_s", "p50")
    target = targets.get("asr_latency")
    limit = target if target is not None else (base_lat * 1.15 if base_lat is not None else None)
    measured = _dig(meas, "batch", "latency_s", "p50")
    detail = "target override" if target is not None else "baseline p50 * 1.15"
    _add(checks, "asr.latency_p50", comp, "latency p50 (s)", measured, limit, "<=",
         baseline=base_lat, detail=detail)

    base_cer = _dig(b, "cer")
    limit = base_cer + 0.01 if base_cer is not None else None
    measured = _dig(meas, "batch", "cer")
    _add(checks, "asr.cer", comp, "CER (strict)", measured, limit, "<=",
         baseline=base_cer, detail="baseline CER + 0.01")

    expected = int(_dig(b, "segments") or 0)
    per_call = meas.get("per_call") or []
    errored = sum(1 for r in per_call if r.get("error"))
    ok_indices = {r.get("index") for r in per_call if r.get("latency_s") is not None}
    reported = int(_dig(meas, "batch", "segments") or 0)
    status = "PASS" if expected and reported == expected and len(ok_indices) >= expected and errored == 0 else "FAIL"
    _add(checks, "asr.segments", comp, f"segments {expected}/{expected}", f"{len(ok_indices)}/{expected}",
         f"{expected}/{expected}", "custom", baseline=expected, status=status,
         detail=f"reported={reported}, successful={len(ok_indices)}, errored_reps={errored}")

    quality = _quality_module()
    qthr = (thresholds or {}).get("asr", {})
    ok_rows = [r for r in per_call if r.get("ref") and r.get("hyp") is not None]
    if quality is None:
        _skip(checks, "asr.cer_semantic", comp, "CER (semantic)",
              "optimization.quality.eval_quality unavailable")
        _skip(checks, "asr.per_segment_cer_semantic", comp, "per-segment CER (semantic)",
              "optimization.quality.eval_quality unavailable")
    elif not ok_rows:
        base_sem = _limit_number(qthr.get("baseline_cer_semantic", 0.0), 0.0)
        allow = parse_percent_fraction(qthr.get("cer_max_pp_over_baseline", 1.0))
        limit = (base_sem + allow) if base_sem is not None and allow is not None else None
        _add(checks, "asr.cer_semantic", comp, "CER (semantic)", None,
             limit, "<=", status="FAIL", detail="no reference/hypothesis rows")
        _add(checks, "asr.per_segment_cer_semantic", comp, "per-segment CER (semantic)", None,
             _limit_number(qthr.get("per_segment_cer_max", 0.05)), "<=", status="FAIL",
             detail="no reference/hypothesis rows")
    else:
        edits = 0
        ref_chars = 0
        worst_seg = 0.0
        for row in ok_rows:
            c = quality.cer(row.get("ref") or "", row.get("hyp") or "", semantic=True)
            if c.get("cer") is None:
                continue
            edits += int(c.get("edits") or 0)
            ref_chars += int(c.get("ref_chars") or 0)
            worst_seg = max(worst_seg, float(c["cer"]))
        weighted = (edits / ref_chars) if ref_chars else None
        base_sem = _limit_number(qthr.get("baseline_cer_semantic", 0.0), 0.0)
        allow = parse_percent_fraction(qthr.get("cer_max_pp_over_baseline", 1.0))
        limit = (base_sem + allow) if base_sem is not None and allow is not None else None
        _add(checks, "asr.cer_semantic", comp, "CER (semantic)", weighted,
             limit, "<=", baseline=base_sem,
             detail="thresholds.json: baseline semantic CER + 1pp (PROPOSED); "
                    "invalid/missing thresholds fail closed")
        _add(checks, "asr.per_segment_cer_semantic", comp, "per-segment CER (semantic)",
             worst_seg, _limit_number(qthr.get("per_segment_cer_max", 0.05)), "<=",
             detail="thresholds.json per_segment_cer_max (PROPOSED)")
    return checks


def _keyword_rates(per_call, labels) -> dict:
    out = {}
    for label, keywords in labels.items():
        calls = [r for r in (per_call or []) if r.get("label") == label]
        if not calls:
            continue
        passed = sum(1 for r in calls if any(k in (r.get("text") or "") for k in keywords))
        out[label] = {"n": len(calls), "passed": passed, "rate": passed / len(calls)}
    return out


def evaluate_llm(meas, baseline, probe, targets, *, allow_missing_probe=False) -> list[dict]:
    checks: list[dict] = []
    comp = "llm"
    if not meas or meas.get("error"):
        _add(checks, "llm.run", comp, "benchmark completed", None, None, "==",
             status="FAIL", detail=(meas or {}).get("error", "no measurement"))
        return checks

    b = _dig(baseline, "llm", "aggregate") or {}
    base_ttft = _dig(b, "ttft_s", "p50")
    _add(checks, "llm.ttft_p50", comp, "TTFT p50 (s)", _dig(meas, "aggregate", "ttft_s", "p50"),
         base_ttft * 1.15 if base_ttft is not None else None, "<=",
         baseline=base_ttft, detail="baseline p50 * 1.15")

    base_total = _dig(b, "total_s", "p50")
    _add(checks, "llm.total_p50", comp, "total p50 (s)", _dig(meas, "aggregate", "total_s", "p50"),
         base_total * 1.15 if base_total is not None else None, "<=",
         baseline=base_total, detail="baseline p50 * 1.15")

    base_rates = _keyword_rates(baseline.get("llm", {}).get("per_call"), LLM_KEYWORDS)
    meas_rates = _keyword_rates(meas.get("per_call"), LLM_KEYWORDS)
    for label, keywords in LLM_KEYWORDS.items():
        base = base_rates.get(label)
        got = meas_rates.get(label)
        if got is None:
            # A completed benchmark with no calls for a label is missing
            # evidence, not a free pass.
            _add(checks, f"llm.keywords.{label}", comp,
                 f"keywords[{label}]", None, base["rate"] if base else None, ">=",
                 status="FAIL", detail=f"no measured calls for label {label}")
            continue
        if base is None:
            _add(checks, f"llm.keywords.{label}", comp,
                 f"keywords[{label}]", got["rate"], None, ">=",
                 status="FAIL", detail="no baseline calls for label")
            continue
        passed = got["passed"] / got["n"]
        _add(checks, f"llm.keywords.{label}", comp, f"keywords[{label}] pass rate",
             passed, base["rate"], ">=", baseline=base["rate"],
             detail=f"keywords={list(keywords)}; measured {got['passed']}/{got['n']}, "
                    f"baseline {base['passed']}/{base['n']}")

    base_minutes = _dig(baseline, "llm", "minutes_json_baseline") or {}
    base_json = base_minutes.get("json_valid_rate")
    if base_json is None:
        base_json = baseline.get("llm", {}).get("json_validity")
    json_min = 1.0
    schema_min = 1.0
    keyword_min = 1.0
    owner_min = 1.0
    due_min = 1.0
    baseline_detail = (f"production baseline {base_minutes.get('n', '?')} minutes: "
                       f"json={base_json}, schema={base_minutes.get('schema_valid_rate')}, "
                       f"keyword={base_minutes.get('keyword_rate')}, "
                       f"owner={base_minutes.get('owner_rate')}, "
                       f"due={base_minutes.get('due_rate')}; "
                       f"source={base_minutes.get('source')}")
    probe_checks = (
        ("llm.json_validity", "minutes JSON validity", "json_validity", json_min),
        ("llm.minutes_schema_validity", "minutes JSON schema validity", "schema_validity", schema_min),
        ("llm.minutes_keywords", "minutes keyword recall", "keyword_rate", keyword_min),
        ("llm.minutes_owner", "minutes structured owner", "owner_rate", owner_min),
        ("llm.minutes_due", "minutes structured due", "due_rate", due_min),
    )
    if probe is None:
        for cid, metric, _, limit in probe_checks:
            if allow_missing_probe:
                _skip(checks, cid, comp, metric, "probe not exercised")
            else:
                _add(checks, cid, comp, metric, None, limit, ">=", status="FAIL",
                     detail="minutes JSON probe missing")
        if allow_missing_probe:
            _skip(checks, "llm.finish_reason", comp, "minutes finish_reason", "probe not exercised")
        else:
            _add(checks, "llm.finish_reason", comp, "minutes finish_reason", None, 0, "==",
                 status="FAIL", detail="minutes JSON probe missing")
        return checks

    if probe.get("error"):
        for cid, metric, _, limit in probe_checks:
            _add(checks, cid, comp, metric, None, limit, ">=", status="FAIL",
                 detail=probe["error"])
        _add(checks, "llm.finish_reason", comp, "minutes finish_reason", None, 0, "==",
             status="FAIL", detail=probe["error"])
        return checks

    for cid, metric, key, limit in probe_checks:
        _add(checks, cid, comp, metric, probe.get(key), limit, ">=",
             baseline=base_minutes.get(key.replace("_validity", "_valid_rate")),
             detail=baseline_detail)
    length = int(probe.get("length_count") or 0)
    reasons = [r for r in (probe.get("finish_reasons") or []) if r]
    if length:
        status = "FAIL"
        detail = f"finish_reason=length on {length} rep(s): {reasons}"
    elif not reasons:
        # No finish_reason means truncation cannot be ruled out.  This used to
        # be SKIP and could let a silently truncated model pass.
        status = "FAIL"
        detail = "server did not return finish_reason; truncation cannot be ruled out"
    else:
        status = _compare(length, 0, "==")
        detail = f"finish_reasons={reasons}; {baseline_detail}"
    _add(checks, "llm.finish_reason", comp, "minutes finish_reason length", length, 0, "==",
         status=status, detail=detail)
    return checks


def evaluate_tts(meas, baseline, targets, *, roundtrip=None,
                 allow_missing_roundtrip=False, thresholds=None,
                 voice: dict | None = None) -> list[dict]:
    checks: list[dict] = []
    comp = "tts"
    if not meas or meas.get("error"):
        _add(checks, "tts.run", comp, "benchmark completed", None, None, "==",
             status="FAIL", detail=(meas or {}).get("error", "no measurement"))
        return checks

    voice = voice or tts_voice_status(meas, baseline)
    voice_ok = voice.get("voice_match") == "match"
    voice_detail = (f"baseline_voice={voice.get('baseline_voice')} "
                    f"current_voice={voice.get('current_voice')} "
                    f"voice_match={voice.get('voice_match')}")
    agg = _dig(meas, "aggregate") or {}
    bagg = _dig(baseline, "tts", "aggregate") or {}
    qthr = (thresholds or {}).get("tts", {})

    base_v = _dig(bagg, "first_audio_s", "p50")
    target = targets.get("tts_first_audio")
    limit = target if target is not None else (base_v * 1.10 if base_v is not None else None)
    _add(checks, "tts.first_audio_p50", comp, "first_audio p50 (s)",
         _dig(agg, "first_audio_s", "p50"), limit, "<=", baseline=base_v,
         detail="target override" if target is not None else "baseline p50 * 1.10")

    base_v = _dig(bagg, "prebuffer_ready_s", "p50")
    target = targets.get("tts_prebuffer")
    limit = target if target is not None else (base_v * 1.10 if base_v is not None else None)
    _add(checks, "tts.prebuffer_p50", comp, "prebuffer_ready p50 (s)",
         _dig(agg, "prebuffer_ready_s", "p50"), limit, "<=", baseline=base_v,
         detail="target override" if target is not None else "baseline p50 * 1.10")

    base_v = _dig(bagg, "supply_ratio", "p50")
    limit = min(0.80, base_v * 0.95) if base_v is not None else 0.80
    _add(checks, "tts.supply_ratio_p50", comp, "supply_ratio p50 (audio s / wall s)",
         _dig(agg, "supply_ratio", "p50"), limit, ">=", baseline=base_v,
         detail="min(0.80, baseline p50 * 0.95)")

    base_v = _dig(bagg, "max_chunk_gap_s", "p90")
    _add(checks, "tts.max_chunk_gap_p90", comp, "max_chunk_gap p90 (s)",
         _dig(agg, "max_chunk_gap_s", "p90"),
         base_v * 1.20 if base_v is not None else None, "<=",
         baseline=base_v, detail="baseline p90 * 1.20")

    base_rt = _dig(baseline, "tts", "roundtrip_asr", "cer")
    source = _dig(baseline, "tts", "roundtrip_asr", "source") or "baseline tts.roundtrip_asr.cer"
    semantic_rt = bool(_dig(baseline, "tts", "roundtrip_asr", "semantic"))
    if base_rt is None:
        base_rt = _dig(baseline, "asr", "batch", "cer")
        source = "ASR batch CER fallback (no dedicated round-trip baseline)"
        semantic_rt = False
    limit = base_rt + 0.01 if base_rt is not None else None
    metric_name = "round-trip ASR CER (semantic)" if semantic_rt else "round-trip ASR CER (strict)"
    if roundtrip is None:
        if allow_missing_roundtrip:
            _skip(checks, "tts.roundtrip_cer", comp, metric_name, "round-trip not exercised")
        else:
            _add(checks, "tts.roundtrip_cer", comp, metric_name, None, limit, "<=",
                 status="FAIL", detail="answer.wav round-trip evidence missing")
    elif roundtrip.get("error"):
        _add(checks, "tts.roundtrip_cer", comp, metric_name, None, limit, "<=",
             status="FAIL", detail=roundtrip["error"])
    else:
        measured_rt = roundtrip.get("cer_semantic") if semantic_rt else roundtrip.get("cer")
        _add(checks, "tts.roundtrip_cer", comp, metric_name, measured_rt,
             limit, "<=", baseline=base_rt,
             detail=f"n={roundtrip.get('n')}; baseline source: {source}; baseline + 0.01")

    by_label = _dig(baseline, "tts", "by_label") or {}
    rows = meas.get("per_call") or []
    duration_frac_max = parse_fraction_limit(qthr.get("duration_delta_pct_max", 0.15))
    details = []
    missing = []
    worst = 0.0
    any_duration = False
    for label in by_label:
        base_p50 = _dig(by_label, label, "audio_s", "p50")
        vals = [r["audio_s"] for r in rows
                if r.get("label") == label and r.get("audio_s") is not None]
        if base_p50 is None or not vals:
            missing.append(label)
            continue
        meas_p50 = bench.stats(vals)["p50"]
        delta = abs(meas_p50 - base_p50) / base_p50 if base_p50 else None
        if delta is None:
            missing.append(label)
            continue
        any_duration = True
        worst = max(worst, delta)
        details.append(f"{label}: {meas_p50:.3f}s vs {base_p50:.3f}s ({delta * 100:+.1f}%)")
    duration_pct = f"{duration_frac_max * 100:.1f}" if duration_frac_max is not None else "invalid"
    metric_name = f"audio duration within ±{duration_pct}% (soft WARN; voice-aware)"
    if missing:
        _add(checks, "tts.duration", comp, metric_name, f"missing {missing}",
             duration_frac_max, "<=", status="FAIL",
             detail="missing label(s): " + ", ".join(missing))
    elif not any_duration:
        # Missing comparable labels is missing evidence; do not silently skip.
        _add(checks, "tts.duration", comp, metric_name, None, duration_frac_max, "<=",
             status="FAIL", detail="no comparable labels in measurement/baseline")
    elif duration_frac_max is None:
        _add(checks, "tts.duration", comp, metric_name, worst, None, "<=",
             status="FAIL",
             detail="invalid/missing thresholds.json duration_delta_pct_max; "
                    "fail-closed (use 0.15 for 15% or 15 for 15%)")
    else:
        # Duration is advisory: green <=5%, WARN <=15%, FAIL >15% — but only
        # when both sides used the same voice.  A voice mismatch or a baseline
        # without voice metadata is not evidence about code quality, so it is
        # WARN with the rebuild command instead of FAIL.
        pass_frac = min(0.05, duration_frac_max)
        if worst <= pass_frac:
            status = "PASS"
        elif worst <= duration_frac_max:
            status = "WARN"
        else:
            status = "FAIL"
        if not voice_ok:
            status = "WARN"
            detail = (
                f"{voice_detail}; 基线音色与当前音色不一致或基线音色未知，"
                "本项不参与判定（不按跨音色偏差判 FAIL）；"
                f"重建命令: {VOICE_REBUILD_COMMAND}; " + "; ".join(details))
        else:
            detail = (
                f"{voice_detail}; thresholds.json duration_delta_pct_max="
                f"{duration_frac_max:g} ({duration_frac_max * 100:.1f}%, PROPOSED); "
                f"green <={pass_frac * 100:.1f}%, "
                f"WARN <={duration_frac_max * 100:.1f}%, "
                f"FAIL >{duration_frac_max * 100:.1f}%; "
                "same-text c1 CV evidence: s02 15.5%, s01 14.1%, s05 13.4%; "
                + "; ".join(details))
        _add(checks, "tts.duration", comp, metric_name, worst, duration_frac_max, "<=",
             status=status, detail=detail)
    return checks


# ── voice-change A/B checks ───────────────────────────────────────


def resolve_tts_profile(profile: str | None, voice_change: bool) -> str:
    """Resolve --tts-profile/--voice-change into a profile name."""
    if voice_change:
        if profile not in (None, VOICE_CHANGE_PROFILE):
            raise ValueError(
                f"--voice-change requires --tts-profile {VOICE_CHANGE_PROFILE}, "
                f"got {profile!r}")
        return VOICE_CHANGE_PROFILE
    return profile or BASELINE_TTS_PROFILE


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_signoff_audio(raw: str, signoff_path: Path) -> Path:
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate
    root_candidate = ROOT / candidate
    if root_candidate.exists():
        return root_candidate
    return signoff_path.parent / candidate


def _signoff_entry(data: dict, role: str, errors: list[str]) -> tuple[str | None, str | None]:
    entry = data.get(role)
    profile = audio = None
    if isinstance(entry, dict):
        profile = entry.get("profile")
        audio = entry.get("audio")
    elif isinstance(entry, str):
        profile = entry
    else:
        errors.append(f"{role} must be an object or profile string")
    hashes = data.get("audio_hashes")
    if audio is None and isinstance(hashes, dict):
        role_hash = hashes.get(role)
        if isinstance(role_hash, dict):
            audio = role_hash.get("path")
            if role_hash.get("sha256") is None:
                errors.append(f"audio_hashes[{role!r}] exists but has no sha256")
    if not isinstance(profile, str) or not profile.strip():
        errors.append(f"{role}.profile must be a non-empty string")
        profile = None
    if not isinstance(audio, str) or not audio.strip():
        errors.append(f"{role}.audio must be a non-empty WAV path")
        audio = None
    return profile, audio


def validate_voice_ab_signoff(
    signoff_path: str | Path | None = None,
    *,
    expected_profile: str = VOICE_CHANGE_PROFILE,
    expected_baseline: str = BASELINE_TTS_PROFILE,
) -> dict:
    """Validate the product signoff that alone waives old-voice similarity.

    Required top-level fields: approved_by, approved_at, baseline, candidate,
    audio_hashes, notes.  baseline/candidate are objects with `profile` and
    `audio`; audio_hashes maps each WAV path (or the role name) to its sha256.
    The candidate profile must match the profile under test and the referenced
    WAV bytes must hash exactly.
    """
    path = Path(signoff_path) if signoff_path else VOICE_AB_SIGNOFF_FILE
    out = {
        "path": str(path),
        "valid": False,
        "errors": [],
        "warnings": [],
        "signoff": None,
        "hashes": {},
    }
    errors = out["errors"]
    if not path.exists():
        errors.append(f"missing signoff file {path}")
        return out
    try:
        data = _load_json(path)
    except Exception as exc:
        errors.append(f"cannot read {path}: {exc}")
        return out
    if not isinstance(data, dict):
        errors.append("signoff must be a JSON object")
        return out
    out["signoff"] = data

    for field in ("approved_by", "approved_at", "baseline", "candidate",
                  "audio_hashes", "notes"):
        if field not in data:
            errors.append(f"missing required field {field!r}")
    approved_by = data.get("approved_by")
    if not isinstance(approved_by, str) or not approved_by.strip():
        errors.append("approved_by must be a non-empty string")
    approved_at = data.get("approved_at")
    if isinstance(approved_at, str) and approved_at.strip():
        try:
            datetime.fromisoformat(approved_at.strip().replace("Z", "+00:00"))
        except ValueError:
            errors.append(f"approved_at is not ISO-8601: {approved_at!r}")
    else:
        errors.append("approved_at must be an ISO-8601 date/time string")
    notes = data.get("notes")
    if not isinstance(notes, str) or not notes.strip():
        errors.append("notes must be a non-empty string (product decision rationale)")

    baseline_profile, baseline_audio = _signoff_entry(data, "baseline", errors)
    candidate_profile, candidate_audio = _signoff_entry(data, "candidate", errors)
    if baseline_profile is not None and baseline_profile != expected_baseline:
        errors.append(
            f"baseline.profile={baseline_profile!r}, expected {expected_baseline!r}")
    if candidate_profile is not None and candidate_profile != expected_profile:
        errors.append(
            f"candidate.profile={candidate_profile!r}, expected {expected_profile!r}")

    hashes = data.get("audio_hashes")
    if not isinstance(hashes, dict):
        errors.append("audio_hashes must be an object mapping WAV path/role to sha256")
        hashes = {}

    verified = {}
    for role, raw_audio in (("baseline", baseline_audio), ("candidate", candidate_audio)):
        if raw_audio is None:
            continue
        resolved = _resolve_signoff_audio(raw_audio, path)
        hash_value = None
        for key in (role, raw_audio, str(resolved)):
            entry = hashes.get(key)
            if isinstance(entry, dict):
                hash_value = entry.get("sha256")
            elif isinstance(entry, str):
                hash_value = entry
            if hash_value is not None:
                break
        if hash_value is None:
            errors.append(f"audio_hashes has no sha256 for {role} audio {raw_audio!r}")
            continue
        if not isinstance(hash_value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}",
                                                              hash_value.strip()):
            errors.append(f"audio_hashes[{role}] is not a sha256 hex digest")
            continue
        if not resolved.exists():
            errors.append(f"{role} audio file missing: {resolved}")
            continue
        try:
            actual = _sha256_file(resolved)
        except Exception as exc:
            errors.append(f"cannot hash {role} audio {resolved}: {exc}")
            continue
        if actual.lower() != hash_value.strip().lower():
            errors.append(
                f"sha256 mismatch for {role} audio {raw_audio!r}: "
                f"signoff={hash_value.strip().lower()} actual={actual.lower()}")
            continue
        verified[role] = {"path": str(resolved), "sha256": actual}

    if len(verified) == 2 and verified["baseline"]["sha256"] == verified["candidate"]["sha256"]:
        errors.append("baseline and candidate audio are the same file (identical sha256)")
    out["hashes"] = verified
    out["valid"] = not errors
    return out


def _voice_change_limits(thresholds: dict | None) -> tuple[dict, list[str]]:
    """Return effective hard limits plus errors for any attempted weakening.

    Missing values use the in-code ceilings.  Values looser than the ceilings
    are rejected (and the ceiling is still used), so editing thresholds.json
    cannot silently weaken the voice-change gate.
    """
    vc = (thresholds or {}).get("voice_change") or {}
    errors: list[str] = []
    limits = {}

    def max_limit(key, ceiling, parser):
        raw = vc[key] if key in vc else ceiling
        value = parser(raw)
        if value is None:
            errors.append(f"voice_change.{key} is invalid ({raw!r}); using {ceiling}")
            value = ceiling
        elif value < 0:
            errors.append(f"voice_change.{key} is negative ({raw!r}); using {ceiling}")
            value = ceiling
        elif value > ceiling:
            errors.append(
                f"voice_change.{key}={raw!r} is looser than the hard ceiling "
                f"{ceiling}; refused")
            value = ceiling
        limits[key] = value

    def min_limit(key, floor):
        raw = vc[key] if key in vc else floor
        value = _finite_number(raw)
        if value is None:
            errors.append(f"voice_change.{key} is invalid ({raw!r}); using {floor}")
            value = floor
        elif value < floor:
            errors.append(
                f"voice_change.{key}={raw!r} is looser than the hard floor "
                f"{floor}; refused")
            value = floor
        limits[key] = value

    max_limit("semantic_cer_max", VOICE_CHANGE_CEILINGS["semantic_cer_max"],
              _limit_number)
    max_limit("duration_delta_pct_max",
              VOICE_CHANGE_CEILINGS["duration_delta_pct_max"],
              parse_fraction_limit)
    max_limit("ttfb_s_max", VOICE_CHANGE_CEILINGS["ttfb_s_max"], _limit_number)
    max_limit("max_chunk_gap_p90_factor_max",
              VOICE_CHANGE_CEILINGS["max_chunk_gap_p90_factor_max"], _limit_number)
    max_limit("clipping_ratio_max", VOICE_CHANGE_CEILINGS["clipping_ratio_max"],
              _limit_number)
    min_limit("supply_ratio_min", VOICE_CHANGE_CEILINGS["supply_ratio_min"])
    min_limit("speaker_consistency_min",
              VOICE_CHANGE_CEILINGS["speaker_consistency_min"])
    if limits["speaker_consistency_min"] > 1.0:
        errors.append(
            f"voice_change.speaker_consistency_min="
            f"{limits['speaker_consistency_min']} is > 1.0; using "
            f"{VOICE_CHANGE_CEILINGS['speaker_consistency_min']}")
        limits["speaker_consistency_min"] = VOICE_CHANGE_CEILINGS[
            "speaker_consistency_min"]
    return limits, errors


def _measurement_clipping(meas: dict, media_dir: Path | None) -> tuple[float | None, str]:
    rows = (meas or {}).get("per_call") or []
    vals = [_finite_number(r.get("clipping_ratio")) for r in rows]
    vals = [v for v in vals if v is not None]
    if vals:
        return max(vals), f"per_call n={len(vals)}"
    if media_dir is None:
        return None, "no per_call clipping and no media_dir"
    tts_dir = Path(media_dir) / "tts"
    files = sorted(tts_dir.glob("*.wav")) if tts_dir.exists() else []
    if not files:
        return None, f"no clipping evidence under {tts_dir}"
    try:
        import numpy as np
    except Exception as exc:  # pragma: no cover
        return None, f"numpy unavailable: {exc}"
    wav_vals = []
    for wav in files:
        try:
            samples, _ = bench.load_mono(wav)
        except Exception as exc:
            return None, f"cannot read {wav}: {exc}"
        wav_vals.append(float(np.mean(np.abs(samples) >= 0.999)) if samples.size else 0.0)
    return max(wav_vals), f"wav files={[w.name for w in files]}"


def _speaker_consistency(meas: dict) -> tuple[float | None, str | None, bool]:
    """Return (min consistency, source, available).

    `available` is False only when embeddings were not supplied at all (explicit
    SKIP is allowed).  Supplied-but-unusable evidence is `available=True,
    value=None` and must FAIL.
    """
    raw = (meas or {}).get("speaker_consistency")
    if raw is None:
        return None, None, False
    if isinstance(raw, dict):
        if raw.get("available") is False:
            return None, str(raw.get("reason") or "embeddings unavailable"), False
        for key in ("min", "consistency_min", "similarity_min"):
            if raw.get(key) is not None:
                value = _finite_number(raw[key])
                return value, str(raw.get("source") or key), True
        scores = raw.get("scores")
        if isinstance(scores, list) and scores:
            vals = [_finite_number(v) for v in scores]
            vals = [v for v in vals if v is not None]
            if vals:
                return min(vals), str(raw.get("source") or "scores"), True
        return None, "speaker_consistency object has no usable min/scores", True
    value = _finite_number(raw)
    if value is None:
        return None, f"invalid speaker_consistency {raw!r}", True
    return value, "measurement speaker_consistency", True


def evaluate_voice_change(meas, baseline, roundtrip, thresholds=None, *,
                          profile: str = VOICE_CHANGE_PROFILE,
                          signoff_path: str | Path | None = None,
                          media_dir: Path | None = None,
                          check_performance: bool = True) -> list[dict]:
    """Strict A/B gate for a TTS voice change.

    The old-voice similarity check is waived only by a valid product signoff.
    Every other intelligibility/latency limit is hard and cannot be relaxed by
    thresholds.json (see _voice_change_limits).
    """
    checks: list[dict] = []
    comp = "tts"

    signoff = validate_voice_ab_signoff(
        signoff_path, expected_profile=profile, expected_baseline=BASELINE_TTS_PROFILE)
    if signoff["valid"]:
        data = signoff.get("signoff") or {}
        _add(checks, "tts.voice_ab_signoff", comp, "signed A/B approval",
             f"{data.get('approved_by')} @ {data.get('approved_at')}",
             "valid signoff + sha256 match", "custom", status="PASS",
             detail=f"{signoff['path']}; baseline/candidate WAV hashes match; "
                    f"notes={_dig(data, 'notes', default='')!s:.160}")
    else:
        _add(checks, "tts.voice_ab_signoff", comp, "signed A/B approval",
             "missing" if not Path(signoff["path"]).exists() else "invalid",
             "valid signoff + sha256 match", "custom", status="FAIL",
             detail="; ".join(signoff["errors"])[:600])

    limits, limit_errors = _voice_change_limits(thresholds)
    _add(checks, "tts.voice_ab_thresholds", comp,
         "voice-change limits not weakened", "ok" if not limit_errors else "weakened",
         "hard ceilings enforced in code", "custom",
         status="PASS" if not limit_errors else "FAIL",
         detail="; ".join(limit_errors)[:600] or
                "thresholds.json voice_change <= in-code ceilings")

    if signoff["valid"]:
        data = signoff.get("signoff") or {}
        _skip(checks, "tts.old_voice_similarity", comp,
              "old-voice speaker similarity",
              f"WAIVED for {profile} by approved signoff ({data.get('approved_by')} "
              f"at {data.get('approved_at')}); product decision, A/B WAV hashes verified")
    else:
        _skip(checks, "tts.old_voice_similarity", comp,
              "old-voice speaker similarity",
              "NOT waived: signoff missing/invalid (see tts.voice_ab_signoff)")

    if not check_performance:
        return checks
    if not meas or meas.get("error"):
        _add(checks, "tts.vc_run", comp, "voice-change benchmark completed", None,
             None, "==", status="FAIL",
             detail=(meas or {}).get("error", "no measurement"))
        return checks

    agg = _dig(meas, "aggregate") or {}
    bagg = _dig(baseline, "tts", "aggregate") or {}
    sem_limit = limits["semantic_cer_max"]

    if roundtrip is None:
        _add(checks, "tts.vc_semantic_cer", comp,
             f"voice-change semantic CER <= {sem_limit:g}", None, sem_limit, "<=",
             status="FAIL", detail="round-trip ASR evidence missing")
    elif roundtrip.get("error"):
        _add(checks, "tts.vc_semantic_cer", comp,
             f"voice-change semantic CER <= {sem_limit:g}", None, sem_limit, "<=",
             status="FAIL", detail=roundtrip["error"])
    else:
        measured = roundtrip.get("cer_semantic")
        _add(checks, "tts.vc_semantic_cer", comp,
             f"voice-change semantic CER <= {sem_limit:g}", measured, sem_limit, "<=",
             detail=f"n={roundtrip.get('n')}; answer.wav round-trip; "
                    f"hard intelligibility limit (no waiver)")

    duration_limit = limits["duration_delta_pct_max"]
    by_label = _dig(baseline, "tts", "by_label") or {}
    rows = meas.get("per_call") or []
    worst = None
    missing = []
    details = []
    for label in by_label:
        base_p50 = _dig(by_label, label, "audio_s", "p50")
        vals = [r["audio_s"] for r in rows
                if r.get("label") == label and r.get("audio_s") is not None]
        if base_p50 is None or not vals:
            missing.append(label)
            continue
        meas_p50 = bench.stats(vals)["p50"]
        delta = abs(meas_p50 - base_p50) / base_p50 if base_p50 else None
        if delta is None:
            missing.append(label)
            continue
        worst = delta if worst is None else max(worst, delta)
        details.append(f"{label}: {delta * 100:+.1f}%")
    if missing:
        _add(checks, "tts.vc_duration", comp,
             f"voice-change duration <= {duration_limit * 100:.1f}%", None,
             duration_limit, "<=", status="FAIL",
             detail="missing label(s): " + ", ".join(missing))
    elif worst is None:
        _add(checks, "tts.vc_duration", comp,
             f"voice-change duration <= {duration_limit * 100:.1f}%", None,
             duration_limit, "<=", status="FAIL", detail="no comparable labels")
    else:
        _add(checks, "tts.vc_duration", comp,
             f"voice-change duration <= {duration_limit * 100:.1f}%", worst,
             duration_limit, "<=",
             detail="hard (generic tts.duration stays advisory); " + "; ".join(details))

    _add(checks, "tts.vc_supply_ratio", comp,
         f"voice-change supply ratio >= {limits['supply_ratio_min']:g}",
         _dig(agg, "supply_ratio", "p50"), limits["supply_ratio_min"], ">=",
         detail="hard; audio seconds per wall second")

    _add(checks, "tts.vc_ttfb", comp,
         f"voice-change TTFB <= {limits['ttfb_s_max']:g}s",
         _dig(agg, "first_audio_s", "p50"), limits["ttfb_s_max"], "<=",
         detail="hard; first audio sample p50 used as TTFB proxy")

    base_gap = _dig(bagg, "max_chunk_gap_s", "p90")
    gap_limit = (base_gap * limits["max_chunk_gap_p90_factor_max"]
                 if base_gap is not None else None)
    _add(checks, "tts.vc_max_gap_p90", comp,
         "voice-change max chunk gap p90 <= baseline p90",
         _dig(agg, "max_chunk_gap_s", "p90"), gap_limit, "<=",
         baseline=base_gap,
         detail=f"factor={limits['max_chunk_gap_p90_factor_max']:g}; baseline p90="
                f"{base_gap}; missing baseline fails closed")

    clip_value, clip_source = _measurement_clipping(meas, media_dir)
    if clip_value is None:
        _add(checks, "tts.vc_clipping", comp,
             f"voice-change clipping ratio <= {limits['clipping_ratio_max']:g}",
             None, limits["clipping_ratio_max"], "<=", status="FAIL",
             detail=f"no clipping evidence: {clip_source}")
    else:
        _add(checks, "tts.vc_clipping", comp,
             f"voice-change clipping ratio <= {limits['clipping_ratio_max']:g}",
             clip_value, limits["clipping_ratio_max"], "<=",
             detail=f"hard; source: {clip_source}")

    consistency, consistency_source, consistency_available = _speaker_consistency(meas)
    if not consistency_available:
        _skip(checks, "tts.vc_speaker_consistency", comp,
              "candidate speaker consistency",
              "embeddings unavailable; A/B LISTEN evidence still required "
              f"({consistency_source or 'no speaker_consistency supplied'})")
    elif consistency is None:
        _add(checks, "tts.vc_speaker_consistency", comp,
             f"candidate speaker consistency >= {limits['speaker_consistency_min']:g}",
             None, limits["speaker_consistency_min"], ">=", status="FAIL",
             detail=f"embeddings supplied but unusable: {consistency_source}")
    else:
        _add(checks, "tts.vc_speaker_consistency", comp,
             f"candidate speaker consistency >= {limits['speaker_consistency_min']:g}",
             consistency, limits["speaker_consistency_min"], ">=",
             detail=f"hard when embeddings are available; source: {consistency_source}")
    return checks


def evaluate_render(meas, baseline, targets, thresholds=None) -> list[dict]:
    checks: list[dict] = []
    comp = "render"
    if not meas or meas.get("error"):
        _add(checks, "render.run", comp, "benchmark completed", None, None, "==",
             status="FAIL", detail=(meas or {}).get("error", "no measurement"))
        return checks

    qvideo = (thresholds or {}).get("video", {}) or {}
    duration_tol = _threshold_number(qvideo, "duration_tolerance_s", 0.1)
    fps_tol = _threshold_number(qvideo, "fps_tolerance", 0.01)

    base_lat = _dig(baseline, "render", "aggregate", "latency_s", "p50")
    target = targets.get("render_latency")
    limit = target if target is not None else (base_lat * 1.10 if base_lat is not None else None)
    _add(checks, "render.latency_p50", comp, "latency p50 (s)",
         _dig(meas, "aggregate", "latency_s", "p50"), limit, "<=", baseline=base_lat,
         detail="target override" if target is not None else "baseline p50 * 1.10")

    rows = meas.get("per_call") or []
    fps = [r.get("fps") for r in rows]
    if not rows or any(v is None for v in fps):
        _add(checks, "render.fps", comp, "fps >= 24", None, 24, ">=", status="FAIL",
             detail=f"fps missing in {len(rows)} row(s)")
    else:
        _add(checks, "render.fps", comp, "fps >= 24", min(fps), 24, ">=",
             detail=f"fps per rep={fps}")

    ref_fps = _dig(baseline, "render", "per_call", default=[]) or []
    ref_fps = ref_fps[0].get("fps") if ref_fps else None
    ref_fps = float(ref_fps or 25.0)
    if not rows or any(v is None for v in fps):
        _add(checks, "render.fps_tolerance", comp, f"fps within ±{fps_tol} of {ref_fps}",
             None, fps_tol, "<=", status="FAIL", detail="fps missing")
    else:
        worst_fps_delta = max(abs(float(v) - ref_fps) for v in fps)
        _add(checks, "render.fps_tolerance", comp, f"fps within ±{fps_tol} of {ref_fps}",
             worst_fps_delta, fps_tol, "<=", detail="thresholds.json fps_tolerance (PROPOSED)")

    deltas = []
    missing = []
    frame_deltas = []
    frame_missing = []
    for row in rows:
        video = row.get("video_s")
        audio = row.get("input_audio_s")
        if video is None or audio is None:
            missing.append(row)
        else:
            deltas.append(abs(float(video) - float(audio)))
        frames = row.get("frames")
        row_fps = row.get("fps")
        if frames is None or audio is None or row_fps is None:
            frame_missing.append(row)
        else:
            expected_frames = int(round(float(audio) * float(row_fps)))
            frame_deltas.append(abs(int(frames) - expected_frames))
    if not rows or missing:
        _add(checks, "render.duration", comp, f"video duration within ±{duration_tol}s",
             None, duration_tol, "<=", status="FAIL", detail="video_s or input_audio_s missing")
    else:
        _add(checks, "render.duration", comp, f"video duration within ±{duration_tol}s",
             max(deltas), duration_tol, "<=",
             detail="thresholds.json duration_tolerance_s (PROPOSED); "
                    + "; ".join(f"{r.get('video_s')}s vs {r.get('input_audio_s')}s" for r in rows))
    if not rows or frame_missing:
        _add(checks, "render.frame_count", comp, "frame count exact vs input audio/fps",
             None, 0, "==", status="FAIL", detail="frames/fps/input_audio_s missing")
    else:
        _add(checks, "render.frame_count", comp, "frame count exact vs input audio/fps",
             max(frame_deltas), 0, "==",
             detail="thresholds.json frame_count_exact (PROPOSED); "
                    + "; ".join(f"{r.get('frames')} frames @ {r.get('fps')} fps for "
                                f"{r.get('input_audio_s')}s" for r in rows))
    return checks


def evaluate_video_quality_evidence(thresholds: dict | None) -> list[dict]:
    """Validate the committed paired calibration corpus against thresholds.json.

    The gate's render benchmark has no same-audio reference MP4, so PSNR/SSIM
    cannot be computed for a new candidate here.  These checks keep the
    calibration evidence honest; a render model change must supply a new paired
    `video_paired_*.json` produced by optimization/quality/eval_quality.py.
    """
    checks: list[dict] = []
    comp = "render"
    qvideo = (thresholds or {}).get("video", {}) or {}
    files = sorted(QUALITY_DIR.glob(QUALITY_VIDEO_GLOB))
    if not files:
        # Missing quality evidence is a failure, not a free pass: the gate
        # promises it refuses to pass when evidence is missing.
        _add(checks, "quality.video_pairs", comp, "paired video quality evidence",
             None, 1, ">=", status="FAIL",
             detail="no optimization/quality/results/video_paired_*.json")
        return checks
    loaded = []
    for path in files:
        try:
            loaded.append((path, _load_json(path)))
        except Exception as exc:
            checks.append({
                "id": "quality.video_pairs", "component": comp,
                "metric": "paired video quality evidence", "measured": None,
                "threshold": None, "op": "", "baseline": None,
                "detail": f"cannot read {path.name}: {exc}", "status": "FAIL",
            })
            return checks
    names = ", ".join(p.name for p, _ in loaded)
    passed = sum(1 for _, d in loaded if d.get("pass") is True)
    _add(checks, "quality.video_pairs", comp, "paired video quality evidence",
         f"{passed}/{len(loaded)}", f"{len(loaded)}/{len(loaded)}", "custom",
         status="PASS" if passed == len(loaded) else "FAIL",
         detail=f"{names}; each file must pass its own required checks")
    metrics = [
        ("quality.video_psnr_full", "paired full PSNR mean (dB)", "psnr_full",
         "psnr_full_db_min", 28.0),
        ("quality.video_ssim_full", "paired full SSIM mean", "ssim_full",
         "ssim_full_min", 0.95),
        ("quality.video_psnr_face", "paired face PSNR mean (dB)", "psnr_face",
         "psnr_face_db_min", 25.0),
        ("quality.video_ssim_face", "paired face SSIM mean", "ssim_face",
         "ssim_face_min", 0.92),
        ("quality.video_ssim_mouth", "paired mouth SSIM mean", "ssim_mouth",
         "ssim_mouth_min", 0.85),
    ]
    for cid, label, metric, thr_key, default in metrics:
        vals = []
        for _, data in loaded:
            value = _finite_number(_dig(data, "metrics", metric, "mean"))
            if value is not None:
                vals.append(value)
        limit = _threshold_number(qvideo, thr_key, default)
        _add(checks, cid, comp, label, min(vals) if len(vals) == len(loaded) else None, limit, ">=",
             detail=f"thresholds.json {thr_key} (PROPOSED); files={len(loaded)}; "
                    "invalid/missing threshold fails closed")
    frame_ok = True
    paired_frames = []
    for _, data in loaded:
        fd = _dig(data, "metrics", "frames_decoded") or {}
        ref, cand, paired = fd.get("ref"), fd.get("cand"), fd.get("paired")
        paired_frames.append(paired)
        if not all(type(n) is int and n > 0 for n in (ref, cand, paired)) or not ref == cand == paired:
            frame_ok = False
    _add(checks, "quality.video_frame_count", comp, "paired frame count exact",
         "yes" if frame_ok else "no", "yes", "custom",
         status="PASS" if frame_ok else "FAIL",
         detail=f"thresholds.json frame_count_exact (PROPOSED); paired={paired_frames}")
    return checks


def evaluate_e2e(meas, baseline, evidence, targets, *, allow_missing_evidence=False) -> list[dict]:
    checks: list[dict] = []
    comp = "e2e"
    if not meas or meas.get("error"):
        _add(checks, "e2e.run", comp, "benchmark completed", None, None, "==",
             status="FAIL", detail=(meas or {}).get("error", "no measurement"))
        return checks

    be = baseline.get("e2e") or {}
    expected_frames = be.get("source_frames")
    if expected_frames is None and be.get("wav_s") is not None:
        expected_frames = int(math.ceil(float(be["wav_s"]) * 10))
    expected_frames = int(expected_frames or 1665)
    if evidence is not None and evidence.get("error") and allow_missing_evidence:
        evidence = None

    if evidence is None:
        if allow_missing_evidence:
            _skip(checks, "e2e.frames", comp, f"WAV frames {expected_frames}", "baseline artifact unavailable")
            _skip(checks, "e2e.feed", comp, "feed accepted", "baseline artifact unavailable")
            _skip(checks, "e2e.errors", comp, "no server ERROR", "baseline artifact unavailable")
            _skip(checks, "e2e.feeder_complete", comp, "WAV feeder completed", "baseline artifact unavailable")
            _skip(checks, "e2e.runner_stop", comp, "no early runner stop", "baseline artifact unavailable")
        else:
            _add(checks, "e2e.frames", comp, f"WAV frames {expected_frames}", None, expected_frames, ">=",
                 status="FAIL", detail="result.json artifact missing")
            _add(checks, "e2e.feed", comp, "feed accepted", None, 200, "==",
                 status="FAIL", detail="result.json artifact missing")
            _add(checks, "e2e.errors", comp, "no server ERROR", None, 0, "==",
                 status="FAIL", detail="result.json artifact missing")
            _add(checks, "e2e.feeder_complete", comp, "WAV feeder completed", None,
                 expected_frames, ">=", status="FAIL", detail="result.json/server_log artifact missing")
            _add(checks, "e2e.runner_stop", comp, "no early runner stop", None, 0, "==",
                 status="FAIL", detail="result.json/server_log artifact missing")
    else:
        expected_frames = int(evidence.get("expected_frames") or expected_frames)
        feeder_frames = evidence.get("feeder_frames")
        frames = max([x for x in (evidence.get("max_source_frames"), feeder_frames)
                      if x is not None], default=None)
        _add(checks, "e2e.frames", comp, f"WAV frames {expected_frames}", frames,
             expected_frames, ">=", detail=f"polls_max={evidence.get('max_source_frames')}, "
                                         f"feeder={feeder_frames}; feed_status="
                                         f"{evidence.get('feed_status')}")
        feed_status = evidence.get("feed_status")
        _add(checks, "e2e.feed", comp, "feed accepted", feed_status, 200, "==")

        if feeder_frames is None:
            _add(checks, "e2e.feeder_complete", comp, "WAV feeder completed", None,
                 expected_frames, ">=", status="FAIL",
                 detail="server_log.txt missing 'WAV feeder completed' line")
        else:
            _add(checks, "e2e.feeder_complete", comp, "WAV feeder completed",
                 feeder_frames, expected_frames, ">=",
                 detail=f"feeder_t={evidence.get('feeder_t')}")

        error_count = evidence.get("error_count")
        if error_count is None:
            _skip(checks, "e2e.errors", comp, "no server ERROR", "server_log.txt unavailable/empty")
        else:
            _add(checks, "e2e.errors", comp, "no server ERROR", error_count, 0, "==",
                 detail="; ".join(evidence.get("error_lines") or [])[:300])

        stop_count = evidence.get("early_stop_count")
        if stop_count is None:
            _skip(checks, "e2e.runner_stop", comp, "no early runner stop", "server_log.txt unavailable/empty")
        else:
            feeder_t = evidence.get("feeder_t")
            stop_ok = (stop_count == 0) or bool(evidence.get("feeder_before_stop"))
            _add(checks, "e2e.runner_stop", comp, "no runner stop before WAV completion",
                 stop_count, 0, "==",
                 status="PASS" if stop_ok else "FAIL",
                 detail=(f"feeder_t={feeder_t}, early_stops={evidence.get('early_stops')}; "
                         "pass if feeder completed first or no early stop"))

    _add(checks, "e2e.transcript", comp, "transcript count >= 13",
         meas.get("transcript_count"), 13, ">=", baseline=be.get("transcript_count"))

    required = list(E2E_REQUIRED_ACTIONS)
    kinds = [a.get("kind") for a in (meas.get("host_actions") or [])]
    missing = [k for k in required if k not in kinds]
    _add(checks, "e2e.actions", comp, "host actions opening/answer/advance/closing",
         f"{len(required) - len(missing)}/{len(required)}", f"{len(required)}/{len(required)}",
         "custom", status="PASS" if not missing else "FAIL",
         detail=f"missing={missing}; kinds={kinds}")

    base_cer = _dig(be, "asr", "cer")
    limit = base_cer + 0.01 if base_cer is not None else None
    _add(checks, "e2e.asr_cer", comp, "ASR CER", _dig(meas, "asr", "cer"), limit, "<=",
         baseline=base_cer, detail="baseline CER + 0.01")

    base_final = _dig(be, "host_speech", "final_to_audio_s", "p50")
    target = targets.get("final_audio")
    limit = target if target is not None else (base_final * 1.10 if base_final is not None else None)
    measured_final = _dig(meas, "host_speech", "final_to_audio_s", "p50")
    final_detail = "target override" if target is not None else "baseline p50 * 1.10"
    # For a current run, missing/incomplete observation is not an all-cache
    # hit, and action->audio (a different origin) is not final->audio. Keep
    # the legacy approximation for historical baseline reconstruction only.
    def latency(value):
        n = _finite_number(value)
        return n if n is not None and n >= 0 else None

    lines = (meas.get("host_speech") or {}).get("per_line") or []
    live_lines = [x for x in lines if x.get("kind") not in ("opening", "closing")]
    live_values = [latency(x.get("final_to_audio_s")) for x in live_lines]
    pcm = meas.get("pcm_audio")
    pcm_rows = (pcm or {}).get("per_action") or []
    incomplete_pcm = pcm is not None and (
        not pcm_rows or any(latency(x.get("final_to_audio_s")) is None for x in pcm_rows))
    cache_only = (evidence or {}).get("verified_all_cache", False)
    historical = allow_missing_evidence and evidence is None and not lines and pcm is None
    if measured_final is None and historical:
        measured_final = _dig(meas, "host_audio", "first_audio_after_action_s", "p50")
        if measured_final is not None:
            final_detail += "; all-cache: host_audio action->first_audio (historical estimate)"
    if incomplete_pcm:
        final_detail += "; receiver onset missing for one or more responses"
    _add(checks, "e2e.final_to_audio_p50", comp, "final_to_audio p50 (s)",
         latency(measured_final), limit, "<=", baseline=base_final, detail=final_detail,
         status="FAIL" if incomplete_pcm else None)

    if live_values:
        # A missing/negative attempted answer is not discarded from the tail.
        live_max = max(live_values) if None not in live_values else None
        _add(checks, "e2e.live_final_to_audio", comp, "live miss final_to_audio (s)",
             live_max, limit, "<=", baseline=None,
             detail="live per_line max; target override, not cache p50")
    elif cache_only or historical:
        _skip(checks, "e2e.live_final_to_audio", comp,
              "live miss final_to_audio (s)", "no live miss (all cache hits)")
    else:
        # 开场/收场 live 合成是已知待办（#483 三步第 3 步：缓存种子仍写“鲲语”，
        # 主持人已改“小泰”），不在此条修；附注让 verified_all_cache=False 有出处。
        detail = "no live latency or positive all-cache evidence"
        if evidence is not None:
            detail += "; 小泰开场/收场缓存待重录（#483 三步第 3 步）"
        _add(checks, "e2e.live_final_to_audio", comp, "live miss final_to_audio (s)",
             None, limit, "<=", detail=detail)

    target = targets.get("opening_audio")
    if target is not None:
        measured_opening = _dig(meas, "host_speech", "opening_from_feed_s")
        if measured_opening is None and pcm is None:
            measured_opening = _dig(meas, "host_audio", "opening_first_audio", "first_audio_s")
        _add(checks, "e2e.opening_audio", comp, "opening feed->first audio (s)",
             latency(measured_opening), target, "<=",
             baseline=_dig(be, "host_speech", "opening_from_feed_s"),
             detail="target override" if measured_opening is not None
             else "target override; no opening audio sample")
    return checks


# ── extra probes ──────────────────────────────────────────────────


def run_minutes_probe(cfg: dict, reps: int = 2) -> dict:
    """Run the production minutes prompt/schema, not a synthetic JSON prompt.

    Uses host/minutes/prompts.build_messages and optimization/llm/bench_llm's
    strict schema validator, so the result is comparable to the committed
    39/39 production baseline.
    """
    bench_llm = _minutes_module()
    if bench_llm is None:
        return {"error": "optimization.llm.bench_llm unavailable", "reps": 0}
    try:
        from host.minutes import prompts
        cases = bench_llm.minutes_cases(prompts)
    except Exception as exc:
        return {"error": f"cannot load production minutes cases: {exc}", "reps": 0}

    rows = []
    reasons = []
    for rep in range(reps):
        case = cases[rep % len(cases)]
        body = {
            "model": cfg.get("llm_model") or "qwen35b",
            "messages": case["messages"],
            "max_tokens": case.get("max_tokens") or 600,
            "temperature": 0.0,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        extra = bench.thinking_off_extra_body()
        if extra:
            body.update(extra)
        t0 = time.perf_counter()
        rec = {
            "rep": rep, "case_id": case["id"], "ok": False,
            "json_ok": False, "schema_ok": False,
            "finish_reason": None, "text": "", "chars": 0,
            "kw_rate": 0.0, "owner_hit": False, "due_hit": False,
            "schema": None,
        }
        try:
            r = bench.requests.post(f"{bench.LLM_URL}/chat/completions", json=body,
                                    stream=True, timeout=(3, 60))
            r.raise_for_status()
            parts = []
            finish = None
            for line in r.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                for choice in obj.get("choices") or []:
                    if choice.get("finish_reason"):
                        finish = choice["finish_reason"]
                    piece = (choice.get("delta") or {}).get("content")
                    if piece:
                        parts.append(piece)
            text = "".join(parts).strip()
            schema, parsed = bench_llm.validate_minutes(text, case["turn_texts"])
            kw_hit, kw_total, _ = bench_llm.keyword_hits(
                schema.get("items_text", ""), case.get("expected_groups") or [])
            items = (parsed or {}).get("items") if isinstance(parsed, dict) else None
            owner_hit = any(
                isinstance(i, dict) and (i.get("owner") or "") == case.get("expect_owner")
                for i in (items or []))
            due_hit = any(
                isinstance(i, dict) and (i.get("due") or "") == case.get("expect_due")
                for i in (items or []))
            rec.update({
                "ok": True,
                "json_ok": bool(schema.get("json_ok")),
                "schema_ok": bool(schema.get("schema_ok")),
                "finish_reason": finish,
                "text": text[:1500],
                "chars": len(text),
                "kw_rate": (kw_hit / kw_total) if kw_total else 1.0,
                "owner_hit": owner_hit,
                "due_hit": due_hit,
                "schema": schema,
                "total_s": round(time.perf_counter() - t0, 4),
            })
        except Exception as exc:
            rec["error"] = str(exc)
            rec["total_s"] = round(time.perf_counter() - t0, 4)
        reasons.append(rec.get("finish_reason"))
        rows.append(rec)

    n = len(rows)
    valid = sum(1 for r in rows if r.get("json_ok"))
    schema_valid = sum(1 for r in rows if r.get("schema_ok"))
    keyword_rate = (sum(float(r.get("kw_rate") or 0) for r in rows) / n) if n else None
    owner_rate = (sum(1 for r in rows if r.get("owner_hit")) / n) if n else None
    due_rate = (sum(1 for r in rows if r.get("due_hit")) / n) if n else None
    return {
        "reps": n,
        "valid": valid,
        "json_validity": (valid / n) if n else None,
        "schema_validity": (schema_valid / n) if n else None,
        "keyword_rate": keyword_rate,
        "owner_rate": owner_rate,
        "due_rate": due_rate,
        "finish_reasons": reasons,
        "length_count": sum(1 for x in reasons if x == "length"),
        "max_chars": max((r.get("chars") or 0) for r in rows) if rows else None,
        "case_ids": [r.get("case_id") for r in rows],
        "per_rep": rows,
    }


def run_tts_roundtrip(media_dir: Path, reps: int = 2) -> dict:
    answer = media_dir / "tts" / "answer.wav"
    if not answer.exists():
        return {"error": f"missing {answer}"}
    quality = _quality_module()
    if quality is None:
        return {"error": "optimization.quality.eval_quality unavailable"}
    try:
        audio, rate = bench.load_mono(answer)
        if rate != 16000:
            import resampy
            audio = resampy.resample(audio.astype("float32"), rate, 16000)
        wav = bench.wav_bytes(audio)
        ref = dict(bench.TTS_TEXTS)["answer"]
        rows = []
        for rep in range(reps):
            hyp, latency = bench.asr_request(wav)
            strict = quality.cer(ref, hyp, semantic=False)
            semantic = quality.cer(ref, hyp, semantic=True)
            rows.append({
                "rep": rep, "hyp": hyp,
                "cer": round(float(strict["cer"]), 4) if strict.get("cer") is not None else None,
                "cer_semantic": round(float(semantic["cer"]), 4)
                if semantic.get("cer") is not None else None,
                "edit_distance": strict.get("edits"),
                "ref_chars": strict.get("ref_chars"),
                "latency_s": round(latency, 4),
            })
        semantic_vals = [r["cer_semantic"] for r in rows
                         if r.get("cer_semantic") is not None]
        strict_vals = [r["cer"] for r in rows if r.get("cer") is not None]
        if not semantic_vals:
            return {"error": "semantic CER unavailable", "per_rep": rows}
        return {
            "cer": bench.stats(strict_vals)["p50"] if strict_vals else None,
            "cer_semantic": bench.stats(semantic_vals)["p50"],
            "n": len(rows), "per_rep": rows, "ref": ref,
            "audio_s": round(len(audio) / 16000, 3),
        }
    except Exception as exc:
        return {"error": str(exc), "traceback": traceback.format_exc()}


def _is_injected_test_error(line: str) -> bool:
    """故障注入类单测写的 ERROR 日志不算 e2e 服务端错误。

    `tests.test_voice_failover` 会故意用 http://invalid 和伪造的半截流验证兜底；
    这些日志和 e2e 共用 logs/app.log，若不排除，门禁会把“测试注入的故障”
    当成生产 ERROR（2026-12-08 07:12 gate 的 e2e.errors=2 即此类）。
    """
    text = str(line or "")
    return ("http://invalid" in text
            or "sensetime tts stream error: partial stream" in text
            or "OmniTTS 服务不可达 http://invalid" in text)


def _read_e2e_evidence(artifact_dir: Path | None) -> dict | None:
    if artifact_dir is None or not (artifact_dir / "result.json").exists():
        return None
    result = _load_json(artifact_dir / "result.json")
    polls = result.get("polls") or []
    final = result.get("final_status") or {}
    frames = [p.get("source_frames") for p in polls if p.get("source_frames") is not None]
    if final.get("source_frames") is not None:
        frames.append(final["source_frames"])
    max_frames = max(frames) if frames else None
    wav_t0 = final.get("wav_started_at") or next(
        (p.get("wav_started_at") for p in polls if p.get("wav_started_at")), None)
    server_log = ""
    log_path = artifact_dir / "server_log.txt"
    if log_path.exists():
        server_log = log_path.read_text(encoding="utf-8", errors="replace")
    run_log = ""
    run_log_path = artifact_dir / "run.log"
    if run_log_path.exists():
        run_log = run_log_path.read_text(encoding="utf-8", errors="replace")
    error_lines = [line for line in server_log.splitlines()
                   if " - ERROR - " in line and not _is_injected_test_error(line)]
    events = bench.parse_server_log(server_log) if server_log else []
    error_events = [{"t": e.get("t"), "msg": e.get("msg", "")}
                    for e in events
                    if e.get("level") == "ERROR"
                    and not _is_injected_test_error(e.get("msg", ""))]
    # The renderer emits one ordered hit/miss per eligible utterance and the
    # host logs one say on submission. Neither missing TTS lines nor no logs
    # prove cache hits. Compare against the actual utterances in this capture.
    speaks = [e.get("say_kind") for e in events if e.get("kind") == "say"]
    outcomes = [m.groups() for e in events if
                (m := re.match(r"\[RemoteM150\] cache (hit|miss) kind=(\S+) chars=\d+", e.get("msg", "")))]
    # interrupt/yield 是“停止播报/让出”动作，不是一条 TTS 播报；全缓存证据只比对播报动作。
    actions = [x.get("kind") for x in (final.get("brain") or {}).get("host_log") or []
               if x.get("kind") not in ("interrupt", "yield")]
    verified_all_cache = bool(actions and actions == speaks and
                              outcomes == [("hit", kind) for kind in speaks])
    runner_stops = [float(e["t"]) for e in events if "runner stopped" in e.get("msg", "")]
    feeder_frames = None
    feeder_t = None
    for e in events:
        msg = e.get("msg", "")
        if "WAV feeder completed" not in msg:
            continue
        m = re.search(r"\((\d+) frames\)", msg)
        if m:
            feeder_frames = int(m.group(1))
        feeder_t = float(e["t"]) if e.get("t") is not None else None
    # wav_s is not stored in result.json; load_run_e2e_evidence() fills the
    # early-stop window from the e2e measurement when it is available.
    early_stops = []
    early_stop_count = None
    return {
        "verified_all_cache": verified_all_cache,
        "artifact_dir": str(artifact_dir),
        "max_source_frames": max_frames,
        "feed_status": result.get("feed_status"),
        "wav_start_epoch": wav_t0,
        "wav_completed": final.get("wav_completed"),
        "server_log_lines": len(server_log.splitlines()) if server_log else 0,
        "error_count": len(error_lines) if server_log else None,
        "error_lines": error_lines[:5],
        "error_events": error_events,
        "runner_stops": [round(t, 3) for t in runner_stops],
        "feeder_frames": feeder_frames,
        "feeder_t": round(feeder_t, 3) if feeder_t is not None else None,
        "early_stops": early_stops,
        "early_stop_count": early_stop_count,
        "rejecting_offer_count": (server_log + "\n" + run_log).count("Rejecting offer"),
    }


def load_run_e2e_evidence(meas: dict) -> dict | None:
    artifact = meas.get("artifact_dir") if meas else None
    if not artifact:
        return None
    path = Path(artifact)
    if not path.is_absolute():
        path = ROOT / path
    evidence = _read_e2e_evidence(path)
    if evidence is None:
        return {"error": f"result.json missing in {path}"}
    # wav_s is in the e2e measurement, while result.json does not repeat it.
    if evidence.get("wav_start_epoch") is not None and meas.get("wav_s") is not None:
        wav_end = float(evidence["wav_start_epoch"]) + float(meas["wav_s"])
        intended_frames = int(math.ceil(float(meas["wav_s"]) * 10))
        evidence["expected_frames"] = intended_frames
        feeder_frames = evidence.get("feeder_frames")
        feeder_t = evidence.get("feeder_t")
        evidence["feeder_complete"] = bool(
            feeder_frames is not None and feeder_frames >= intended_frames)
        stops = [t for t in evidence.get("runner_stops") or [] if t < wav_end]
        early = [t for t in stops if t >= float(evidence["wav_start_epoch"])]
        evidence["early_stops"] = [round(t, 3) for t in early]
        evidence["early_stop_count"] = len(early)
        if feeder_t is not None:
            evidence["feeder_before_stop"] = bool(
                not early or float(feeder_t) < min(early))
        else:
            evidence["feeder_before_stop"] = False
        evidence["feeder_after_stop"] = bool(
            feeder_t is not None and early and float(feeder_t) >= min(early))
        # Count only errors inside the run window, so a previous session's log
        # lines in the same slice cannot fail this run.
        start = meas.get("feed_start_epoch") or evidence["wav_start_epoch"]
        errors = [e for e in evidence.get("error_events") or []
                  if e.get("t") is not None and float(start) <= float(e["t"]) <= wav_end]
        evidence["error_count"] = len(errors)
        evidence["error_lines"] = [f"{e['t']}: {e['msg']}" for e in errors[:5]]
    return evidence


# ── unit test step ────────────────────────────────────────────────


REPO_IMPORT_ROOTS = frozenset({
    "host", "server", "tts", "avatars", "utils", "scripts", "tests",
    "event_host", "meeting_host", "streamout", "capture_app",
    "app", "config", "llm", "registry",
})


def _repo_import_failure(output: str) -> bool:
    """True when a failed test-module import names a repository module.

    Only inspect the actual exception message (``No module named ...`` /
    ``cannot import name ... from ...``), not arbitrary traceback import
    lines; a repo test importing an optional third-party package must still
    stay SKIP rather than becoming a false hard failure.
    """
    for m in re.finditer(r"No module named ['\"]?([A-Za-z_][A-Za-z0-9_.]*)",
                         output):
        if m.group(1).split(".", 1)[0] in REPO_IMPORT_ROOTS:
            return True
    for m in re.finditer(
            r"cannot import name ['\"][^'\"]+['\"] from "
            r"(?:partially initialized module )?['\"]?"
            r"([A-Za-z_][A-Za-z0-9_.]*)", output):
        if m.group(1).split(".", 1)[0] in REPO_IMPORT_ROOTS:
            return True
    return False


def _classify_unit_result(rc: int, output: str, ran: int | None) -> tuple[str, str]:
    """Map a unittest process result to (status, reason).

    rc=0 with zero executed tests is NOT a pass: an emptied module would
    otherwise silently satisfy the curated-test step.  A module whose tests
    are all skipped is also rejected so a required module cannot be hidden
    behind ``@unittest.skip`` while another module passes.
    """
    if rc == 0:
        if ran is None:
            return "FAIL", "unittest exited 0 but no 'Ran N test' count was found"
        if ran == 0:
            return "FAIL", "unittest ran 0 tests (no evidence)"
        skipped = re.search(r"OK \(skipped=(\d+)\)", output)
        if skipped and int(skipped.group(1)) >= ran:
            return "FAIL", "all unit tests skipped"
        return "PASS", ""
    if ("unittest.loader._FailedTest" in output
            and re.search(r"ModuleNotFoundError|ImportError", output)):
        # Missing optional third-party dependency/service may be SKIP, but an
        # import error in a repository package is a real regression and must
        # fail the gate instead of letting a broken PR pass.
        if _repo_import_failure(output):
            return "FAIL", "repository import failed"
        return "SKIP", "missing dependency or service"
    return "FAIL", (output.strip().splitlines() or ["unknown failure"])[-1]


def run_unit_tests(modules: list[str], timeout: int = 240,
                   required: set[str] | None = None) -> dict:
    if required is None:
        required = set(CURATED_TESTS) & set(modules)
    rows = []
    for module in modules:
        path = ROOT / (module.replace(".", "/") + ".py")
        if not path.exists():
            # A requested test module that does not exist is a failure, not a
            # skippable gap; otherwise a typo in --unit-tests silently passes.
            rows.append({"module": module, "status": "FAIL",
                         "reason": "module file not found", "duration_s": 0.0})
            continue
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [_python_exe(), "-m", "unittest", module],
                cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
            )
            output = (proc.stdout or "") + "\n" + (proc.stderr or "")
            rc = proc.returncode
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout or ""
            stderr = exc.stderr or ""
            if isinstance(stdout, bytes):
                stdout = stdout.decode("utf-8", "replace")
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", "replace")
            output = stdout + "\n" + stderr
            rc = 124
            output += f"\nTIMEOUT after {timeout}s"
        duration = round(time.perf_counter() - t0, 2)
        ran = re.search(r"Ran (\d+) test", output)
        skipped = re.search(r"OK \(skipped=(\d+)\)", output)
        ran_count = int(ran.group(1)) if ran else None
        status, reason = _classify_unit_result(rc, output, ran_count)
        if status == "SKIP" and module in required:
            status, reason = "FAIL", f"required module: {reason}"
        rows.append({
            "module": module,
            "status": status,
            "rc": rc,
            "ran": ran_count,
            "skipped": int(skipped.group(1)) if skipped else 0,
            "duration_s": duration,
            "reason": reason,
            "output_tail": output[-4000:] if status == "FAIL" else "",
        })
    statuses = [r["status"] for r in rows]
    if not rows:
        status = "SKIP"
    elif any(s == "FAIL" for s in statuses):
        status = "FAIL"
    elif any(s == "PASS" for s in statuses):
        status = "PASS"
    else:
        status = "SKIP"
    return {
        "status": status,
        "command": " ".join([_python_exe(), "-m", "unittest", " ".join(modules)]),
        "timeout_s": timeout,
        "tests": rows,
    }


# ── dry run ───────────────────────────────────────────────────────


def _threshold_lines(baseline: dict, components, targets, thresholds=None) -> list[str]:
    qthr = thresholds or {}
    lines = []
    if "asr" in components:
        b = _dig(baseline, "asr", "batch") or {}
        base = _dig(b, "latency_s", "p50")
        limit = targets.get("asr_latency")
        limit = limit if limit is not None else (base * 1.15 if base is not None else None)
        if targets.get("asr_latency") is not None:
            lines.append(f"ASR latency p50 <= {_fmt(limit)}s "
                         f"(target override; baseline {_fmt(base)}s)")
        else:
            lines.append(f"ASR latency p50 <= {_fmt(limit)}s (baseline {_fmt(base)}s * 1.15)")
        base = _dig(b, "cer")
        lines.append(f"ASR CER strict <= {_fmt(base + 0.01 if base is not None else None)} "
                     f"(baseline {_fmt(base)} + 0.01); segments "
                     f"{_dig(b, 'segments')}/{_dig(b, 'segments')}")
        qasr = qthr.get("asr", {})
        sem = _limit_number(qasr.get("baseline_cer_semantic", 0.0), 0.0)
        allow = parse_percent_fraction(qasr.get("cer_max_pp_over_baseline", 1.0))
        limit = sem + allow if sem is not None and allow is not None else None
        lines.append(f"ASR semantic CER <= {_fmt(limit)}; per-segment <= "
                     f"{_fmt(_limit_number(qasr.get('per_segment_cer_max', 0.05)))} "
                     "(thresholds.json, PROPOSED; invalid threshold fails closed)")
    if "tts" in components:
        b = _dig(baseline, "tts", "aggregate") or {}
        base = _dig(b, "first_audio_s", "p50")
        t = targets.get("tts_first_audio")
        limit = t if t is not None else (base * 1.10 if base is not None else None)
        lines.append(f"TTS first_audio p50 <= {_fmt(limit)}s (baseline {_fmt(base)}s)")
        base = _dig(b, "prebuffer_ready_s", "p50")
        t = targets.get("tts_prebuffer")
        limit = t if t is not None else (base * 1.10 if base is not None else None)
        lines.append(f"TTS prebuffer_ready p50 <= {_fmt(limit)}s (baseline {_fmt(base)}s)")
        base = _dig(b, "supply_ratio", "p50")
        lines.append(f"TTS supply_ratio p50 >= {_fmt(min(0.80, base * 0.95) if base is not None else 0.80)} "
                     f"(baseline {_fmt(base)})")
        base = _dig(b, "max_chunk_gap_s", "p90")
        lines.append(f"TTS max_chunk_gap p90 <= {_fmt(base * 1.20 if base is not None else None)}s "
                     f"(baseline {_fmt(base)}s * 1.20)")
        base = _dig(baseline, "tts", "roundtrip_asr", "cer")
        fb = base if base is not None else _dig(baseline, "asr", "batch", "cer")
        qtts = qthr.get("tts", {})
        dur_frac = parse_fraction_limit(qtts.get("duration_delta_pct_max", 0.15))
        dur_text = f"{dur_frac * 100:.1f}" if dur_frac is not None else "invalid"
        lines.append(f"TTS round-trip semantic ASR CER <= {_fmt(fb + 0.01 if fb is not None else None)} "
                     f"(baseline {_fmt(fb)} + 0.01; duration ±{dur_text}%/label, soft WARN)")
    if "llm" in components:
        b = _dig(baseline, "llm", "aggregate") or {}
        lines.append(f"LLM TTFT p50 <= {_fmt(_dig(b, 'ttft_s', 'p50') * 1.15)}s; "
                     f"total p50 <= {_fmt(_dig(b, 'total_s', 'p50') * 1.15)}s")
        mb = baseline.get("llm", {}).get("minutes_json_baseline") or {}
        lines.append(f"LLM minutes JSON/schema/keyword/owner/due >= "
                     f"{_fmt(mb.get('schema_valid_rate', 1.0))} "
                     f"({mb.get('n', '?')} production samples); no finish_reason=length")
    if "render" in components:
        base = _dig(baseline, "render", "aggregate", "latency_s", "p50")
        t = targets.get("render_latency")
        limit = t if t is not None else (base * 1.10 if base is not None else None)
        qv = qthr.get("video", {})
        lines.append(f"Render latency p50 <= {_fmt(limit)}s (baseline {_fmt(base)}s); "
                     f"fps >= 24 and ±{qv.get('fps_tolerance', 0.01)}; "
                     f"frame count exact; video duration ±{qv.get('duration_tolerance_s', 0.1)}s")
        lines.append(f"Render quality evidence: paired full PSNR >= {qv.get('psnr_full_db_min', 28.0)}dB, "
                     f"SSIM >= {qv.get('ssim_full_min', 0.95)}; face PSNR >= "
                     f"{qv.get('psnr_face_db_min', 25.0)}dB/SSIM >= {qv.get('ssim_face_min', 0.92)}; "
                     f"mouth SSIM >= {qv.get('ssim_mouth_min', 0.85)} (PROPOSED)")
    if "e2e" in components:
        b = baseline.get("e2e") or {}
        t = targets.get("final_audio")
        base = _dig(b, "host_speech", "final_to_audio_s", "p50")
        limit = t if t is not None else (base * 1.10 if base is not None else None)
        frames = b.get("source_frames") or (int(math.ceil(float(b["wav_s"]) * 10)) if b.get("wav_s") else 1665)
        lines.append(f"E2E frames {frames} (WAV feeder completed >= {frames}); transcript >= 13; "
                     f"actions opening/answer/advance/closing; "
                     f"ASR CER <= {_fmt(_dig(b, 'asr', 'cer') + 0.01)}")
        lines.append(f"E2E final_to_audio p50 <= {_fmt(limit)}s "
                     f"({'target override' if t is not None else 'baseline * 1.10'}); "
                     "no ERROR / runner stop before WAV completion (Rejecting offer = warning)")
    return lines


def dry_run(args, components: list[str], targets: dict) -> int:
    errors: list[str] = []
    warnings: list[str] = []
    print("Optimization gate plan (DRY RUN — no benchmarks, no service traffic)")
    print(f"  root:      {ROOT}")
    print(f"  baseline:  {args.baseline}")
    print(f"  interpreter: {sys.executable} (unit tests use {_python_exe()})")
    if BENCH_IMPORT_ERROR is not None:
        print(f"FATAL: cannot import scripts.bench_baseline: {BENCH_IMPORT_ERROR}")
        return 2

    baseline, env = load_baseline(Path(args.baseline))
    version = baseline_version(env)
    thresholds = load_quality_thresholds()
    external = augment_baseline(baseline, components, thresholds)
    warnings.extend(external.get("warnings") or [])
    print(f"  baseline version: {version}")
    if external.get("sources"):
        print("  external evidence:")
        for key, source in external["sources"].items():
            print(f"    - {key}: {source}")
    threshold_status = _dig(thresholds, "status")
    if threshold_status:
        print(f"  quality thresholds status: {threshold_status}")
    errors.extend(validate_baseline(baseline, components))
    errors.extend(validate_config())
    errors.extend(validate_runtime_imports(components))

    if "asr" in components or "e2e" in components or ("render" in components and "tts" not in components):
        for path in (bench.BASELINE_WAV, bench.BASELINE_SPEC):
            if not Path(path).exists():
                errors.append(f"missing fixture {path}")
    if "e2e" in components:
        tool = ROOT / "tests/tools/run_host_scenario.py"
        if not tool.exists():
            errors.append(f"missing E2E runner {tool}")
        if not str(getattr(bench, "API", "")).startswith("http"):
            errors.append(f"E2E API target looks invalid: {getattr(bench, 'API', '')!r}")
    for target, _ in targets.items():
        if TARGET_COMPONENT.get(target) not in components:
            warnings.append(f"target {target} is set but its component is not selected")

    profile = getattr(args, "tts_profile", None) or BASELINE_TTS_PROFILE
    print(f"  tts profile: {profile}"
          + (" (voice-change A/B mode)" if profile != BASELINE_TTS_PROFILE else ""))
    if profile != BASELINE_TTS_PROFILE:
        limits, limit_errors = _voice_change_limits(thresholds)
        print(f"  voice-change signoff: {VOICE_AB_SIGNOFF_FILE} (required)")
        print("  voice-change hard checks: "
              f"semantic CER <= {limits['semantic_cer_max']:g}; "
              f"duration <= {limits['duration_delta_pct_max'] * 100:.1f}%; "
              f"supply >= {limits['supply_ratio_min']:g}; "
              f"TTFB <= {limits['ttfb_s_max']:g}s; "
              f"max gap <= baseline p90 x {limits['max_chunk_gap_p90_factor_max']:g}; "
              f"clipping <= {limits['clipping_ratio_max']:g}; "
              f"speaker consistency >= {limits['speaker_consistency_min']:g} "
              "(if embeddings available)")
        print("  old-voice similarity: WAIVED only for matcha_zh_baker and only with a "
              "valid signoff; this is a product decision")
        if limit_errors:
            errors.extend(f"voice-change threshold weakened: {e}" for e in limit_errors)

    comp_line = ", ".join(f"{c}(reps={DEFAULT_REPS[c]})" for c in components) or "none"
    print(f"  components: {comp_line}")
    print("  reps: " + (", ".join(f"{c}={DEFAULT_REPS[c]}" for c in components) or "none"))
    print("  endpoints: " + ", ".join([
        f"ASR {bench.ASR_URL}", f"TTS {bench.TTS_URL}", f"LLM {bench.LLM_URL}",
        f"Render {bench.RENDER_URL}", f"App {bench.API}"]))
    print("  thresholds:")
    for line in _threshold_lines(baseline, components, targets, thresholds):
        print(f"    - {line}")
    print(f"  targets: {targets or 'none'}")
    print(f"  media dir: {ROOT / 'meeting_host/gates' / '<timestamp>'}")
    print(f"  output:    {Path(args.output_dir) / '<timestamp>.json'} + GATE.md")

    unit_modules = parse_unit_modules(args)
    if args.skip_unit and not args.unit_only:
        print("  unit tests: skipped by --skip-unit")
    else:
        missing_tests = [m for m in unit_modules if not (ROOT / (m.replace(".", "/") + ".py")).exists()]
        if missing_tests:
            errors.append(f"missing curated test module(s): {missing_tests}")
        print(f"  unit tests: {len(unit_modules)} module(s) (+{len(KNOWN_TEST_GAPS)} known gaps)")
        for module in unit_modules:
            print(f"    - {module}")
        print("  known test gaps (not in curated set):")
        for row in KNOWN_TEST_GAPS:
            print(f"    - {row['module']}: {row['reason']}")

    print("  self-check (baseline evaluated against itself; no measurements):")
    checks = []
    # Self-check the threshold engine against the baseline itself. Target
    # overrides are intentionally ignored here: the baseline is not expected to
    # satisfy a future optimization target, only to be measurable by the gate.
    if "asr" in components:
        checks += evaluate_asr(baseline.get("asr"), baseline, {}, thresholds=thresholds)
    if "tts" in components:
        rt = _baseline_roundtrip(baseline)
        tts_voice = tts_voice_status(baseline.get("tts"), baseline,
                                     baseline_dir=Path(args.baseline))
        print(f"  tts voice: current_voice={tts_voice['current_voice']} "
              f"baseline_voice={tts_voice['baseline_voice']} "
              f"voice_match={tts_voice['voice_match']}")
        checks += evaluate_tts(baseline.get("tts"), baseline, {},
                               roundtrip=rt, allow_missing_roundtrip=rt is None,
                               thresholds=thresholds, voice=tts_voice)
        if profile != BASELINE_TTS_PROFILE:
            # Dry-run self-check validates signoff + threshold integrity only.
            # The committed baseline is prod_qwen, so matcha performance limits
            # are not meaningful against it; the real run measures the candidate.
            checks += evaluate_voice_change(
                baseline.get("tts"), baseline, rt, thresholds,
                profile=profile, check_performance=False)
    if "llm" in components:
        probe = _baseline_minutes_probe(baseline)
        checks += evaluate_llm(baseline.get("llm"), baseline, probe, {},
                               allow_missing_probe=probe is None)
    if "render" in components:
        checks += evaluate_render(baseline.get("render"), baseline, {}, thresholds=thresholds)
        checks += evaluate_video_quality_evidence(thresholds)
    if "e2e" in components:
        be = baseline.get("e2e") or {}
        evidence = load_run_e2e_evidence(be)
        checks += evaluate_e2e(be, baseline, evidence, {}, allow_missing_evidence=True)
    if profile != BASELINE_TTS_PROFILE and "tts" not in components:
        # Unit-only / no-TTS runs still cannot bypass the signoff and threshold
        # integrity checks.
        checks += evaluate_voice_change(
            None, baseline, None, thresholds, profile=profile,
            check_performance=False)

    counts = {s: sum(1 for c in checks if c["status"] == s)
              for s in ("PASS", "WARN", "FAIL", "SKIP")}
    print(f"    result: {counts['PASS']} PASS, {counts['WARN']} WARN, "
          f"{counts['SKIP']} SKIP, {counts['FAIL']} FAIL")
    for check in checks:
        if check["status"] == "FAIL":
            print(f"    FAIL {check['id']}: measured={check['measured']} "
                  f"threshold={check['threshold']} ({check['detail']})")
            errors.append(f"self-check FAIL {check['id']}")
    self_check_ok = counts["FAIL"] == 0

    if errors:
        print("DRY RUN: FAILED")
        for err in errors:
            print(f"  ERROR: {err}")
        for warning in warnings:
            print(f"  WARNING: {warning}")
        return 2
    for warning in warnings:
        print(f"  WARNING: {warning}")
    print(f"DRY RUN: OK (imports/config/baseline valid, self-check {'PASS' if self_check_ok else 'FAIL'})")
    print("Run the real gate only when the stack is idle; E2E is exclusive.")
    return 0


# ── report rendering ─────────────────────────────────────────────


def render_gate_md(gate: dict) -> str:
    lines = [f"# Optimization Gate — {gate['run']}", "",
             f"- Status: **{gate['status']}**",
             f"- Generated: {gate['generated_at']}",
             f"- Baseline: `{gate['baseline']['path']}` (version `{gate['baseline']['version']}`)",
             f"- Components: {', '.join(gate['components']) or 'none'}",
             f"- Reps: {gate['reps']}",
             f"- Targets: {gate['targets'] or 'none'}",
             f"- TTS profile: `{gate.get('tts_profile', BASELINE_TTS_PROFILE)}`",
             f"- Media: `{gate['evidence']['media_dir']}`"]
    vc = gate.get("voice_change") or {}
    if vc.get("enabled"):
        lines.append(
            f"- Voice change: **{vc.get('profile')}** vs `{vc.get('baseline_profile')}`; "
            f"signoff `{vc.get('signoff_path')}` = **{vc.get('signoff_status') or 'not checked'}**; "
            "old-voice similarity is waived only by that signed product decision")
    qt = gate.get("quality_thresholds") or {}
    if qt.get("path"):
        lines.append(f"- Quality thresholds: `{qt['path']}` — {qt.get('status') or 'unknown'}")
    lines.append("")
    ext = gate.get("external_evidence") or {}
    if ext.get("sources"):
        lines += ["## External evidence", ""]
        for key, source in ext["sources"].items():
            lines.append(f"- {key}: `{source}`")
        lines.append("")
    if gate.get("warnings"):
        lines += ["## Warnings", ""]
        lines += [f"- {w}" for w in gate["warnings"]]
        lines.append("")
    lines += ["## Summary", "", "| Component | Status | Checks |", "|---|---|---|"]
    for comp in gate["components"]:
        subset = [c for c in gate["checks"] if c["component"] == comp]
        npass = sum(1 for c in subset if c["status"] == "PASS")
        nfail = sum(1 for c in subset if c["status"] == "FAIL")
        nskip = sum(1 for c in subset if c["status"] == "SKIP")
        nwarn = sum(1 for c in subset if c["status"] == "WARN")
        lines.append(f"| {comp} | {gate['component_status'].get(comp, '-')} | "
                     f"{npass} PASS / {nwarn} WARN / {nfail} FAIL / {nskip} SKIP |")
    if gate.get("unit_tests"):
        lines.append(f"| unit tests | {gate['unit_tests']['status']} | "
                     f"{len(gate['unit_tests']['tests'])} modules |")
    lines += ["", "## Checks", ""]
    for comp in gate["components"]:
        subset = [c for c in gate["checks"] if c["component"] == comp]
        if not subset:
            continue
        lines += [f"### {comp.upper()}", ""]
        if comp == "tts":
            voice = gate.get("tts_voice") or {}
            if voice:
                lines.append(f"- current_voice: `{voice.get('current_voice')}` "
                             f"(source: {voice.get('current_voice_source')})")
                lines.append(f"- baseline_voice: `{voice.get('baseline_voice')}` "
                             f"(source: {voice.get('baseline_voice_source')})")
                lines.append(f"- voice_match: **{voice.get('voice_match')}**")
                if voice.get("programme_voice"):
                    lines.append(f"- programme_voice (informational): "
                                 f"`{voice['programme_voice']}`")
                if voice.get("voice_match") != "match":
                    lines.append(f"- 重建命令: `{voice.get('rebuild_command')}`")
                lines.append("")
        lines += ["| Check | Measured | Threshold | Status | Notes |", "|---|---|---|---|---|"]
        for c in subset:
            lines.append(f"| {c['metric']} (`{c['id']}`) | {_md(c['measured'])} | "
                         f"{_md(c['threshold'])} | {c['status']} | {_md(c['detail'])} |")
        lines.append("")
    if gate.get("unit_tests"):
        lines += ["## Unit tests", "",
                  f"Command: `{gate['unit_tests']['command']}`", "",
                  "| Module | Status | Ran | Skipped | Time (s) | Note |", "|---|---|---|---|---|---|"]
        for row in gate["unit_tests"]["tests"]:
            lines.append(f"| {row['module']} | {row['status']} | {_fmt(row.get('ran'))} | "
                         f"{_fmt(row.get('skipped'))} | {_fmt(row.get('duration_s'), 2)} | "
                         f"{_md(row.get('reason', ''))} |")
        lines.append("")
    if gate.get("known_test_gaps"):
        lines += ["## Known test gaps", ""]
        for row in gate["known_test_gaps"]:
            lines.append(f"- `{row['module']}`: {row['reason']}")
        lines.append("")
    failures = [c for c in gate["checks"] if c["status"] == "FAIL"]
    if failures or (gate.get("unit_tests") or {}).get("status") == "FAIL":
        lines += ["## Failures", ""]
        for c in failures:
            lines.append(f"- `{c['id']}`: measured {c['measured']} vs {c['op']} {c['threshold']} "
                         f"({c['detail']})")
        for row in (gate.get("unit_tests") or {}).get("tests", []):
            if row["status"] == "FAIL":
                lines.append(f"- unit `{row['module']}`: {row.get('reason')}")
        lines.append("")
    lines += ["## Evidence", "",
              f"- Gate JSON: `{gate['outputs']['json']}`",
              f"- Human report: `{gate['outputs']['md']}`",
              f"- Media artifacts: `{gate['evidence']['media_dir']}`",
              f"- Baseline E2E artifact: `{gate['evidence'].get('baseline_e2e_artifact') or '-'}`",
              ""]
    return "\n".join(lines)


def write_gate(gate: dict, output_dir: Path, ts: str, *, update_latest: bool = True) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"{ts}.json"
    md_path = output_dir / f"{ts}.GATE.md"
    gate["outputs"] = {"json": str(json_path), "md": str(md_path)}
    json_path.write_text(json.dumps(gate, ensure_ascii=False, indent=2, default=str),
                         encoding="utf-8")
    md = render_gate_md(gate)
    md_path.write_text(md, encoding="utf-8")
    if update_latest:
        (output_dir / "GATE.md").write_text(md, encoding="utf-8")


# ── live gate execution ──────────────────────────────────────────


def execute(args, components: list[str], targets: dict) -> int:
    ts = args.timestamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = Path(args.output_dir)
    media_dir = ROOT / "meeting_host/gates" / ts
    if components:
        media_dir.mkdir(parents=True, exist_ok=True)
    baseline, env = load_baseline(Path(args.baseline))
    version = baseline_version(env)
    thresholds = load_quality_thresholds()
    external = augment_baseline(baseline, components, thresholds)
    warnings: list[str] = list(external.get("warnings") or [])
    if BENCH_IMPORT_ERROR is not None:
        print(f"FATAL: cannot import scripts.bench_baseline: {BENCH_IMPORT_ERROR}")
        return 2
    validation_errors = (validate_baseline(baseline, components)
                         + validate_config()
                         + validate_runtime_imports(components))
    if validation_errors:
        print("FATAL: gate preflight failed:")
        for err in validation_errors:
            print(f"  ERROR: {err}")
        return 2

    # Bench helpers use module-level MEDIA/REPORT globals; point them at this run.
    bench.MEDIA = media_dir
    bench.REPORT = output_dir  # type: ignore[attr-defined]

    checks: list[dict] = []
    measurements: dict = {}
    voice_info = None
    unit_tests = None
    profile = getattr(args, "tts_profile", None) or BASELINE_TTS_PROFILE
    voice_change = profile != BASELINE_TTS_PROFILE
    if voice_change:
        warnings.append(
            f"voice-change A/B mode: profile={profile}; old-voice speaker "
            "similarity is waived ONLY by a valid "
            f"{VOICE_AB_SIGNOFF_FILE.relative_to(ROOT)} (PROPOSED product decision)")
        if components and "tts" not in components:
            warnings.append("voice-change mode selected but TTS component is not selected")

    print(f"[gate] run={ts} components={components or 'none'} targets={targets} "
          f"tts_profile={profile}")

    if not args.skip_unit:
        modules = parse_unit_modules(args)
        print(f"[gate] unit tests: {len(modules)} module(s)")
        unit_tests = run_unit_tests(modules, timeout=args.test_timeout)
        print(f"[gate] unit tests: {unit_tests['status']}")
        for row in unit_tests["tests"]:
            if row["status"] != "PASS":
                print(f"[gate] unit {row['status']}: {row['module']} ({row.get('reason', '')})")

    if components:
        cfg = bench.read_config()

        def run_component(name: str):
            nonlocal measurements, voice_info
            t0 = time.perf_counter()
            try:
                if name == "asr":
                    meas = bench.run_asr(reps=DEFAULT_REPS["asr"])
                    measurements[name] = meas
                    checks.extend(evaluate_asr(meas, baseline, targets, thresholds=thresholds))
                elif name == "tts":
                    meas = bench.run_tts(reps=DEFAULT_REPS["tts"])
                    measurements[name] = meas
                    rt = run_tts_roundtrip(media_dir)
                    measurements["tts_roundtrip"] = rt
                    if rt.get("error"):
                        warnings.append(f"TTS round-trip probe error: {rt['error']}")
                    voice_info = tts_voice_status(
                        meas, baseline, baseline_dir=Path(args.baseline), cfg=cfg)
                    checks.extend(evaluate_tts(meas, baseline, targets, roundtrip=rt,
                                               thresholds=thresholds, voice=voice_info))
                    programme = (voice_info.get("programme_voice") or "").strip()
                    measured = voice_info.get("current_voice")
                    if (programme and measured not in (None, BASELINE_VOICE_UNKNOWN)
                            and programme.casefold() != measured.casefold()):
                        warnings.append(
                            f"节目音色 {programme} 与本次 TTS 测量音色 {measured} 不同；"
                            "tts.duration 比较的是测量音色（config.yaml REF_FILE），"
                            "不是节目音色")
                    if voice_change:
                        checks.extend(evaluate_voice_change(
                            meas, baseline, rt, thresholds, profile=profile,
                            media_dir=media_dir))
                elif name == "llm":
                    meas = bench.run_llm(reps=DEFAULT_REPS["llm"])
                    measurements[name] = meas
                    probe = run_minutes_probe(cfg, reps=DEFAULT_REPS["llm"])
                    measurements["llm_minutes_probe"] = probe
                    if probe.get("length_count"):
                        warnings.append(f"LLM minutes probe hit length on "
                                        f"{probe['length_count']} rep(s)")
                    checks.extend(evaluate_llm(meas, baseline, probe, targets))
                elif name == "render":
                    bench.ensure_idle()
                    meas = bench.run_render(reps=DEFAULT_REPS["render"])
                    measurements[name] = meas
                    checks.extend(evaluate_render(meas, baseline, targets, thresholds=thresholds))
                    checks.extend(evaluate_video_quality_evidence(thresholds))
                elif name == "e2e":
                    meas = bench.run_e2e(reps=DEFAULT_REPS["e2e"])
                    measurements[name] = meas
                    evidence = load_run_e2e_evidence(meas)
                    if evidence is None:
                        warnings.append("E2E result.json evidence missing")
                    else:
                        if evidence.get("rejecting_offer_count"):
                            warnings.append(f"Rejecting offer x{evidence['rejecting_offer_count']} "
                                            "(single-session gate; warning, not failure)")
                        if evidence.get("error_count") is None:
                            warnings.append("E2E server log unavailable/empty; ERROR check skipped")
                        if evidence.get("early_stop_count") is None:
                            warnings.append("E2E server log unavailable/empty; early runner-stop check skipped")
                        if evidence.get("error_count"):
                            warnings.append(f"server log ERROR lines: {evidence['error_count']}")
                    checks.extend(evaluate_e2e(meas, baseline, evidence, targets))
            except Exception as exc:
                measurements[name] = {"error": str(exc), "traceback": traceback.format_exc()}
                checks.append({
                    "id": f"{name}.run", "component": name, "metric": "benchmark completed",
                    "measured": None, "threshold": None, "op": "==", "baseline": None,
                    "detail": str(exc), "status": "FAIL",
                })
                print(f"[gate] {name}: FAILED: {exc}")
            else:
                print(f"[gate] {name}: {_component_status(checks, name)} "
                      f"({time.perf_counter() - t0:.1f}s)")

        for name in components:
            print(f"[gate] {name}: start")
            run_component(name)

    if voice_change and "tts" not in components:
        # Unit-only runs still verify signoff and threshold integrity, so
        # --unit-only cannot be used as a silent voice-change bypass.
        checks.extend(evaluate_voice_change(
            None, baseline, None, thresholds, profile=profile,
            check_performance=False))

    if targets.get("final_audio") is not None and "e2e" not in components:
        warnings.append("--target-final-audio was set but E2E was not selected")
    if targets.get("opening_audio") is not None and "e2e" not in components:
        warnings.append("opening target was set but E2E was not selected")

    base_cfg = _dig(baseline, "tts", "request") or {}
    cur_prebuffer = cfg.get("omni_tts_prebuffer_sec") if components else None
    if cur_prebuffer is not None and base_cfg.get("prebuffer_sec") is not None:
        if abs(float(cur_prebuffer) - float(base_cfg["prebuffer_sec"])) > 1e-9:
            warnings.append(f"config prebuffer_sec={cur_prebuffer} differs from baseline "
                            f"{base_cfg['prebuffer_sec']}; threshold still uses baseline p50")

    component_status = {name: _component_status(checks, name) for name in components}
    check_failures = [c["id"] for c in checks if c["status"] == "FAIL"]
    unit_failed = bool(unit_tests and unit_tests["status"] == "FAIL")
    if check_failures or unit_failed:
        overall = "FAIL"
    elif (any(c["status"] == "PASS" for c in checks)
          or (unit_tests and unit_tests["status"] == "PASS")):
        overall = "PASS"
    elif any(c["status"] == "WARN" for c in checks):
        overall = "WARN"
    else:
        overall = "SKIP"

    gate = {
        "schema": "kunyu.optimization_gate.v1",
        "run": ts,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": overall,
        "baseline": {"path": str(Path(args.baseline)), "version": version},
        "components": components,
        "reps": {name: DEFAULT_REPS[name] for name in components},
        "targets": targets,
        "tts_profile": profile,
        "tts_voice": voice_info,
        "voice_change": {
            "enabled": voice_change,
            "profile": profile,
            "baseline_profile": BASELINE_TTS_PROFILE,
            "signoff_path": str(VOICE_AB_SIGNOFF_FILE.relative_to(ROOT)),
            "signoff_status": next(
                (c["status"] for c in checks if c["id"] == "tts.voice_ab_signoff"),
                None),
            "limits": _voice_change_limits(thresholds)[0] if voice_change else None,
        },
        "checks": checks,
        "component_status": component_status,
        "unit_tests": unit_tests,
        "known_test_gaps": KNOWN_TEST_GAPS,
        "warnings": warnings,
        "measurements": measurements,
        "external_evidence": external,
        "quality_thresholds": {
            "path": str(QUALITY_THRESHOLDS_FILE.relative_to(ROOT)),
            "status": _dig(thresholds, "status"),
            "values": thresholds,
        },
        "evidence": {
            "media_dir": str(media_dir),
            "baseline_e2e_artifact": _dig(baseline, "e2e", "artifact_dir"),
        },
        "failures": check_failures,
        "unit_failures": ([r["module"] for r in unit_tests["tests"]
                           if r["status"] == "FAIL"] if unit_tests else []),
    }
    write_gate(gate, output_dir, ts, update_latest=not args.unit_only)

    print("")
    print(f"[gate] status: {overall}")
    for comp in components:
        print(f"  {comp}: {component_status[comp]}")
    if unit_tests:
        print(f"  unit tests: {unit_tests['status']}")
    if check_failures:
        print("  failed checks: " + ", ".join(check_failures))
    if unit_failed:
        failed_modules = [r["module"] for r in unit_tests["tests"] if r["status"] == "FAIL"]
        print("  failed unit modules: " + ", ".join(failed_modules))
    for warning in warnings:
        print(f"  warning: {warning}")
    print(f"[gate] json: {gate['outputs']['json']}")
    print(f"[gate] report: {gate['outputs']['md']}")
    return 0 if overall in ("PASS", "SKIP", "WARN") else 1


# ── CLI ──────────────────────────────────────────────────────────


def parse_components(raw: str, e2e_flag: bool) -> list[str]:
    names = [x.strip() for x in (raw or "").split(",") if x.strip()]
    if "all" in names:
        names = list(COMPONENT_ORDER)
    if e2e_flag and "e2e" not in names:
        names.append("e2e")
    unknown = [x for x in names if x not in COMPONENT_ORDER]
    if unknown:
        raise ValueError(f"unknown component(s): {unknown}; expected {list(COMPONENT_ORDER)}")
    return [x for x in COMPONENT_ORDER if x in names]


def parse_targets(args) -> dict:
    targets = {}
    for item in args.target or []:
        if "=" not in item:
            raise ValueError(f"--target must be KEY=VALUE, got {item!r}")
        key, raw = item.split("=", 1)
        key = key.strip()
        if key not in TARGET_ALIASES:
            raise ValueError(f"unknown target {key!r}; known: {sorted(TARGET_ALIASES)}")
        canon = TARGET_ALIASES[key]
        try:
            value = float(raw)
        except ValueError:
            raise ValueError(f"target {key} must be numeric seconds, got {raw!r}")
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"target {key} must be a finite number > 0, got {raw!r}")
        targets[canon] = value
    for flag, canon in (("target_final_audio", "final_audio"),
                        ("target_opening_audio", "opening_audio"),
                        ("target_tts_first_audio", "tts_first_audio"),
                        ("target_tts_prebuffer", "tts_prebuffer"),
                        ("target_render_latency", "render_latency"),
                        ("target_asr_latency", "asr_latency")):
        value = getattr(args, flag, None)
        if value is not None:
            if not math.isfinite(float(value)) or value <= 0:
                raise ValueError(f"--{flag.replace('_', '-')} must be a finite number > 0")
            targets[canon] = float(value)
    return targets


def parse_unit_modules(args) -> list[str]:
    if args.unit_tests:
        return [x.strip() for x in args.unit_tests.split(",") if x.strip()]
    return list(CURATED_TESTS)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Kunyu optimization regression gate")
    p.add_argument("--components", default=",".join(DEFAULT_COMPONENTS),
                   help="comma list: asr,tts,llm,render,e2e (default: asr,tts,llm,render)")
    p.add_argument("--e2e", action="store_true", help="include the exclusive E2E run")
    p.add_argument("--tts-profile", choices=TTS_PROFILES, default=None,
                   help="TTS voice profile under test (default: prod_qwen baseline); "
                        "matcha_zh_baker enables the strict voice-change A/B checks")
    p.add_argument("--voice-change", action="store_true",
                   help="voice-change A/B mode; shorthand for "
                        "--tts-profile matcha_zh_baker (requires a signed A/B approval)")
    p.add_argument("--baseline", default=str(DEFAULT_BASELINE),
                   help="baseline directory (default: tests/baseline/20261208_t16_30fps)")
    p.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR),
                   help="gate JSON/GATE.md output directory")
    p.add_argument("--timestamp", default="", help="override the output timestamp")
    p.add_argument("--dry-run", action="store_true",
                   help="validate imports/config/baseline and print the plan; run nothing")
    p.add_argument("--unit-only", action="store_true", help="run only curated unit tests")
    p.add_argument("--skip-unit", action="store_true", help="skip the curated unit-test step")
    p.add_argument("--unit-tests", default="",
                   help="comma-separated module override, e.g. tests.test_brain_rules")
    p.add_argument("--test-timeout", type=int, default=240,
                   help="per unit-test module timeout seconds (default 240)")
    p.add_argument("--target-final-audio", type=float,
                   help="absolute E2E final_to_audio p50 target (s), e.g. 3.0")
    p.add_argument("--target-opening-audio", type=float,
                   help="absolute E2E opening feed->first-audio target (s)")
    p.add_argument("--target-tts-first-audio", type=float,
                   help="absolute TTS first_audio p50 target (s)")
    p.add_argument("--target-tts-prebuffer", type=float,
                   help="absolute TTS prebuffer_ready p50 target (s)")
    p.add_argument("--target-render-latency", type=float,
                   help="absolute render latency p50 target (s)")
    p.add_argument("--target-asr-latency", type=float,
                   help="absolute ASR latency p50 target (s)")
    p.add_argument("--target", action="append", default=[],
                   help="generic KEY=VALUE target; keys: final_audio, opening_audio, "
                        "tts_first_audio, tts_prebuffer, render_latency, asr_latency")
    return p


def main() -> int:
    args = build_parser().parse_args()
    try:
        components = parse_components(args.components, args.e2e)
        targets = parse_targets(args)
        args.tts_profile = resolve_tts_profile(args.tts_profile, args.voice_change)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 2
    if args.unit_only:
        components = []
    if (args.tts_profile != BASELINE_TTS_PROFILE and not args.unit_only
            and "tts" not in components):
        print("ERROR: voice-change mode requires the tts component")
        return 2
    if args.baseline:
        args.baseline = str(Path(args.baseline).resolve())
    if args.output_dir:
        args.output_dir = str(Path(args.output_dir).resolve())

    if args.dry_run:
        return dry_run(args, components, targets)
    if BENCH_IMPORT_ERROR is not None:
        print(f"FATAL: cannot import scripts.bench_baseline: {BENCH_IMPORT_ERROR}")
        return 2
    if not components and args.skip_unit:
        print("ERROR: nothing to do (no components and --skip-unit)")
        return 2
    return execute(args, components, targets)


if __name__ == "__main__":
    raise SystemExit(main())
