"""Generate scripted Chinese meeting audio for host-flow regression tests.

The clips are synthetic (edge-tts), so they validate the control flow only:
opening / answer / silence prompt / agenda advance / close / minutes.
Do not use them to rank ASR models or quote CER numbers.

Run with the LiveTalking venv (needs edge-tts + soundfile + ffmpeg):
    .venv/Scripts/python.exe tests/fixtures/make_meeting_audio.py
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import tempfile
from pathlib import Path

import edge_tts
import numpy as np
import soundfile as sf

SR = 16000
HERE = Path(__file__).resolve().parent
VOICES = {
    "张伟": "zh-CN-YunxiNeural",
    "李娜": "zh-CN-XiaoxiaoNeural",
    "王强": "zh-CN-YunjianNeural",
}

# (speaker, text, gap_after_seconds, expectation)
MAIN = [
    ("张伟", "好，我们开始吧，先同步一下项目进展。", 1.0, "普通发言，不应触发主持"),
    ("李娜", "后端接口这周完成了百分之八十，剩下的主要是权限和审计。", 1.0, "普通发言，不应触发主持"),
    ("王强", "鲲语，目前最大的风险你怎么看？", 30.0, "点名+问句：应回答；随后单纯停顿不触发串场"),
    ("张伟", "风险这块我补充一点，主要是联调排期。", 4.0, "普通发言，不应触发主持"),
    ("王强", "下一项吧。", 15.0, "口令：应推进到第 2 项"),
    ("李娜", "下一步排期定在周三可以吗？", 4.0, "未点名问句：不应回答"),
    ("张伟", "好，散会吧。", 16.0, "口令：应收尾并写纪要"),
]
LEAD_SILENCE = 20.0

BARGE = [
    ("张伟", "鲲语，请你先介绍一下今天的议程。", 5.0, "点名+问句：应回答"),
    ("李娜", "嗯，对。", 3.0, "附和：不应打断主持"),
    ("王强", "停一下，我先说个事。", 14.0, "明确叫停：应停止播报"),
    ("张伟", "好，那散会吧。", 14.0, "口令：应收尾并写纪要"),
]
BARGE_LEAD_SILENCE = 20.0

SOFT_BARGE = [
    ("张伟", "鲲语，请你先介绍一下今天的议程。", 2.0, "点名+问句：应回答"),
    ("李娜", "嗯，对。", 1.5, "附和：不应打断主持"),
    ("王强", "我先补充一个风险点，联调排期可能来不及。", 14.0, "实质插话、无叫停词：主持应让出话权"),
    ("张伟", "好，那散会吧。", 14.0, "口令：应收尾并写纪要"),
]
SOFT_BARGE_LEAD_SILENCE = 20.0


async def synth_line(text: str, voice: str, out_mp3: Path, out_wav: Path) -> None:
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(str(out_mp3))
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(out_mp3), "-ar", str(SR), "-ac", "1",
         "-c:a", "pcm_s16le", str(out_wav)],
        check=True,
    )


def build(scenario: str, lines: list, lead: float, tmp: Path) -> dict:
    audio = np.zeros(int(lead * SR), dtype=np.float32)
    segments = []
    cursor = lead
    for idx, (speaker, text, gap, expect) in enumerate(lines):
        mp3 = tmp / f"{scenario}_{idx}.mp3"
        wav = tmp / f"{scenario}_{idx}.wav"
        asyncio.run(synth_line(text, VOICES[speaker], mp3, wav))
        clip, _ = sf.read(str(wav), dtype="float32")
        start = cursor
        end = start + len(clip) / SR
        segments.append({
            "index": idx, "speaker": speaker, "text": text,
            "start": round(start, 2), "end": round(end, 2),
            "gap_after": gap, "expect": expect,
        })
        pad = np.zeros(int(clip.shape[0]), dtype=np.float32)  # keep length exact
        # append clip at the end of the current timeline
        audio = np.concatenate([audio, clip, np.zeros(int(gap * SR), dtype=np.float32)])
        del pad
        cursor = end + gap
    out = HERE / f"{scenario}.wav"
    sf.write(str(out), audio, SR, subtype="PCM_16")
    manifest = {
        "scenario": scenario,
        "note": "synthetic edge-tts meeting audio; behavior regression only, not ASR quality evaluation",
        "sample_rate": SR,
        "lead_silence": lead,
        "duration": round(len(audio) / SR, 2),
        "segments": segments,
    }
    (HERE / f"{scenario}.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{out.name}: {manifest['duration']}s, {len(segments)} utterances")
    return manifest


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="kunyu_tts_") as td:
        tmp = Path(td)
        build("meeting_main", MAIN, LEAD_SILENCE, tmp)
        build("meeting_barge", BARGE, BARGE_LEAD_SILENCE, tmp)
        build("meeting_barge_soft", SOFT_BARGE, SOFT_BARGE_LEAD_SILENCE, tmp)


if __name__ == "__main__":
    main()
