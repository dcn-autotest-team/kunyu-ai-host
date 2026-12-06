"""Analyze a fixed-cache replay: hit/miss counts and cached-vs-live latencies.

The app log is authoritative for hit/miss (one line per host line). The trace
distinguishes cached lines by the absence of tts_first_sound (cache playback
emits render_first_video + webrtc_audio_start directly). PCM gaps come from the
receiver's per-frame timing.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path


def pct(vals, p):
    if not vals:
        return None
    vals = sorted(vals)
    k = max(0, min(len(vals) - 1, int(round((len(vals) - 1) * p))))
    return round(vals[k], 3)


def parse_log_window(path: Path, start: float, end: float) -> str:
    cst = timezone(timedelta(hours=8))
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            ts = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=cst).timestamp()
        except ValueError:
            out.append(line)
            continue
        if start <= ts <= end:
            out.append(line)
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", required=True, type=Path)
    ap.add_argument("--trace", required=True, type=Path)
    ap.add_argument("--applog", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--label", required=True)
    args = ap.parse_args()
    b = json.loads(args.result.read_text(encoding="utf-8"))
    events = [json.loads(line) for line in args.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
    t0, t_end = events[0]["t"], events[-1]["t"]
    log = parse_log_window(args.applog, t0 - 2, t_end + 2)
    cache_events = [(m.group(1), m.group(2), m.group(3)) for m in re.finditer(
        r"\[RemoteM150\] cache (hit|miss) kind=([^ ]+) chars=(\d+)", log)]

    feed_epoch = b["feed_start_epoch"]
    feed_ns = b["pcm_capture"]["feed_sent_ns"]
    offset = round(feed_epoch * 1e9) - feed_ns
    frames = sorted(b["pcm_capture"]["frames"], key=lambda f: f["received_ns"])
    markers = {}
    for e in b["pcm_capture"]["speech_events"]:
        tid = e.get("_trace_id")
        if tid:
            markers.setdefault(tid, {})[e["status"]] = e["received_ns"]

    lines = {}
    asr_finals = {}
    for e in events:
        if e["name"] == "asr_final" and e.get("turn_id") is not None:
            asr_finals.setdefault(e["turn_id"], e["t"])
        tid = e.get("trace_id")
        if tid:
            lines.setdefault(tid, {})[e["name"]] = e
    rows = []
    for tid, line in lines.items():
        q = line.get("host_line_queued")
        if not q:
            continue
        post = line.get("tts_posted")
        fs = line.get("tts_first_sound")
        pa = line.get("audio_pacer_start")
        wa = line.get("webrtc_audio_start")
        rv = line.get("render_first_video")
        sd = line.get("speech_done")
        cache = "live" if (pa is not None or fs is not None) else ("hit" if wa is not None else "unknown")
        live_first = (fs if fs is not None else (pa if pa is not None else wa)) if cache == "live" else None
        live_source = ("tts_first_sound" if fs is not None else
                       "audio_pacer_start" if pa is not None else
                       "webrtc_audio_start" if wa is not None else None)
        row = {"kind": q.get("kind"), "turn_id": q.get("turn_id"), "chars": len(q.get("text") or ""),
               "status": cache,
               "posted_s": round(post["t"] - t0, 3) if post else None,
               "posted_to_audio_start_s": round(wa["t"] - post["t"], 3) if wa and post else None,
               "posted_to_render_first_video_s": round(rv["t"] - post["t"], 3) if rv and post else None,
               "posted_to_audio_pacer_s": round(pa["t"] - post["t"], 3) if pa and post else None,
               "posted_to_first_sound_s": round(live_first["t"] - post["t"], 3)
               if live_first is not None and post else None,
               "live_first_source": live_source if cache == "live" else None,
               "audio_span_s": round(sd["t"] - wa["t"], 3) if sd and wa else None}
        mk = markers.get(tid, {})
        if "start" in mk and "end" in mk:
            sel = [f for f in frames if mk["start"] <= f["received_ns"] <= mk["end"]]
            row["pcm_frames"] = len(sel)
            row["pcm_audio_s"] = round(len(sel) * 0.02, 3)
            row["audio_span_s"] = round((mk["end"] - mk["start"]) / 1e9, 3)
            onset = next((f for f in sel if f.get("first_above_threshold_sample") is not None), None)
            if onset:
                row["audible_start_s"] = round((onset["received_ns"] + offset) / 1e9 - feed_epoch, 3)
                after = [f for f in sel if f["received_ns"] >= onset["received_ns"]]
                diffs = [y["received_ns"] - x["received_ns"] for x, y in zip(after, after[1:])]
                row["pcm_gap_max_after_onset_ms"] = round(max(diffs) / 1e6, 1) if diffs else 0.0
                row["pcm_gaps_over_80ms"] = sum(d > 80_000_000 for d in diffs)
                row["pcm_gap_over_80ms_ms"] = [round(d / 1e6, 1) for d in diffs if d > 80_000_000]
                row["chars_per_pcm_sec"] = round(len(q.get("text") or "") / row["pcm_audio_s"], 2) if row["pcm_audio_s"] else None
        if q.get("turn_id") in asr_finals and row.get("audible_start_s") is not None:
            row["asr_final_to_audible_s"] = round(row["audible_start_s"] - (asr_finals[q["turn_id"]] - feed_epoch), 3)
        rows.append(row)

    # The app log is emitted once per host line in order; prefer it over trace
    # shape (live audio-first lines do not emit tts_first_sound).
    for row, (status, kind, chars) in zip(rows, cache_events):
        row["status"] = "hit" if status == "hit" else "live"
        row["cache_log"] = {"status": status, "kind": kind, "chars": int(chars)}

    first_audible = min((r["audible_start_s"] for r in rows if r.get("audible_start_s") is not None), default=None)
    cached = [r for r in rows if r["status"] == "hit"]
    live = [r for r in rows if r["status"] == "live"]
    cached_lat = [r["posted_to_audio_start_s"] for r in cached if r["posted_to_audio_start_s"] is not None]
    live_lat = [r["posted_to_first_sound_s"] for r in live if r["posted_to_first_sound_s"] is not None]
    asr_lat = [r["asr_final_to_audible_s"] for r in rows if r.get("asr_final_to_audible_s") is not None]
    cache_by_kind = {}
    for r in cached:
        cache_by_kind.setdefault(r["kind"], []).append(r["posted_to_audio_start_s"])
    cache_events = cache_events[:len(rows)]
    hits = [(k, c) for status, k, c in cache_events if status == "hit"]
    misses = [(k, c) for status, k, c in cache_events if status == "miss"]
    trace_hits = sum(1 for r in rows if r["status"] == "hit")
    trace_live = sum(1 for r in rows if r["status"] == "live")
    summary = {
        "label": args.label,
        "sessionid": b.get("sessionid"),
        "run_id": events[0].get("run_id"),
        "total_wall_s": round(t_end - t0, 3),
        "feed_to_meeting_end_s": round(t_end - feed_epoch, 3),
        "feed_to_first_audible_s": first_audible,
        "receiver_audio_s": b["avatar_audio"]["seconds"],
        "receiver_pcm_frames": len(frames),
        "receiver_pcm_audio_s": round(len(frames) * 0.02, 2),
        "transcript_count": len((b.get("final_status", {}).get("brain") or {}).get("transcript") or []),
        "host_line_count": len(rows),
        "minutes_bytes": len((b.get("minutes") or "").encode("utf-8")),
        "errors": {k: (b.get("final_status") or {}).get(k) for k in
                   ("error", "asr_error", "tts_error", "llm_error", "render_error")},
        "log_counts": {"hits": len(hits), "misses": len(misses),
                        "trace_hits": trace_hits, "trace_live": trace_live,
                        "hit_by_kind": {k: sum(1 for x, _ in hits if x == k) for k in {x for x, _ in hits}},
                        "miss_by_kind": {k: sum(1 for x, _ in misses if x == k) for k in {x for x, _ in misses}}},
        "cached_latency_s": {"n": len(cached_lat), "p50": pct(cached_lat, .5), "max": max(cached_lat) if cached_lat else None,
                              "values": cached_lat,
                              "by_kind": {k: {"n": len(v), "p50": pct(v, .5), "max": max(v)} for k, v in cache_by_kind.items()}},
        "live_latency_s": {"n": len(live_lat), "p50": pct(live_lat, .5), "max": max(live_lat) if live_lat else None,
                            "values": live_lat},
        "asr_final_to_audible_s": {"n": len(asr_lat), "p50": pct(asr_lat, .5), "max": max(asr_lat) if asr_lat else None,
                                    "values": asr_lat},
        "pcm_gaps_over_80ms_total": sum(r.get("pcm_gaps_over_80ms", 0) for r in rows),
        "lines_with_gaps": [{"kind": r["kind"], "status": r["status"], "gaps": r["pcm_gap_over_80ms_ms"]}
                             for r in rows if r.get("pcm_gaps_over_80ms", 0)],
        "lines": rows,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"summary_{args.label}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    md = [f"# Cache replay: {args.label}", "",
          f"- session `{summary['sessionid']}` run `{summary['run_id']}`",
          f"- cache trace rows: **{trace_hits} hits / {trace_live} live**; cache log (first {len(rows)} events): {len(hits)} hits / {len(misses)} misses (hit kinds {summary['log_counts']['hit_by_kind']}; miss kinds {summary['log_counts']['miss_by_kind']})",
          f"- feed->first audible: {first_audible}s; total wall {summary['total_wall_s']}s; PCM {summary['receiver_pcm_audio_s']}s",
          f"- cached posted->audio start: p50 {summary['cached_latency_s']['p50']}s, max {summary['cached_latency_s']['max']}s (n={len(cached_lat)})",
          f"- live posted->first sound: p50 {summary['live_latency_s']['p50']}s, max {summary['live_latency_s']['max']}s (n={len(live_lat)})",
          f"- ASR final->audible: p50 {summary['asr_final_to_audible_s']['p50']}s, max {summary['asr_final_to_audible_s']['max']}s (n={len(asr_lat)})",
          f"- >80ms PCM gaps: {summary['pcm_gaps_over_80ms_total']}", "",
          "| # | kind | status | chars | posted->audio (s) | posted->first sound (s) | PCM audio (s) | max gap (ms) | >80ms |",
          "|---|------|--------|-------|-------------------|--------------------------|----------------|--------------|-------|"]
    for i, r in enumerate(rows, 1):
        md.append(f"| {i} | {r['kind']} | {r['status']} | {r['chars']} | {r['posted_to_audio_start_s']} | "
                  f"{r['posted_to_first_sound_s']} | {r.get('pcm_audio_s')} | {r.get('pcm_gap_max_after_onset_ms')} | "
                  f"{r.get('pcm_gaps_over_80ms', 0)} |")
    (args.out / f"summary_{args.label}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
