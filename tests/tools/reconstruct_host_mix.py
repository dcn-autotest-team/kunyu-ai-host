"""Rebuild a listenable baseline mix from host_log timestamps.

The raw WebRTC recording before 2026-12-03 was pitch-halved by an aiortc
Opus stereo-resampler bug. This tool re-synthesizes each host line with the
same KUNTAI 1.0 voice, places it at the logged wall-clock offset, and mixes it
with the meeting input. It is a listening artifact; timing evidence stays in
result.json.

Run with the LiveTalking venv (needs requests/resampy/soundfile):
    .venv/Scripts/python.exe tests/tools/reconstruct_host_mix.py \
        --result tests/baseline/2026-12-03_before_real/result.json \
        --input tests/fixtures/meeting_real_short.wav --out .../session_mix_rebuilt.wav
"""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path

import numpy as np
import requests
import resampy
import soundfile as sf

TTS_URL = "http://127.0.0.1:18802/tts/wav"
SR = 16000


def synth(text: str) -> np.ndarray:
    r = requests.post(TTS_URL, json={"text": text, "speed": 1.0, "sid": 0}, timeout=60)
    r.raise_for_status()
    data, sr = sf.read(io.BytesIO(r.content), dtype="float32")
    if data.ndim > 1:
        data = data[:, 0]
    if sr != SR:
        data = resampy.resample(data, sr_orig=sr, sr_new=SR)
    return data


def normalize(x: np.ndarray, peak: float) -> np.ndarray:
    m = float(np.max(np.abs(x))) if len(x) else 0.0
    return x * (peak / m) if m > 0 else x


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", required=True)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--lead", type=float, default=1.5,
                    help="TTS onset after the /human log timestamp")
    args = ap.parse_args()

    bundle = json.loads(Path(args.result).read_text(encoding="utf-8"))
    host = (bundle.get("final_status") or {}).get("brain", {}).get("host_log") or []
    if not host:
        raise SystemExit("no host_log")
    t0 = host[0]["t"]
    meeting, msr = sf.read(args.input, dtype="float32")
    if meeting.ndim > 1:
        meeting = meeting.mean(axis=1)
    if msr != SR:
        meeting = resampy.resample(meeting, sr_orig=msr, sr_new=SR)
    total = len(meeting) + int(4 * SR)
    out = np.zeros(total, dtype=np.float32)
    out[:len(meeting)] += normalize(meeting, 0.55)
    placed = []
    for item in host:
        clip = synth(item["text"])
        at = int((item["t"] - t0 + args.lead) * SR)
        end = at + len(clip)
        if end > total:
            out = np.concatenate([out, np.zeros(end - total, dtype=np.float32)])
            total = end
        out[at:end] += normalize(clip, 0.86)
        placed.append({"kind": item.get("kind"), "at": round(at / SR, 2),
                       "dur": round(len(clip) / SR, 2), "text": item["text"][:60]})
    out = np.clip(out, -1.0, 1.0)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    sf.write(args.out, out, SR, subtype="PCM_16")
    print(json.dumps(placed, ensure_ascii=False, indent=2))
    print("duration", round(len(out) / SR, 2), "->", args.out)


if __name__ == "__main__":
    main()
