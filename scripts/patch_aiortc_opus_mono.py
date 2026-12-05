"""Patch aiortc's Opus codec to mono to avoid the 2x pitch/speed bug.

Verified 2026-12-03 on aiortc 1.17.2 / PyAV: the s16 stereo AudioResampler
halves the frequency (1 kHz sine -> 500 Hz), so the avatar host sounds slow and
one octave low. Encoding and decoding mono preserves the pitch.

Idempotent. Run with the project venv:
    .venv/Scripts/python.exe scripts/patch_aiortc_opus_mono.py
"""
from __future__ import annotations

import importlib.util
import shutil
import sys
from datetime import datetime
from pathlib import Path


def main() -> int:
    spec = importlib.util.find_spec("aiortc")
    if not spec or not spec.origin:
        print("aiortc not found in this interpreter", file=sys.stderr)
        return 1
    opus_path = Path(spec.origin).parent / "codecs" / "opus.py"
    if not opus_path.exists():
        print(f"opus.py not found: {opus_path}", file=sys.stderr)
        return 1

    text = opus_path.read_text(encoding="utf-8")
    dec_start = text.find("class OpusDecoder")
    enc_start = text.find("class OpusEncoder")
    if dec_start < 0 or enc_start < 0:
        print("unexpected aiortc opus.py layout", file=sys.stderr)
        return 1

    decoder = text[dec_start:enc_start]
    encoder = text[enc_start:]
    changed = False

    if 'self.codec.layout = "stereo"' in decoder:
        decoder = decoder.replace('self.codec.layout = "stereo"', 'self.codec.layout = "mono"', 1)
        changed = True
    if 'self.codec.layout = "stereo"' in encoder:
        encoder = encoder.replace('self.codec.layout = "stereo"', 'self.codec.layout = "mono"', 1)
        changed = True
    if 'layout="stereo"' in encoder:
        encoder = encoder.replace('layout="stereo"', 'layout="mono"', 1)
        changed = True

    if not changed:
        print("already patched (mono encoder/decoder); nothing to do")
        return 0

    backup = opus_path.with_suffix(opus_path.suffix + f".bak-audio-{datetime.now():%Y%m%d}")
    if not backup.exists():
        shutil.copy2(opus_path, backup)
        print(f"backup -> {backup}")
    new_text = text[:dec_start] + decoder + encoder
    opus_path.write_text(new_text, encoding="utf-8")
    print(f"patched mono Opus codec -> {opus_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
