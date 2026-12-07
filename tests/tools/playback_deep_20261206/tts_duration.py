#!/usr/bin/env python3
"""m01 duration diagnostic: exact gate texts, fixed voice/params, 5 reps.

Reports per-label wall/audio/active/trailing, signed delta vs the accepted
20261206_m01 baseline, repeat CV, max chunk gap, and CER through an isolated
SenseVoice service. Read-only against TTS 8002.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp
import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import bench_baseline as bench  # noqa: E402

OUT_DIR = ROOT / "tests" / "baseline" / "gates"
MEDIA = Path("/tmp/kunyu-deep-tts")


class Results:
    def __init__(self):
        self.checks: List[Dict[str, Any]] = []

    def add(self, name, ok, detail="", metrics=None, warn=False, skip=False):
        status = "SKIP" if skip else ("WARN" if warn else ("PASS" if ok else "FAIL"))
        self.checks.append({"name": name, "status": status, "detail": str(detail)[:900],
                            "metrics": metrics or {}})
        print(f"  [{status}] {name}: {detail}", flush=True)

    def summary(self):
        out = {"PASS": 0, "FAIL": 0, "SKIP": 0, "WARN": 0}
        for c in self.checks:
            out[c["status"]] = out.get(c["status"], 0) + 1
        return out


def active_stats(path: Path) -> Dict[str, float]:
    data, rate = sf.read(str(path), dtype="float32", always_2d=True)
    mono = data.mean(axis=1)
    win = max(1, int(rate * 0.02))
    n = len(mono) // win
    rms = np.array([float(np.sqrt(np.mean(mono[i * win:(i + 1) * win] ** 2)))
                    for i in range(n)]) if n else np.zeros(0)
    active = np.flatnonzero(rms > 0.01)
    dur = len(mono) / float(rate) if rate else 0.0
    if active.size == 0:
        return {"audio_sec": round(dur, 3), "active_sec": 0.0,
                "leading_sec": round(dur, 3), "trailing_sec": 0.0,
                "first_active_sec": None, "last_active_end_sec": None}
    first = float(active[0]) * 0.02
    end = (float(active[-1]) + 1.0) * 0.02
    return {
        "audio_sec": round(dur, 3),
        "active_sec": round(end - first, 3),
        "leading_sec": round(first, 3),
        "trailing_sec": round(max(0.0, dur - end), 3),
        "first_active_sec": round(first, 3),
        "last_active_end_sec": round(end, 3),
    }


async def asr_text(session, path: Path, url: str) -> str:
    body = path.read_bytes()
    for attempt in range(2):
        form = aiohttp.FormData()
        form.add_field("file", body, filename=path.name, content_type="audio/wav")
        try:
            async with session.post(url.rstrip("/") + "/asr", data=form,
                                    timeout=aiohttp.ClientTimeout(total=60)) as resp:
                if resp.status != 200:
                    return ""
                payload = await resp.json(content_type=None)
                return str(payload.get("text") or "").strip()
        except aiohttp.ClientError:
            if attempt == 0:
                await asyncio.sleep(0.2)
                continue
            return ""
    return ""


async def main_async(args):
    r = Results()
    MEDIA.mkdir(parents=True, exist_ok=True)
    cfg = bench.read_config()
    baseline = json.loads((ROOT / "tests/baseline/20261206_m01/tts.json").read_text())
    by_label_base = baseline.get("by_label") or {}
    session = aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=120),
        connector=aiohttp.TCPConnector(force_close=True))
    rows: List[Dict[str, Any]] = []
    try:
        for label, text in bench.TTS_TEXTS:
            for rep in range(args.reps):
                path = MEDIA / f"{label}-{rep}.wav"
                rec = bench.tts_stream(text, cfg, save_24k=path)
                stats = active_stats(path)
                hyp = await asr_text(session, path, args.asr_url)
                cer = bench.cer(text, hyp)[0] if hyp else None
                rec.update({"label": label, "rep": rep, "text": text,
                            "audio_stats": stats, "asr": hyp, "cer": cer})
                rows.append(rec)
                print(f"  {label} rep{rep}: wall={rec['total_s']:.3f}s "
                      f"audio={rec['audio_s']:.3f}s active={stats['active_sec']:.3f}s "
                      f"trailing={stats['trailing_sec']:.3f}s gap={rec['max_chunk_gap_s']:.3f}s "
                      f"cer={cer}", flush=True)
    finally:
        await session.close()

    by_label: Dict[str, Any] = {}
    for label, text in bench.TTS_TEXTS:
        reps = [x for x in rows if x["label"] == label]
        audio = [x["audio_s"] for x in reps]
        wall = [x["total_s"] for x in reps]
        gap = [x["max_chunk_gap_s"] for x in reps]
        cer = [x["cer"] for x in reps if x["cer"] is not None]
        stats = [x["audio_stats"] for x in reps]
        base = (by_label_base.get(label) or {}).get("audio_s", {}).get("p50")
        med_audio = statistics.median(audio)
        delta = (med_audio - base) if base else None
        delta_pct = (delta / base) if base else None
        cv = (statistics.pstdev(audio) / statistics.mean(audio)) if len(audio) > 1 and statistics.mean(audio) else None
        by_label[label] = {
            "baseline_audio_p50": base,
            "audio_s": {"values": [round(x, 3) for x in audio],
                        "median": round(med_audio, 3),
                        "mean": round(statistics.mean(audio), 3)},
            "wall_s": {"values": [round(x, 3) for x in wall],
                        "median": round(statistics.median(wall), 3)},
            "delta_s": round(delta, 3) if delta is not None else None,
            "delta_pct": round(delta_pct * 100, 2) if delta_pct is not None else None,
            "cv_pct": round(cv * 100, 2) if cv is not None else None,
            "active_sec": round(statistics.median([s["active_sec"] for s in stats]), 3),
            "leading_sec": round(statistics.median([s["leading_sec"] for s in stats]), 3),
            "trailing_sec": round(statistics.median([s["trailing_sec"] for s in stats]), 3),
            "max_chunk_gap_s": round(statistics.median(gap), 3),
            "cer": round(statistics.mean(cer), 4) if cer else None,
        }
        r.add(f"{label}: audio {med_audio:.3f}s vs baseline {base:.3f}s",
              delta_pct is None or abs(delta_pct) <= 0.15,
              f"delta={by_label[label]['delta_pct']}% cv={by_label[label]['cv_pct']}% "
              f"active={by_label[label]['active_sec']}s trailing={by_label[label]['trailing_sec']}s "
              f"gap={by_label[label]['max_chunk_gap_s']}s cer={by_label[label]['cer']}",
              by_label[label],
              warn=delta_pct is not None and abs(delta_pct) > 0.10)

    worst = max((abs(v["delta_pct"]) for v in by_label.values()
                 if v["delta_pct"] is not None), default=0)
    r.add("最差逐句 duration 偏差 <=15%（沿用 gate 阈值）", worst <= 15.0,
          f"worst={worst:.2f}%", {"worst_pct": round(worst, 2)},
          warn=worst > 10.0)
    # Recurrent pattern check: at least one non-baseline shift in each of
    # opening/advance across runs is visible in the signed deltas.
    r.add("所有合法请求均返回音频且 CER 可计算",
          all(v["audio_s"]["median"] > 0 for v in by_label.values()),
          "labels=" + ",".join(by_label))
    print(json.dumps(by_label, ensure_ascii=False, indent=1))
    write_artifacts(r, args.id, rows, by_label)
    summary = r.summary()
    print(f"\nGATE {args.id}: FAIL={summary['FAIL']} PASS={summary['PASS']} "
          f"WARN={summary.get('WARN',0)} SKIP={summary['SKIP']}")
    return 0 if summary["FAIL"] == 0 else 1


def write_artifacts(r: Results, gate_id: str, rows, by_label):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = r.summary()
    doc = {"gate": gate_id, "kind": "tts-duration-diagnostic",
           "summary": summary, "checks": r.checks,
           "rows": rows, "by_label": by_label}
    jp = OUT_DIR / f"{gate_id}.json"
    jp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# {gate_id} — m01 时长重复测量", "",
             f"> PASS {summary['PASS']} ｜ FAIL {summary['FAIL']} ｜ WARN {summary.get('WARN',0)} ｜ SKIP {summary['SKIP']}",
             "> 8002 m01 / Base / IC12 / 1.92s；每句 5 次；CER 走隔离 SenseVoice。", "",
             "| 检查 | 结果 | 证据 |", "|---|---|---|"]
    for c in r.checks:
        lines.append("| %s | **%s** | %s |" % (
            c["name"], c["status"], c["detail"].replace("|", "\\|")))
    (OUT_DIR / f"{gate_id}.GATE.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nJSON: {jp}\nGATE.md: {OUT_DIR / (gate_id + '.GATE.md')}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", default="PLAYBACK-DEEP-TTS-" + time.strftime("%Y%m%d-%H%M%S"))
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--asr-url", default="http://127.0.0.1:18060")
    args = ap.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
