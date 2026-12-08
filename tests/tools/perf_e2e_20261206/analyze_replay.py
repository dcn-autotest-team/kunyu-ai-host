"""Parse one run_host_scenario replay into a single performance/quality summary.

Input: receiver result.json (with --pcm-timing), host trace JSONL, isolated app log.
Outputs JSON + Markdown with hard numbers and the raw intervals behind them.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
from pathlib import Path


def pct(vals, p):
    if not vals:
        return None
    vals = sorted(vals)
    k = max(0, min(len(vals) - 1, int(round((len(vals) - 1) * p))))
    return round(vals[k], 3)


def summarize(result_path: Path, trace_path: Path, applog_path: Path | None, out_dir: Path, label: str) -> dict:
    b = json.loads(result_path.read_text(encoding="utf-8"))
    events = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    t0 = events[0]["t"]
    feed_epoch = b["feed_start_epoch"]
    feed_ns = b["pcm_capture"]["feed_sent_ns"]
    offset = round(feed_epoch * 1e9) - feed_ns  # receiver monotonic ns -> epoch ns
    frames = sorted(b["pcm_capture"]["frames"], key=lambda f: f["received_ns"])

    def to_epoch_s(mono_ns):
        return (mono_ns + offset) / 1e9

    def audible_ns(frame):
        s = frame.get("first_above_threshold_sample")
        if s is None:
            return None
        return frame["received_ns"] + round(s / (frame.get("sample_rate") or 16000) * 1e9)

    audible = sorted(n for n in (audible_ns(f) for f in frames) if n is not None)
    first_audible_epoch = to_epoch_s(audible[0]) if audible else None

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
            lines.setdefault(tid, {}).setdefault(e["name"], e)

    rows = []
    for tid, line in lines.items():
        q = line.get("host_line_queued")
        if not q:
            continue
        text = q.get("text") or ""
        post = line.get("tts_posted")
        fs = line.get("tts_first_sound")
        sd = line.get("speech_done")
        wa = line.get("webrtc_audio_start")
        mk = markers.get(tid, {})
        row = {
            "trace_id": tid, "kind": q.get("kind"), "turn_id": q.get("turn_id"),
            "chars": len(text), "text": text,
            "posted_epoch": post["t"] if post else None,
            "posted_s": round(post["t"] - t0, 3) if post else None,
            "first_sound_s": round(fs["t"] - t0, 3) if fs else None,
            "speech_done_s": round(sd["t"] - t0, 3) if sd else None,
            "webrtc_audio_start_s": round(wa["t"] - t0, 3) if wa else None,
            "posted_to_first_sound_s": round(fs["t"] - post["t"], 3) if fs and post else None,
            "posted_to_webrtc_audio_s": round(wa["t"] - post["t"], 3) if wa and post else None,
        }
        if q.get("turn_id") in asr_finals:
            row["asr_final_to_line_s"] = round(q["t"] - asr_finals[q["turn_id"]], 3)
        if "start" in mk and "end" in mk:
            s, e = mk["start"], mk["end"]
            sel = [f for f in frames if s <= f["received_ns"] <= e]
            row["pcm_frames"] = len(sel)
            row["marker_speech_s"] = round((e - s) / 1e9, 3)
            row["pcm_audio_s"] = round(len(sel) * 0.02, 3)
            row["marker_start_s"] = round(to_epoch_s(s) - feed_epoch, 3)
            row["marker_end_s"] = round(to_epoch_s(e) - feed_epoch, 3)
            cand = [f for f in sel if audible_ns(f) is not None]
            if cand:
                onset_ns = audible_ns(cand[0])
                row["audible_start_s"] = round(to_epoch_s(onset_ns) - feed_epoch, 3)
                row["leading_silence_s"] = round((onset_ns - s) / 1e9, 3)
                after = [f for f in sel if f["received_ns"] >= cand[0]["received_ns"]]
                diffs = [y["received_ns"] - x["received_ns"] for x, y in zip(after, after[1:])]
                row["pcm_gap_max_after_onset_ms"] = round(max(diffs) / 1e6, 1) if diffs else 0.0
                row["pcm_gaps_over_80ms"] = sum(d > 80_000_000 for d in diffs)
                row["pcm_gap_over_80ms_ms"] = [round(d / 1e6, 1) for d in diffs if d > 80_000_000]
            if row.get("pcm_audio_s"):
                row["chars_per_pcm_sec"] = round(len(text) / row["pcm_audio_s"], 2)
        rows.append(row)

    # line end -> next line start (trace timestamps and receiver markers)
    # A cached (or missing) utterance has no raw TTS first-sound event. Keep
    # it in queue order rather than omitting it or jumping over it in transitions.
    rows_sorted = sorted(rows, key=lambda r: lines[r["trace_id"]]["host_line_queued"]["t"])
    transitions = []
    for prev, nxt in zip(rows_sorted, rows_sorted[1:]):
        done, sound = prev.get("speech_done_s"), nxt.get("first_sound_s")
        end, audible_start = prev.get("marker_end_s"), nxt.get("audible_start_s")
        if (done is not None and sound is not None) or (end is not None and audible_start is not None):
            transitions.append({
                "from": prev["kind"], "to": nxt["kind"],
                "speech_done_to_next_first_sound_s": round(sound - done, 3)
                if done is not None and sound is not None else None,
                "marker_end_to_next_audible_s": round(audible_start - end, 3)
                if end is not None and audible_start is not None else None,
            })

    feed_to_first = round(first_audible_epoch - feed_epoch, 3) if first_audible_epoch else None
    wall = round(events[-1]["t"] - t0, 3)
    feed_to_end = round(events[-1]["t"] - feed_epoch, 3)
    rec_audio_s = b["avatar_audio"]["seconds"]
    transcript = (b.get("final_status", {}).get("brain") or {}).get("transcript") or []
    host_log = (b.get("final_status", {}).get("brain") or {}).get("host_log") or []
    minutes = b.get("minutes") or ""
    status = b.get("final_status") or {}
    summary = {
        "label": label,
        "run_id": events[0].get("run_id"),
        "sessionid": b.get("sessionid"),
        "feed_start_epoch": feed_epoch,
        "total_wall_s": wall,
        "feed_to_meeting_end_s": feed_to_end,
        "feed_to_first_audible_s": feed_to_first,
        "receiver_audio_s": rec_audio_s,
        "receiver_pcm_frames": len(frames),
        "receiver_pcm_audio_s": round(len(frames) * 0.02, 2),
        "transcript_count": len(transcript),
        "host_line_count": len(host_log),
        "minutes_bytes": len(minutes.encode("utf-8")),
        "minutes_has_agenda": "议程" in minutes,
        "minutes_has_decision": "结论" in minutes or "决定" in minutes,
        "minutes_has_action": "待办" in minutes or "行动" in minutes,
        "minutes_path": status.get("last_minutes_path") or (status.get("brain") or {}).get("minutes_path"),
        "errors": {k: status.get(k) for k in ("error", "asr_error", "tts_error", "llm_error", "render_error")},
        "lines": rows_sorted,
        "transitions": transitions,
    }
    lat = [r["posted_to_first_sound_s"] for r in rows_sorted if r.get("posted_to_first_sound_s") is not None]
    gaps = [r["pcm_gap_max_after_onset_ms"] for r in rows_sorted if r.get("pcm_gap_max_after_onset_ms") is not None]
    over = sum(r.get("pcm_gaps_over_80ms", 0) for r in rows_sorted)
    lines_over = [{"kind": r["kind"], "gaps": r.get("pcm_gap_over_80ms_ms")} for r in rows_sorted
                  if r.get("pcm_gaps_over_80ms", 0)]
    asr_lat = [r["asr_final_to_line_s"] for r in rows_sorted if r.get("asr_final_to_line_s") is not None]
    summary["stats"] = {
        "posted_to_first_sound_s": {"n": len(lat), "p50": pct(lat, .5), "max": max(lat) if lat else None,
                                    "values": lat},
        "pcm_gap_max_after_onset_ms": {"n": len(gaps), "p50": pct(gaps, .5), "max": max(gaps) if gaps else None,
                                       "values": gaps},
        "pcm_gaps_over_80ms_total": over,
        "lines_with_gaps_over_80ms": lines_over,
        "asr_final_to_line_s": {"n": len(asr_lat), "p50": pct(asr_lat, .5), "max": max(asr_lat) if asr_lat else None,
                                 "values": asr_lat},
        "speech_done_to_next_first_sound_s": {k: pct([t[k] for t in transitions if t[k] is not None], .5)
                                              if transitions else None for k in ("speech_done_to_next_first_sound_s",)},
        "chars_per_pcm_sec": [r.get("chars_per_pcm_sec") for r in rows_sorted],
    }
    summary["tts_log"] = parse_tts_log(applog_path, events[0]["t"] - 2, events[-1]["t"] + 5) if applog_path and applog_path.is_file() else None
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"summary_{label}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / f"summary_{label}.md").write_text(render_md(summary), encoding="utf-8")
    return summary


def parse_tts_log(path: Path, start_epoch: float | None = None, end_epoch: float | None = None) -> dict:
    from datetime import datetime, timedelta, timezone
    cst = timezone(timedelta(hours=8))
    raw = path.read_text(encoding="utf-8", errors="replace")
    selected = []
    for line in raw.splitlines():
        if start_epoch is not None and len(line) >= 19:
            try:
                ts = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=cst).timestamp()
            except ValueError:
                selected.append(line)
                continue
            if ts < start_epoch or ts > end_epoch:
                continue
        selected.append(line)
    text = "\n".join(selected)
    first_sound = []
    for m in re.finditer(r"OmniTTS first sound: \+([0-9.]+)s from request", text):
        first_sound.append(float(m.group(1)))
    first_chunk = [float(m.group(1)) for m in re.finditer(r"OmniTTS first chunk latency: ([0-9.]+)s", text)]
    stream_done = []
    for m in re.finditer(r"OmniTTS stream done: mode=buffered, wall=([0-9.]+)s, first_sound=([0-9.]+)s, buffered=([0-9.]+)s, audio=([0-9.]+)s", text):
        stream_done.append({"wall_s": float(m.group(1)), "first_sound_s": float(m.group(2)),
                            "buffered_s": float(m.group(3)), "audio_s": float(m.group(4))})
    render = [float(m.group(1)) for m in re.finditer(r"\[RemoteM150\] chunk audio=[0-9.]+s render=([0-9.]+)s", text)]
    return {
        "tts_first_sound_s": {"n": len(first_sound), "p50": pct(first_sound, .5), "max": max(first_sound) if first_sound else None,
                               "values": first_sound},
        "tts_first_chunk_s": {"n": len(first_chunk), "p50": pct(first_chunk, .5), "max": max(first_chunk) if first_chunk else None,
                               "values": first_chunk},
        "tts_stream_done": stream_done,
        "render_chunk_s": {"n": len(render), "p50": pct(render, .5), "p90": pct(render, .9),
                            "max": max(render) if render else None, "values": render},
    }


def render_md(s: dict) -> str:
    lines = [
        f"# Replay summary: {s['label']}",
        "",
        f"- session: `{s['sessionid']}`  run: `{s['run_id']}`",
        f"- total wall: {s['total_wall_s']}s; feed->meeting end: {s['feed_to_meeting_end_s']}s",
        f"- feed->first host audible: **{s['feed_to_first_audible_s']}s**",
        f"- receiver PCM: {s['receiver_pcm_frames']} frames / {s['receiver_pcm_audio_s']}s; recorded audio {s['receiver_audio_s']}s",
        f"- transcript turns: {s['transcript_count']}; host lines: {s['host_line_count']}; minutes {s['minutes_bytes']} bytes",
        f"- minutes keys: agenda={s['minutes_has_agenda']} decision={s['minutes_has_decision']} action={s['minutes_has_action']}",
        "",
        "| # | kind | chars | posted->first sound (s) | posted->webrtc audio (s) | PCM audio (s) | leading silence (s) | max gap after onset (ms) | >80ms gaps | chars/s |",
        "|---|------|-------|------------------------|--------------------------|---------------|---------------------|-------------------------|------------|---------|",
    ]
    for i, r in enumerate(s["lines"], 1):
        lines.append("| {i} | {k} | {c} | {a} | {b} | {d} | {l} | {g} | {n} | {cps} |".format(
            i=i, k=r.get("kind"), c=r.get("chars"),
            a=r.get("posted_to_first_sound_s"), b=r.get("posted_to_webrtc_audio_s"),
            d=r.get("pcm_audio_s"), l=r.get("leading_silence_s"),
            g=r.get("pcm_gap_max_after_onset_ms"), n=r.get("pcm_gaps_over_80ms") or 0,
            cps=r.get("chars_per_pcm_sec")))
    st = s["stats"]
    lines += ["", "## Stats", "",
              f"- posted->first sound: p50 {st['posted_to_first_sound_s']['p50']}s, max {st['posted_to_first_sound_s']['max']}s",
              f"- max PCM gap after audible onset: p50 {st['pcm_gap_max_after_onset_ms']['p50']}ms, max {st['pcm_gap_max_after_onset_ms']['max']}ms",
              f"- >80ms PCM gaps total: {st['pcm_gaps_over_80ms_total']}",
              f"- ASR final->host line queued: p50 {st['asr_final_to_line_s']['p50']}s, max {st['asr_final_to_line_s']['max']}s",
              "", "## Line transitions (actual playback end -> next onset)", ""]
    for t in s["transitions"]:
        lines.append(f"- {t['from']} -> {t['to']}: playback silence {t['marker_end_to_next_audible_s']}s "
                     f"(synthesis-done -> next first sound {t['speech_done_to_next_first_sound_s']}s)")
    if s.get("tts_log"):
        t = s["tts_log"]
        lines += ["", "## TTS / render log", "",
                  f"- TTS first sound: p50 {t['tts_first_sound_s']['p50']}s, max {t['tts_first_sound_s']['max']}s",
                  f"- TTS first chunk: p50 {t['tts_first_chunk_s']['p50']}s, max {t['tts_first_chunk_s']['max']}s",
                  f"- render chunk: p50 {t['render_chunk_s']['p50']}s, p90 {t['render_chunk_s']['p90']}s, max {t['render_chunk_s']['max']}s"]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", required=True, type=Path)
    ap.add_argument("--trace", required=True, type=Path)
    ap.add_argument("--applog", type=Path, default=None)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--label", required=True)
    args = ap.parse_args()
    s = summarize(args.result, args.trace, args.applog, args.out, args.label)
    print(render_md(s))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
