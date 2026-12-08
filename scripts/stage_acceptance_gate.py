#!/usr/bin/env python3
"""Offline stage-release verdict. Never starts a meeting or contacts a service."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
import re
from pathlib import Path

SCHEMA = "kunyu-stage-v2"
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
MIN_P99 = 100
# Pinned from optimization_gate.CURATED_TESTS at 82d5a94, plus stage-release regressions.
# This plan is version-controlled; a report cannot remove tests from its own required set.
REQUIRED_MODULES = (
    "tests.test_brain_rules",
    "tests.test_tts_markdown_clean",
    "tests.test_tts_first_piece",
    "tests.test_tts_gap",
    "tests.test_omnitts_buffer",
    "tests.test_close_meeting_order",
    "tests.test_turn_detector",
    "tests.test_minutes_engine",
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
    "tests.test_host_rebind_recovery",
    "tests.test_stage_modal_keyboard",
    "tests.test_stage_panic_audio_order",
    "tests.test_stage_evidence_boundaries",
    "tests.test_av_sync_evidence",
    "tests.test_trace_metrics",
    "tests.test_show_state",
    "tests.test_stage_acceptance_gate",
    "tests.test_stage_gate_artifact_contracts",
    "tests.test_speech_gate_completeness",
)
STAGES = {
    "units": {},
    "av": dict.fromkeys(
        ("media.connected", "say_text.accepted", "say_text.content_accepted",
         "av.element_offset_p50", "av.element_offset_drift", "av.element_offset_slope",
         "av.speech_captured", "av.video_motion_active", "av.frame_media_offset",
         "av.mouth_envelope", "av.prose_mouth_activity", "av.video_fps",
         "av.packet_loss", "render.no_frame_drops", "render.no_error"), "PASS"),
    "components": dict.fromkeys("""
        asr.latency_p50 asr.cer asr.segments asr.cer_semantic asr.per_segment_cer_semantic
        tts.first_audio_p50 tts.prebuffer_p50 tts.supply_ratio_p50 tts.max_chunk_gap_p90
        tts.roundtrip_cer tts.duration llm.ttft_p50 llm.total_p50 llm.keywords.agenda
        llm.keywords.citation llm.keywords.risk llm.json_validity llm.minutes_schema_validity
        llm.minutes_keywords llm.minutes_owner llm.minutes_due llm.finish_reason
        render.latency_p50 render.fps render.fps_tolerance render.duration render.frame_count
        quality.video_pairs quality.video_psnr_full quality.video_ssim_full quality.video_psnr_face
        quality.video_ssim_face quality.video_ssim_mouth quality.video_frame_count
    """.split(), "PASS"),
}
E2E = dict.fromkeys("""
e2e.frames e2e.feed e2e.feeder_complete e2e.errors e2e.runner_stop e2e.transcript
e2e.actions e2e.asr_cer e2e.final_to_audio_p50 e2e.opening_audio
""".split(), "PASS")
STAGES["cache-hit"] = {**E2E, "e2e.live_final_to_audio": "SKIP"}
STAGES["cache-miss"] = {**E2E, "e2e.live_final_to_audio": "PASS"}
VENUE = ("cold_open", "cache_live_fifo", "long_prose", "fullscreen_reconnect",
         "ftb_recover", "panic_recover", "caption_visibility_and_reconnect", "dress_rehearsal")
LATENCY = {"opening": 0.5, "cache_hit": 0.5, "cache_miss": 3.2}
ORIGIN = {"opening": "trigger_to_audible", "cache_hit": "question_end_to_audible",
          "cache_miss": "question_end_to_audible"}


def finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def percentile(values, p):
    return sorted(values)[math.ceil(p * len(values)) - 1]


def evaluate(manifest, load_report):
    rows = []

    def row(key, status, detail, **metrics):
        rows.append(dict(id=key, status=status, detail=detail, **metrics))

    def result():
        statuses = {x["status"] for x in rows}
        return {"schema": SCHEMA, "status": "FAIL" if "FAIL" in statuses else
                "REVIEW" if "REVIEW" in statuses else "PASS", "checks": rows}

    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
        row("manifest", "REVIEW", "missing or unsupported manifest schema")
        return result()
    candidate = manifest.get("candidate_sha")
    setup = manifest.get("setup")
    required_setup = {"capture_profile", "workload_sha256", "video", "audio", "browser", "environment"}
    if (not SHA.fullmatch(str(candidate)) or not isinstance(setup, dict)
            or any(not isinstance(setup.get(k), str) or not setup[k].strip() for k in required_setup)
            or not DIGEST.fullmatch(str(setup.get("workload_sha256")))):
        row("manifest", "REVIEW", "exact candidate and capture setup not bound")
        return result()
    reports = manifest.get("reports")
    reports = reports if isinstance(reports, dict) else {}
    for name, required in STAGES.items():
        ref = reports.get(name)
        if (not isinstance(ref, dict) or ref.get("candidate_sha") != candidate
                or ref.get("capture_profile") != setup["capture_profile"]):
            row(name, "REVIEW", "report missing or from another version/setup")
            continue
        try:
            report = load_report(ref)
        except (ValueError, OSError, TypeError, KeyError):
            row(name, "REVIEW", "unreadable, out-of-bundle or digest mismatch")
            continue
        if not isinstance(report, dict) or not isinstance(report.get("checks"), list):
            row(name, "REVIEW", "report shape invalid")
            continue
        by_id = {}
        invalid = False
        for c in report["checks"]:
            if not isinstance(c, dict):
                invalid = True
                continue
            key = c.get("id") or c.get("name")
            if not isinstance(key, str) or key in by_id:
                invalid = True
                continue
            by_id[key] = c.get("status")
        if invalid or any(not isinstance(v, str) for v in by_id.values()):
            row(name, "REVIEW", "malformed or duplicate check identifiers")
            continue
        failed = [k for k, v in by_id.items() if v == "FAIL"]
        unit = report.get("unit_tests")
        if failed or report.get("status") == "FAIL" or (
                name == "units" and isinstance(unit, dict) and unit.get("status") == "FAIL"):
            row(name, "FAIL", ", ".join(failed) or "artifact reports failure")
            continue
        missing = [k for k, status in required.items() if by_id.get(k) != status]
        row_review = [k for k, v in by_id.items() if v not in ("PASS", required.get(k))
                      and not (name == "av" and k in ("webrtc.video_gap_p99", "browser.rvfc_gap_p99")
                               and v == "SKIP")]
        if name == "av" and not any(by_id.get(k) == "PASS" for k in
                                    ("webrtc.video_gap_p99", "browser.rvfc_gap_p99")):
            missing.append("receiver_or_renderer_video_gap_p99")
        if name == "units":
            modules = unit.get("tests") if isinstance(unit, dict) else None
            if not isinstance(modules, list) or not modules or unit.get("status") != "PASS":
                missing.append("nonempty successful unit run")
            else:
                seen = set()
                for module in modules:
                    if not isinstance(module, dict):
                        missing.append("structured per-module execution evidence")
                        continue
                    mid = module.get("module")
                    if module.get("status") == "FAIL":
                        failed.append(str(mid))
                        continue
                    if (not isinstance(mid, str) or not mid.strip() or mid in seen or
                            module.get("status") != "PASS" or type(module.get("ran")) is not int
                            or module["ran"] <= 0 or type(module.get("skipped")) is not int
                            or module["skipped"] != 0 or type(module.get("rc")) is not int or module["rc"] != 0):
                        missing.append("module skipped, incomplete or ambiguous: " + str(mid))
                        continue
                    seen.add(mid)
                absent = sorted(set(REQUIRED_MODULES) - seen)
                if absent:
                    missing.append("required modules not executed successfully: " + ", ".join(absent))
                if failed:
                    row(name, "FAIL", ", ".join(failed))
                    continue
        if name == "components":
            comp = report.get("component_status")
            if not isinstance(comp, dict) or any(comp.get(k) != "PASS" for k in ("asr", "tts", "llm", "render")):
                missing.append("four successful component verdicts (WARN is not PASS)")
        if name.startswith("cache-"):
            e2e = report.get("measurements")
            e2e = e2e.get("e2e") if isinstance(e2e, dict) else None
            pcm = e2e.get("pcm_audio") if isinstance(e2e, dict) else None
            actions = pcm.get("per_action") if isinstance(pcm, dict) else None
            if (not isinstance(pcm, dict) or pcm.get("clock") != "receiver_monotonic_ns"
                    or not isinstance(actions, list) or not actions):
                missing.append("receiver PCM per-action evidence")
            elif any(not isinstance(action, dict) or not finite(action.get("final_to_audio_s"))
                     for action in actions):
                row(name, "FAIL", "receiver PCM contains missing or negative response latency")
                continue
            else:
                host = e2e.get("host_actions")
                if not isinstance(host, list) or not all(isinstance(x, dict) for x in host):
                    missing.append("expected spoken actions unavailable")
                else:
                    kinds = [x.get("kind") for x in host]
                    expected = [k for k in kinds if k in ("answer", "advance", "prompt", "time_check")]
                    # The emitter writes a separate opening record, omits closing and returns
                    # one PCM row per other spoken action, in queue order (including repeats).
                    if not all(k in kinds for k in ("opening", "answer", "advance", "closing")) or (
                            [x.get("kind") for x in actions] != expected):
                        missing.append("receiver rows do not cover the ordered host actions")
                    opening = pcm.get("opening_from_feed_s")
                    if not isinstance(opening, dict) or not finite(opening.get("first_audio_s")):
                        missing.append("opening not observed by receiver")
        if name == "av":
            # av_sync_gate.write_report stores /host/status telemetry under status.
            # Its verdict is the list of checks, NOT this dictionary.
            telemetry = report.get("status")
            if not isinstance(telemetry, dict) or not (
                    "render_error" in telemetry and type(telemetry.get("render_audio_only")) is bool):
                missing.append("renderer health snapshot unavailable")
            elif telemetry.get("render_error") or telemetry["render_audio_only"]:
                row(name, "FAIL", "renderer unhealthy or audio-only at capture")
                continue
            counts = Counter(by_id.values())
            observed = report.get("summary")
            if not isinstance(observed, dict) or any(
                    type(observed.get(k, 0)) is not int or observed.get(k, 0) != counts[k]
                    for k in ("PASS", "FAIL", "REVIEW", "SKIP")):
                missing.append("A/V summary does not match raw checks")
        else:
            if report.get("schema") != "kunyu.optimization_gate.v1" or report.get("status") != "PASS":
                missing.append("missing or nonpassing optimization verdict")
        if missing or row_review:
            row(name, "REVIEW", ", ".join(dict.fromkeys(missing + row_review)) or "report not PASS")
        else:
            row(name, "PASS", "required checks present and passing")

    venue = manifest.get("venue")
    evaluations = venue.get("scenarios") if isinstance(venue, dict) else None
    if (not isinstance(evaluations, dict) or venue.get("profile") != setup["capture_profile"]
            or venue.get("candidate_sha") != candidate or not isinstance(venue.get("reviewer"), str) or not venue["reviewer"].strip()
            or venue.get("source") != "projector_speaker_recording"):
        evaluations = {}
    for key in VENUE:
        v = evaluations.get(key)
        if not isinstance(v, dict) or not DIGEST.fullmatch(str(v.get("recording_sha256"))) or not v.get("timecode"):
            row("venue." + key, "REVIEW", "same-build projector+speaker recording or reviewer missing")
        elif v.get("status") in ("PASS", "FAIL"):
            row("venue." + key, v["status"], "reviewed physical recording")
        else:
            row("venue." + key, "REVIEW", "verdict missing")

    latency = manifest.get("latency")
    base_ids = set()
    for group in ("cache_hit", "cache_miss"):
        entry = latency.get(group) if isinstance(latency, dict) else None
        prev = entry.get("baseline") if isinstance(entry, dict) else None
        if isinstance(prev, dict) and isinstance(prev.get("candidate_sha"), str):
            base_ids.add(prev["candidate_sha"])
    for key, p50_limit in LATENCY.items():
        entry = latency.get(key) if isinstance(latency, dict) else None
        ident = "latency." + key
        def samples(run, sha):
            if (not isinstance(run, dict) or run.get("candidate_sha") != sha or
                    run.get("setup") != setup or run.get("origin") != ORIGIN[key]
                    or run.get("source") != "audible_receiver"
                    or not DIGEST.fullmatch(str(run.get("recording_sha256")))):
                return None
            attempts = run.get("attempts")
            if not isinstance(attempts, list) or not attempts:
                return None
            ids = set()
            values = []
            for attempt in attempts:
                if not isinstance(attempt, dict) or not isinstance(attempt.get("id"), str) or not attempt["id"] or attempt["id"] in ids:
                    return None
                ids.add(attempt["id"])
                values.append(attempt.get("seconds"))
            return ids, values
        old = entry.get("baseline") if isinstance(entry, dict) else None
        new = entry.get("candidate") if isinstance(entry, dict) else None
        old_sha = old.get("candidate_sha") if isinstance(old, dict) else None
        before = samples(old, old_sha) if SHA.fullmatch(str(old_sha)) and old_sha != candidate else None
        after = samples(new, candidate)
        if after is None:
            row(ident, "REVIEW", "no same-setup audible receiver attempt set")
            continue
        after_ids, after = after
        if not all(finite(n) for n in after):
            row(ident, "FAIL", "one or more attempts have no valid audible onset",
                attempts=len(after), measured=sum(finite(n) for n in after))
            continue
        p50 = percentile(after, .50)
        metrics = dict(attempts=len(after), p50_s=p50, p50_limit_s=p50_limit)
        if p50 > p50_limit:
            row(ident, "FAIL", "existing p50 budget exceeded", **metrics)
            continue
        if (len(after) < MIN_P99 or (key != "opening" and
                (len(base_ids) != 1 or before is None or before[0] != after_ids or not all(finite(n) for n in before[1])))):
            row(ident, "REVIEW", "minimum 100 complete trials per bucket; comparable baseline required for Q&A", **metrics)
            continue
        tail = percentile(after, .99)
        metrics.update(p95_s=percentile(after, .95), p99_s=tail, max_s=max(after))
        if key == "opening":
            row(ident, "PASS", "existing p50 budget; opening p99 recorded, no approved tail threshold", **metrics)
        else:
            base = percentile(before[1], .99)
            row(ident, "PASS" if tail <= base / 2 else "FAIL", "P99 target: 50% of comparable baseline",
                baseline_p99_s=base, p99_limit_s=base / 2, **metrics)
    return result()


def load_local(root, ref):
    path = (root / ref["file"]).resolve()
    if root not in path.parents or not DIGEST.fullmatch(str(ref.get("sha256"))):
        raise ValueError("report reference outside evidence directory or invalid hash")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != ref["sha256"]:
        raise ValueError("report digest mismatch")
    return json.loads(raw)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, nargs="?")
    parser.add_argument("--print-unit-modules", action="store_true",
                        help="print the pinned module plan for optimization_gate.py --unit-tests")
    args = parser.parse_args()
    if args.print_unit_modules:
        print(",".join(REQUIRED_MODULES))
        return 0
    if args.manifest is None:
        parser.error("manifest is required unless --print-unit-modules is used")
    try:
        manifest = json.loads(args.manifest.read_bytes())
    except (OSError, ValueError):
        manifest = None
    verdict = evaluate(manifest, lambda ref: load_local(args.manifest.resolve().parent, ref))
    print(json.dumps(verdict, ensure_ascii=False, indent=2, allow_nan=False))
    return {"PASS": 0, "FAIL": 1, "REVIEW": 3}[verdict["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
