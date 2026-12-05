"""Mix the scripted meeting input with the recorded avatar track for listening.

The avatar recording starts at WebRTC session creation; the input WAV starts at
/api/host/feed. We align by the first speech onset in the avatar track (the host
opening), which happens right after feed.

Run with the LiveTalking venv:
    .venv/Scripts/python.exe tests/tools/mix_session_audio.py \
        --avatar tests/baseline/.../avatar_audio.wav \
        --input tests/fixtures/meeting_main.wav --out tests/baseline/.../session_mix.wav
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import resampy
import soundfile as sf


def first_speech_offset(mono: np.ndarray, sr: int, win: float = 0.05, threshold: float = 0.01) -> float:
    step = max(1, int(sr * win))
    for i in range(0, len(mono) - step, step):
        if float(np.sqrt(np.mean(mono[i:i + step] ** 2))) > threshold:
            return i / sr
    return 0.0


def normalize(x: np.ndarray, peak: float) -> np.ndarray:
    m = float(np.max(np.abs(x))) if len(x) else 0.0
    return x * (peak / m) if m > 0 else x


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--avatar", required=True)
    parser.add_argument("--input", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--offset", type=float, default=None,
                        help="seconds from avatar recording start to feed; default auto")
    args = parser.parse_args()

    avatar, asr = sf.read(args.avatar, dtype="float32")
    if avatar.ndim > 1:
        avatar = avatar.mean(axis=1)
    if asr != 16000:
        avatar = resampy.resample(avatar, sr_orig=asr, sr_new=16000)
        asr = 16000
    feed_input, isr = sf.read(args.input, dtype="float32")
    if feed_input.ndim > 1:
        feed_input = feed_input.mean(axis=1)
    if isr != 16000:
        feed_input = resampy.resample(feed_input, sr_orig=isr, sr_new=16000)

    offset = args.offset if args.offset is not None else first_speech_offset(avatar, asr)
    total = len(feed_input) + int(5 * 16000)
    out = np.zeros(total, dtype=np.float32)
    out[:len(feed_input)] += normalize(feed_input, 0.55)
    start = int(offset * 16000)
    seg = avatar[start:start + total]
    if len(seg) < total:
        seg = np.pad(seg, (0, total - len(seg)))
    out += normalize(seg, 0.85)
    out = np.clip(out, -1.0, 1.0)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    sf.write(args.out, out, 16000, subtype="PCM_16")
    print(f"offset={offset:.2f}s duration={len(out)/16000:.1f}s -> {args.out}")


if __name__ == "__main__":
    main()
