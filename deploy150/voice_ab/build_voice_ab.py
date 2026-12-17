#!/usr/bin/env python3
"""Build the /voice_ab.html sample set for any two TTS voices.

Run with the app venv:
  /root/kunyu-app/venv/bin/python deploy150/voice_ab/build_voice_ab.py \
      --voice-a zh_female_ref1 --voice-b my_clone

The output defaults to /root/kunyu-app/data/voice_ab (runtime data, excluded
from git/sync). Refresh /voice_ab.html after it finishes.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
import wave

import requests
import yaml

SENTENCES = [
    ("opening", "开场", "各位好，我是本次会议的 AI 主持小泰。今天有3项议程：项目进展、联调风险、行动确认。现在开始第一项：项目进展，预计1分钟。"),
    ("advance", "议程推进", "项目进展先到这里。接下来进入第2项：联调风险，预计1分钟。"),
    ("prompt", "追问补充", "谢谢。关于项目进展，哪位还有补充？"),
    ("answer", "回答引用", "联调验收定在周三，张伟负责权限和审计，李娜负责验收记录。"),
    ("time_check", "时间提醒", "本项刚开始，预计需要1分钟。"),
    ("closing", "收尾", "今天的会议到这里，我是小泰，已经把结论和待办整理到纪要里。散会。"),
]


def synth(server: str, voice: str, text: str, fmt: str, speed: float, language: str) -> bytes:
    body = {
        "input": text,
        "voice": voice,
        "response_format": fmt,
        "speed": speed,
        "language": language,
        "task_type": "Base",
    }
    resp = requests.post(f"{server.rstrip('/')}/v1/audio/speech", json=body, timeout=120)
    if resp.status_code != 200:
        raise RuntimeError(f"{voice}: HTTP {resp.status_code}: {resp.text[:300]}")
    if len(resp.content) < 1000:
        raise RuntimeError(f"{voice}: suspiciously small audio ({len(resp.content)} bytes)")
    return resp.content


def duration(path: str) -> float | None:
    try:
        with wave.open(path, "rb") as w:
            return round(w.getnframes() / w.getframerate(), 2)
    except Exception:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Build A/B voice samples")
    parser.add_argument("--server", default="http://127.0.0.1:8002")
    parser.add_argument("--out", default="/root/kunyu-app/data/voice_ab")
    parser.add_argument("--config", default="/root/kunyu-app/config.yaml")
    parser.add_argument("--voice-a", default=None,
                        help="默认读取 config.yaml 的 REF_FILE（当前生产默认音色）")
    parser.add_argument("--voice-b", default="zh_meet_m02")
    parser.add_argument("--format", default="wav", choices=["wav", "mp3", "flac", "opus"])
    parser.add_argument("--language", default="Chinese")
    parser.add_argument("--speed", type=float, default=1.0)
    args = parser.parse_args()

    if not args.voice_a:
        try:
            with open(args.config, encoding="utf-8") as f:
                args.voice_a = (yaml.safe_load(f) or {}).get("REF_FILE") or "zh_meet_f03"
        except Exception:
            args.voice_a = "zh_meet_f03"

    voices = {"A": args.voice_a, "B": args.voice_b}
    os.makedirs(args.out, exist_ok=True)
    sentences = []
    used_files = set()
    for sid, label, text in SENTENCES:
        files = {}
        durations = {}
        for side, voice in voices.items():
            content = synth(args.server, voice, text, args.format, args.speed, args.language)
            name = f"{sid}_{side}.{args.format}"
            path = os.path.join(args.out, name)
            with open(path, "wb") as f:
                f.write(content)
            files[side] = name
            durations[side] = duration(path)
            used_files.add(name)
            print(f"{sid} {side} {voice} {durations[side]}s {len(content)} bytes", flush=True)
        sentences.append({
            "id": sid, "label": label, "text": text,
            "files": files, "durations": durations,
        })

    # Drop stale samples from a previous voice pair only after all new files exist.
    for old in glob.glob(os.path.join(args.out, "*.wav")) + glob.glob(os.path.join(args.out, "*.mp3")):
        if os.path.basename(old) not in used_files:
            try:
                os.remove(old)
            except OSError:
                pass

    manifest = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
        "config": {"format": args.format, "speed": args.speed,
                   "language": args.language, "task_type": "Base"},
        "voices": voices,
        "sentences": sentences,
    }
    final = os.path.join(args.out, "manifest.json")
    tmp = final + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    os.replace(tmp, final)
    print(f"manifest: {final}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
