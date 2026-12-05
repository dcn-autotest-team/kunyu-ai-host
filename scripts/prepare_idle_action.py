#!/usr/bin/env python3
"""把一段动作视频转成 remote_m150 空闲动作帧序列。

remote_m150 的空闲动作只使用图片帧（不播放动作音频），要求：
- 分辨率与数字人输出一致（a36 为 1280x698）
- 25 fps
- 文件名是纯数字（0.jpg / 0000.jpg ...），后端按文件名整数排序
- 帧数建议 2–3 秒（50–75 帧），循环时首尾会往返播放

用法：
  python3 scripts/prepare_idle_action.py wave.mp4 --out data/actions/wave/frames \
      --name 挥手 --audiotype 2

  # 裁剪 1.0s 起、2.4s 长
  python3 scripts/prepare_idle_action.py wave.mp4 --out ... --start 1.0 --duration 2.4

输出末尾会打印可直接放进 customvideo_config JSON 的条目。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_SIZE = "1280:698"
DEFAULT_FPS = 25


def parse_size(value: str) -> str:
    value = value.lower().replace("×", "x")
    if ":" in value:
        w, h = value.split(":", 1)
    elif "x" in value:
        w, h = value.split("x", 1)
    else:
        raise argparse.ArgumentTypeError("size must be WxH or W:H")
    if not w.isdigit() or not h.isdigit() or int(w) <= 0 or int(h) <= 0:
        raise argparse.ArgumentTypeError("size must be positive integers")
    return f"{int(w)}:{int(h)}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", help="source video (mp4/mov/...)")
    parser.add_argument("--out", required=True, help="output frame directory")
    parser.add_argument("--name", default="", help="action label shown in the UI")
    parser.add_argument("--audiotype", type=int, default=2,
                        help="action index (>1), must be unique in customvideo_config")
    parser.add_argument("--size", type=parse_size, default=DEFAULT_SIZE,
                        help="output size (default 1280:698 for a36)")
    parser.add_argument("--fps", type=int, default=DEFAULT_FPS,
                        help="output fps (backend plays at 25)")
    parser.add_argument("--start", type=float, default=0.0, help="start seconds")
    parser.add_argument("--duration", type=float, default=0.0,
                        help="duration seconds (0 = to the end)")
    parser.add_argument("--quality", type=int, default=2,
                        help="ffmpeg -q:v (2 is high quality)")
    parser.add_argument("--fit", choices=("pad", "crop"), default="pad",
                        help="fit 16:9 input: pad=black bars, crop=center-crop to 1280x698")
    parser.add_argument("--clean", action="store_true",
                        help="delete existing jpg/png frames in --out first")
    args = parser.parse_args()

    if not shutil.which("ffmpeg"):
        print("ffmpeg not found; install it first", file=sys.stderr)
        return 2
    src = Path(args.video)
    if not src.is_file():
        print(f"video not found: {src}", file=sys.stderr)
        return 2
    if args.fps != DEFAULT_FPS:
        print(f"warning: backend plays at 25 fps, got --fps {args.fps}", file=sys.stderr)
    if args.audiotype <= 1:
        print("--audiotype must be > 1 (0/1 are reserved)", file=sys.stderr)
        return 2

    out = Path(args.out)
    if out.exists():
        existing = list(out.glob("*.jpg")) + list(out.glob("*.png"))
        if existing and not args.clean:
            print(f"{out} already has {len(existing)} frames; use --clean or another --out",
                  file=sys.stderr)
            return 2
        if args.clean:
            for item in existing:
                item.unlink()
    out.mkdir(parents=True, exist_ok=True)

    if args.fit == "crop":
        vf = (f"fps={args.fps},"
              f"scale={args.size}:force_original_aspect_ratio=increase,"
              f"crop={args.size}")
    else:
        vf = (f"fps={args.fps},"
              f"scale={args.size}:force_original_aspect_ratio=decrease,"
              f"pad={args.size}:(ow-iw)/2:(oh-ih)/2:color=black")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if args.start > 0:
        cmd += ["-ss", str(args.start)]
    if args.duration > 0:
        cmd += ["-t", str(args.duration)]
    cmd += ["-i", str(src), "-vf", vf, "-start_number", "0",
            "-q:v", str(args.quality), str(out / "%04d.jpg")]
    print("running:", " ".join(cmd))
    result = subprocess.run(cmd)
    if result.returncode != 0:
        return result.returncode

    frames = sorted(out.glob("*.jpg"), key=lambda p: int(p.stem))
    if not frames:
        print("no frames produced", file=sys.stderr)
        return 1
    print(f"frames: {len(frames)} · {args.fps}fps · {args.size} · {frames[0].name}..{frames[-1].name}")
    entry = {
        "audiotype": args.audiotype,
        "name": args.name or f"动作 {args.audiotype}",
        "imgpath": str(out.resolve()),
    }
    print(json.dumps(entry, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
