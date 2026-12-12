#!/usr/bin/env python3
"""Offline weak-link diagnostics, not a release gate or evidence of physical sound.

  python tests/tools/weaknet_av_probe.py --browser-dir tests/baseline/gates/AVSYNC-COMMERCIAL-20261210B
  python tests/tools/weaknet_av_probe.py --pcm /isolated/run_host_scenario/result.json

Input: av_sync_gate.py's samples/frames/marks and/or run_host_scenario.py's
--pcm-timing receiver capture. These are DIFFERENT clocks. Never subtract one
from the other. No server is started, no text/audio/IDs are copied to output.
An observed gap does not by itself identify a network fault. JSON output only:
exit 0 = analyzed, 2 = invalid evidence; neither is a release approval.
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from fractions import Fraction
import json
import math
from pathlib import Path

# Existing av_sync_gate cutoffs, used here to locate episodes, not to retune them.
GAP_MS = 120
OFFSET_MS = 150


def _number(value, integer=False):
    if isinstance(value, bool) or not isinstance(value, int if integer else (int, float)):
        raise ValueError("expected numeric clock or measurement")
    if not math.isfinite(value) or value < 0:
        raise ValueError("negative or non-finite clock or measurement")
    return value


def _clock(rows, key, integer=False):
    if not isinstance(rows, list) or len(rows) < 2 or not all(isinstance(r, dict) for r in rows):
        raise ValueError("need at least two rows for " + key)
    times = [_number(r.get(key), integer) for r in rows]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError("non-increasing " + key)
    return times


def _summary(values):
    ordered = sorted(values)
    return {key: round(ordered[math.ceil(len(ordered) * q) - 1], 3)
            for key, q in (("p50", .50), ("p95", .95), ("p99", .99), ("max", 1))}


def pcm_report(capture):
    """Separate delivery jitter from discontinuities in the source media timeline."""
    if not isinstance(capture, dict) or capture.get("clock") != "receiver_monotonic_ns":
        raise ValueError("expected receiver_monotonic_ns")
    frames = capture.get("frames")
    received = _clock(frames, "received_ns", integer=True)
    feed = _number(capture.get("feed_sent_ns"), integer=True)
    if not received[0] <= feed < received[-1]:
        raise ValueError("capture does not bracket the feed")
    gaps, overlaps, jitter, first = [], [], [], None
    prev_end = prev_duration = None
    for i, f in enumerate(frames):
        pts = _number(f.get("pts"), integer=True)
        count = _number(f.get("samples"), integer=True)
        rate = _number(f.get("sample_rate"), integer=True)
        raw_base = f.get("time_base")
        if not rate or not count or not isinstance(raw_base, str):
            raise ValueError("missing sample format")
        base = Fraction(raw_base)
        if base <= 0:
            raise ValueError("time_base must be positive")
        start, duration = pts * base, Fraction(count, rate)
        if i:
            delta = start - prev_end
            # Timestamps are exact fractions. Don't round a repeated block away.
            if delta > 0:
                gaps.append(float(delta * 1000))
            elif delta < 0:
                overlaps.append(float(-delta * 1000))
            jitter.append(abs((received[i] - received[i-1]) / 1e6 - float(prev_duration * 1000)))
        prev_end, prev_duration = start + duration, duration
        if "first_above_threshold_sample" not in f:
            raise ValueError("missing receiver onset observation")
        sample = f["first_above_threshold_sample"]
        if sample is not None:
            if _number(sample, integer=True) >= count:
                raise ValueError("onset outside audio block")
            if first is None and received[i] >= feed:
                first = round((received[i] - feed) / 1e6 + 1000 * sample / rate, 3)
    return {
        "frame_count": len(frames),
        "feed_to_first_receiver_energy_ms": first,
        "arrival_spacing_error_ms": _summary(jitter),
        "pts_gap_count": len(gaps), "largest_pts_gap_ms": max(gaps, default=0),
        "pts_overlap_count": len(overlaps), "largest_pts_overlap_ms": max(overlaps, default=0),
        "content_replay": "unmeasured: fresh timestamps can carry repeated words",
    }


def _catch_up(frames, i):
    """Three consecutive fresh rVFC frames, not just one callback after a stall."""
    start = previous = frames[i - 1]
    run = 0
    for j in range(i, len(frames)):
        f = frames[j]
        if j > i and f["now"] - previous["now"] > GAP_MS:
            break  # next episode, not a successful recovery here
        valid = (f["media"] > previous["media"] and f["at"] > previous["at"]
                 and abs(f["media"] - f["at"]) * 1000 <= OFFSET_MS)
        run = run + 1 if valid else 0
        if run == 3:
            return round(f["now"] - start["now"], 1)
        previous = f
    return None


def browser_report(samples, frames, marks):
    """Check presentation gaps against independent 20 Hz receiver observations."""
    # Reuse the repository's mouth-ROI evidence rule, not a full-frame proxy.
    from av_sync_gate import mouth_evidence, SAMPLE_MS

    times, callbacks = _clock(samples, "now"), _clock(frames, "now")
    for f in frames:
        for k in ("media", "at"):
            _number(f.get(k))
    for r in samples:
        _number(r.get("vf"), integer=True)
        _number(r.get("at"))
        for k in ("rms", "mouthDiff"):
            if r.get(k) is not None:
                _number(r[k])
    if callbacks[0] >= times[-1] or times[0] >= callbacks[-1]:
        raise ValueError("non-overlapping frame and sample capture")
    if not isinstance(marks, list) or not all(isinstance(m, dict) for m in marks):
        raise ValueError("invalid marks")
    bounds = {}
    for m in marks:
        name = m.get("name")
        if name in ("content_start", "content_end", "prose_start"):
            if name in bounds:
                raise ValueError("duplicate phase mark")
            bounds[name] = _number(m.get("now"))
    start, end = bounds.get("content_start"), bounds.get("content_end")
    if start is None or end is None or start >= end or end > bounds.get("prose_start", end):
        raise ValueError("missing or invalid content interval")
    if start >= times[-1] or end <= times[0]:
        raise ValueError("content marks outside the sample capture")
    content = [r for r in samples if start <= r["now"] <= end]
    if content and content[0].get("mouthDiff") is None:
        content = content[1:]  # first difference requires an earlier frame
    oral = mouth_evidence(content)
    threshold = max(.004, .12 * max((r.get("rms") or 0) for r in samples))
    gaps, events = [], []
    for i, (a, b) in enumerate(zip(callbacks, callbacks[1:]), 1):
        gaps.append(b - a)
        if b - a <= GAP_MS:
            continue
        rows = samples[bisect_right(times, a):bisect_right(times, b)]
        obs = [a, *(r["now"] for r in rows), b]
        covered = (len(rows) >= 2 and all(r.get("rms") is not None for r in rows)
                   and max(y-x for x, y in zip(obs, obs[1:])) <= 3 * SAMPLE_MS)
        # Do not infer audio loss from silence or played speech from an advancing clock.
        ev = {"since_first_sample_ms": round(a - times[0], 1),
              "callback_gap_ms": round(b - a, 1),
              "voice_observed": any(r["rms"] >= threshold for r in rows) if covered else None,
              "video_counter_delta": rows[-1]["vf"] - rows[0]["vf"] if covered else None,
              "audio_clock_delta_ms": round((rows[-1]["at"]-rows[0]["at"])*1000, 1) if covered else None,
              "three_fresh_frames_from_last_good_ms": _catch_up(frames, i)}
        events.append(ev)
    # Do not compare free prose or a pre-outage probe with post-outage sound.
    tail = max((b for a, b in zip(callbacks, callbacks[1:]) if b - a > GAP_MS), default=None)
    unobserved_tail = max(0, times[-1] - callbacks[-1])
    after_gap = None
    if tail is not None:
        if unobserved_tail > GAP_MS or events[-1]["three_fresh_frames_from_last_good_ms"] is None:
            after_gap = {"status": "REVIEW", "reason": "missing sustained frame recovery"}
        else:
            after_gap = mouth_evidence([r for r in content if r["now"] > tail])
    return {"sample_count": len(samples), "callback_count": len(frames),
            "observer_max_gap_ms": round(max(b - a for a, b in zip(times, times[1:])), 1),
            "callback_spacing_ms": _summary(gaps), "episodes": events,
            "tail_without_callback_ms": round(unobserved_tail, 1),
            "mouth_envelope": oral,
            "mouth_after_last_gap": after_gap}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-dir", type=Path)
    parser.add_argument("--pcm", type=Path)
    args = parser.parse_args()
    if not args.browser_dir and not args.pcm:
        parser.error("supply --pcm or --browser-dir")
    result = {"scope": "offline diagnostics only", "release_approved": False}
    try:
        if args.browser_dir:
            result["browser"] = browser_report(*(
                json.loads((args.browser_dir / (name + ".json")).read_text(encoding="utf-8"))
                for name in ("samples", "frames", "marks")))
        if args.pcm:
            source = json.loads(args.pcm.read_text(encoding="utf-8"))
            if not isinstance(source, dict):
                raise ValueError("invalid PCM bundle")
            result["pcm"] = pcm_report(source.get("pcm_capture"))
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, ValueError, OverflowError, ZeroDivisionError, ImportError) as exc:
        parser.error(f"unavailable or invalid evidence: {exc}")


if __name__ == "__main__":
    main()
