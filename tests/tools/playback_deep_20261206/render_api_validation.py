#!/usr/bin/env python3
"""Validate the tracked MuseTalk API's input boundary without an NPU/model.

The module imports torch/npu/avatar helpers; this script stubs only those
imports and replaces render() with a tiny frame producer.  ffmpeg, WAV
decoding, InputError classification and TemporaryDirectory cleanup are real.
"""
from __future__ import annotations

import importlib.util
import io
import math
import os
import struct
import sys
import types
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PATH = ROOT / "deploy" / "docker" / "render" / "musetalk_api.py"


def wav(sec: float) -> bytes:
    n = int(sec * 16000)
    frames = b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / 16000)))
                      for i in range(n))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(frames)
    return buf.getvalue()


def load():
    os.environ["TORCH_DEVICE_BACKEND_AUTOLOAD"] = "0"
    import torch

    class NPU:
        def set_device(self, device):
            pass

    torch.npu = NPU()
    torch.device = lambda name: name
    sys.modules["torch_npu"] = types.ModuleType("torch_npu")
    for name in ("avatars", "avatars.musetalk", "avatars.musetalk.utils",
                 "avatars.musetalk.whisper"):
        mod = types.ModuleType(name)
        mod.__path__ = []
        sys.modules[name] = mod
    u = types.ModuleType("avatars.musetalk.utils.utils")
    u.load_all_model = lambda **kw: (None, None, None)
    sys.modules[u.__name__] = u
    w = types.ModuleType("avatars.musetalk.whisper.audio2feature")
    w.Audio2Feature = lambda **kw: None
    sys.modules[w.__name__] = w
    y = types.ModuleType("avatars.musetalk.myutil")
    y.get_image_blending = lambda *a: None
    sys.modules[y.__name__] = y
    spec = importlib.util.spec_from_file_location("render_api_validation", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    import numpy as np
    mod.render = lambda wav16, start_frame=0, audio_offset_ms=0: (
        [np.zeros((64, 64, 3), dtype=np.uint8) for _ in range(2)], 0.2)
    return mod


def main() -> int:
    mod = load()
    cases = [
        ("empty", b"", {}, "InputError"),
        ("bad", b"bad", {}, "InputError"),
        ("short", wav(0.1), {}, "InputError"),
        ("offset_short", wav(0.2), {"audio_offset_ms": 40}, "InputError"),
        ("valid", wav(0.3), {}, "OK"),
        ("valid_offset", wav(0.3), {"start_frame": 25, "audio_offset_ms": 40}, "OK"),
    ]
    failed = 0
    for name, data, kw, expect in cases:
        try:
            mp4, stat = mod.make_avatar_video(data, **kw)
            ok = expect == "OK" and mp4[:8].find(b"ftyp") >= 0
            detail = f"bytes={len(mp4)} stat={stat}"
        except Exception as exc:
            ok = expect == "InputError" and isinstance(exc, mod.InputError)
            detail = f"{type(exc).__name__}: {exc}"
            if not ok and expect == "InputError":
                failed += 1
            if not ok and expect == "OK":
                failed += 1
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {detail}")
        if not ok:
            failed += 1
    leftovers = [x for x in os.listdir("/tmp") if x.startswith("musetalk-render-")]
    print(f"  [{'PASS' if not leftovers else 'FAIL'}] temp cleanup: {leftovers[:3]}")
    if leftovers:
        failed += 1
    print(f"GATE render-api-validation: FAIL={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
