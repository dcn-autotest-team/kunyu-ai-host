#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""鲲语 TTS 端到端性能标尺（Qwen3-TTS / vLLM-Omni，150 aarch64）。

一次请求的完整时间线：
    submit -> HTTP 响应头 -> 每块到达时刻(+累计音频秒) -> 结束 -> WAV 解析

口径（与 tests/baseline/*/tts.json 一致，另加视频渲染可选）：
  ttfb_s       首响应字节
  first_audio_s 首音频块（同 ttfb，流式下每块都带 PCM）
  total_s      整段收集完成
  audio_s      WAV 实际时长
  rtf          total_s / audio_s          （越小越好，目标 <=1.0）
  speed        生成倍率 = audio_s / total_s（越大越好，目标 >=1x）
  supply       audio_s / total_s（同 speed，工程口径）
  max_gap_s    相邻块最大空档

设计约束：
  - 只读生产（默认 127.0.0.1:8002 OpenAi /v1/audio/speech）：不重启、不改配置。
  - 会议进行中（8010 /api/host/status running=true）直接退出码 2，除非 --allow-running。
  - 每轮请求串行发起，可 --reps 重复；输出 JSON 便于前后对比。

用法：
  venv/bin/python -I optimization/tts_perf/bench_tts_e2e.py \
      --voice zh_xt_f_doubao --text-file /tmp/line.txt \
      --reps 5 --stream --iccf 12 --out optimization/tts_perf/out/base.json
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
import wave
import re
from pathlib import Path

import requests

STATUS_URL = os.getenv("KUNYU_STATUS_URL", "https://127.0.0.1:8010/api/host/status")

#: 台词梯度：10 / 30 / 50 / 100 / 200 / 400 字左右
TEXTS = {
    "t10": "下面我们开始第一项。",
    "t30": "接下来进入第二项：联调风险，请各位把风险和依赖直接说出来。",
    "t50": (
        "本季度经营情况整体符合预期，重点项目推进基本按期。"
        "接下来请各业务部门依次汇报工作成果和下一阶段的计划。"
    ),
    "t100": (
        "各位领导、各位同事，大家上午好。欢迎参加今天的季度经营分析会议。"
        "本次会议将围绕公司整体经营情况、重点项目推进进度、各业务部门的工作成果"
        "以及下一阶段的发展规划展开讨论。"
    ),
    "t200": (
        "各位领导、各位同事，大家上午好。欢迎参加今天的季度经营分析会议。"
        "本次会议将围绕公司整体经营情况、重点项目推进进度、各业务部门的工作成果"
        "以及下一阶段的发展规划展开讨论。希望大家充分交流、积极发言，共同推动各项工作落地。"
        "下面，让我们正式开始今天的会议。"
        "首先由财务部门汇报前三季度的收入、成本和现金流情况，"
        "然后由各业务线介绍重点项目的里程碑完成度、存在的风险以及需要的资源支持，"
        "最后由人力部门说明下一阶段的组织与招聘安排。"
        "会议预计用时一个半小时，中间安排一次茶歇，请各位提前安排好时间。"
    ),
    "t400": (
        "各位领导、各位同事，大家上午好。欢迎参加今天的季度经营分析会议。"
        "本次会议将围绕公司整体经营情况、重点项目推进进度、各业务部门的工作成果"
        "以及下一阶段的发展规划展开讨论。希望大家充分交流、积极发言，共同推动各项工作落地。"
        "下面，让我们正式开始今天的会议。"
        "首先由财务部门汇报前三季度的收入、成本和现金流情况，"
        "然后由各业务线介绍重点项目的里程碑完成度、存在的风险以及需要的资源支持，"
        "最后由人力部门说明下一阶段的组织与招聘安排。"
        "关于重点项目，请各位主讲人重点说明三件事：一是当前进度与计划的偏差，"
        "二是偏差的原因和已经采取的纠正措施，三是需要公司层面协调解决的资源与决策事项。"
        "关于联调验收，请技术负责人说明接口联通的完成比例、遗留缺陷的严重等级分布，"
        "以及灰度发布的时间窗口。关于客户交付，请销售负责人说明已签约项目的交付风险，"
        "以及第四季度的回款计划和预测依据。关于组织保障，请人力负责人说明关键岗位的招聘进度"
        "和核心人员的保留措施。会议最后会留出二十分钟的自由讨论时间，"
        "请各位把最重要的一条建议讲清楚，会务组会把结论和待办整理到会议纪要里。"
        "现在，我们进入第一项议程。"
    ),
}


def live_guard(url: str, allow_running: bool) -> dict:
    try:
        r = requests.get(url, timeout=5, verify=not url.startswith("https"))
        data = (r.json() or {}).get("data") or {}
        running = bool(data.get("running"))
        state = (data.get("brain") or {}).get("state")
        if running and not allow_running:
            print(f"refuse: meeting live (running={running} state={state})", file=sys.stderr)
            raise SystemExit(2)
        return {"running": running, "state": state}
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        if allow_running:
            return {"running": None, "error": str(exc)}
        print(f"refuse: cannot verify idle ({exc})", file=sys.stderr)
        raise SystemExit(2)


def wav_duration(raw: bytes) -> tuple[float, int, int]:
    """返回 (时长秒, 采样率, 声道)。

    流式 WAV 的头里 data 长度常是 0xFFFFFFFF（未知），此时按实际负载字节数算，
    不能用 getnframes()（会得到 8 万秒的假值）。
    """
    try:
        with wave.open(io.BytesIO(raw), "rb") as w:
            rate = w.getframerate()
            ch = w.getnchannels()
            width = w.getsampwidth()
            declared = w.getnframes()
            payload = len(raw) - 44
    except Exception:  # noqa: BLE001
        return 0.0, 0, 0
    if not rate or not ch or not width:
        return 0.0, 0, 0
    duration = declared / float(rate)
    if declared >= 0xFFFF0000 or duration > 36000 or payload > 0 and abs(declared - payload / (ch * width)) > 16:
        duration = max(0.0, payload / float(ch * width * rate))
    return duration, rate, ch


def one_call(text: str, base_url: str, voice: str, stream: bool, iccf: int,
             language: str, task_type: str, timeout: float,
             save_wav: str | None = None) -> dict:
    body = {
        "input": text,
        "voice": voice,
        "response_format": "wav",
        "speed": 1.0,
        "language": language,
        "task_type": task_type,
        "stream": stream,
    }
    if stream:
        body["stream_format"] = "audio"
    if iccf and iccf > 0:
        body["initial_codec_chunk_frames"] = iccf
    url = f"{base_url.rstrip('/')}/v1/audio/speech"

    t0 = time.perf_counter()
    chunks: list[tuple[float, int]] = []
    raw = bytearray()
    with requests.post(url, json=body, stream=True, timeout=(CONNECT_TIMEOUT, timeout)) as r:
        r.raise_for_status()
        t_head = time.perf_counter()
        first_byte = None
        for chunk in r.iter_content(chunk_size=None):
            if not chunk:
                continue
            now = time.perf_counter()
            if first_byte is None:
                first_byte = now
            chunks.append((now - t0, len(chunk)))
            raw.extend(chunk)
    t_end = time.perf_counter()

    audio_s, rate, ch = wav_duration(bytes(raw))
    gaps = [chunks[i][0] - chunks[i - 1][0] for i in range(1, len(chunks))]
    total = t_end - t0
    if save_wav and raw:
        Path(save_wav).parent.mkdir(parents=True, exist_ok=True)
        Path(save_wav).write_bytes(bytes(raw))
    return {
        "voice": voice,
        "chars": len(text),
        "stream": stream,
        "iccf": iccf,
        "http_head_s": round(t_head - t0, 4),
        "ttfb_s": round(first_byte - t0, 4) if first_byte else None,
        "first_audio_s": round(first_byte - t0, 4) if first_byte else None,
        "total_s": round(total, 4),
        "audio_s": round(audio_s, 3),
        "rtf": round(total / audio_s, 4) if audio_s else None,
        "speed": round(audio_s / total, 4) if total else None,
        "chunks": len(chunks),
        "bytes": len(raw),
        "rate": rate,
        "channels": ch,
        "max_gap_s": round(max(gaps), 4) if gaps else None,
        "chunk_times": [round(c[0], 3) for c in chunks][:64],
    }


def pct(values: list[float], q: float) -> float | None:
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    k = min(len(vals) - 1, max(0, int(round(q * (len(vals) - 1)))))
    return vals[k]


def split_sentences(text: str) -> list[str]:
    """按自然停顿（。！？；）切句并保留标点；<8 字的碎片并入下一句，避免碎请求。"""
    parts = [p.strip() for p in re.findall(r"[^。！？；!?;]+[。！？；!?;]?", text) if p.strip()]
    merged: list[str] = []
    for p in parts:
        if merged and len(merged[-1]) < 8:
            merged[-1] += p
        else:
            merged.append(p)
    return merged or [text]


def concat_wavs(paths: list[str]) -> str:
    """按原句顺序拼接 PCM（要求同采样率/声道/位宽），返回拼接后的文件路径。"""
    if not paths:
        return ""
    params = None
    frames = []
    for p in paths:
        with wave.open(p, "rb") as w:
            params = params or w.getparams()
            frames.append(w.readframes(w.getnframes()))
    out = str(Path(paths[0]).with_name("concat.wav"))
    with wave.open(out, "wb") as w:
        w.setnchannels(params.nchannels)
        w.setsampwidth(params.sampwidth)
        w.setframerate(params.framerate)
        w.writeframes(b"".join(frames))
    return out


def run_split_parallel(text: str, base_url: str, voice: str, stream: bool, iccf: int,
                       language: str, task_type: str, timeout: float, workers: int,
                       save_dir: str = "") -> dict:
    """分句并行（方案 C/D）：N 路并发提交，记录总墙钟后按原句顺序拼回。"""
    from concurrent.futures import ThreadPoolExecutor

    parts = split_sentences(text)
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = [pool.submit(one_call, p, base_url, voice, stream, iccf, language,
                            task_type, timeout,
                            os.path.join(save_dir, f"part{i}.wav") if save_dir else None)
                for i, p in enumerate(parts)]
        rows = [f.result() for f in futs]
    wall = time.perf_counter() - t0
    concat = concat_wavs([os.path.join(save_dir, f"part{i}.wav")
                          for i in range(len(parts))]) if save_dir else ""
    return {"workers": workers, "parts": [len(p) for p in parts],
            "wall_s": round(wall, 3),
            "sum_audio_s": round(sum(r["audio_s"] for r in rows), 3),
            "aggregate_speed": round(sum(r["audio_s"] for r in rows) / wall, 3) if wall else None,
            "ttfb_s": [r["ttfb_s"] for r in rows],
            "per_req_total_s": [r["total_s"] for r in rows],
            "concat_wav": concat, "rows": rows}
def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8002")
    ap.add_argument("--voice", default="zh_xt_f_doubao")
    ap.add_argument("--text", default="")
    ap.add_argument("--text-file", default="")
    ap.add_argument("--text-id", default="", help="用内置文本集 t10/t30/t50/t100/t200/t400")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--iccf", type=int, default=12)
    ap.add_argument("--stream", dest="stream", action="store_true", default=True)
    ap.add_argument("--no-stream", dest="stream", action="store_false")
    ap.add_argument("--language", default="Chinese")
    ap.add_argument("--task-type", default="Base")
    ap.add_argument("--timeout", type=float, default=600.0)
    ap.add_argument("--out", default="")
    ap.add_argument("--save-dir", default="")
    ap.add_argument("--allow-running", action="store_true")
    ap.add_argument("--warmup", type=int, default=1)
    ap.add_argument("--split-parallel", type=int, default=0,
                    help="分句 N 路并行（0=整段单请求）；>0 时忽略 reps，只跑分句模式")
    args = ap.parse_args(argv)

    guard = live_guard(STATUS_URL, args.allow_running)

    if args.text_id:
        text = TEXTS[args.text_id]
        label = args.text_id
    elif args.text_file:
        text = Path(args.text_file).read_text("utf-8").strip()
        label = Path(args.text_file).stem
    else:
        text = args.text.strip()
        label = "custom"
    if not text:
        raise SystemExit("need --text / --text-file / --text-id")

    for _ in range(max(0, args.warmup)):
        one_call("预热一下。", args.base_url, args.voice, args.stream, args.iccf,
                 args.language, args.task_type, args.timeout)

    if args.split_parallel > 0:
        split_rows = []
        for i in range(max(1, args.reps)):
            res = run_split_parallel(text, args.base_url, args.voice, args.stream, args.iccf,
                                     args.language, args.task_type, args.timeout,
                                     args.split_parallel, args.save_dir)
            res["rep"] = i
            split_rows.append(res)
            print(json.dumps({k: v for k, v in res.items() if k != "rows"},
                             ensure_ascii=False), flush=True)
        out = {"label": label, "chars": len(text), "voice": args.voice,
               "split_parallel": args.split_parallel, "base_url": args.base_url,
               "guard": guard, "split_rows": split_rows}
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
        return 0

    rows = []
    for i in range(args.reps):
        wav = os.path.join(args.save_dir, f"{label}_{args.voice}_{i}.wav") if args.save_dir else None
        row = one_call(text, args.base_url, args.voice, args.stream, args.iccf,
                       args.language, args.task_type, args.timeout, wav)
        row["rep"] = i
        row["label"] = label
        rows.append(row)
        print(json.dumps({k: v for k, v in row.items() if k != "chunk_times"},
                         ensure_ascii=False), flush=True)

    agg = {}
    for key in ("ttfb_s", "first_audio_s", "total_s", "audio_s", "rtf", "speed", "max_gap_s"):
        vals = [r[key] for r in rows if r.get(key) is not None]
        if vals:
            agg[key] = {
                "n": len(vals),
                "mean": round(sum(vals) / len(vals), 3),
                "p50": round(pct(vals, 0.5), 3),
                "p90": round(pct(vals, 0.9), 3),
                "min": round(min(vals), 3),
                "max": round(max(vals), 3),
            }
    out = {"label": label, "chars": len(text), "voice": args.voice, "stream": args.stream,
           "iccf": args.iccf, "base_url": args.base_url, "guard": guard,
           "aggregate": agg, "per_call": rows}
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps({"aggregate": agg}, ensure_ascii=False, indent=2))
    return 0


CONNECT_TIMEOUT = 5.0

if __name__ == "__main__":
    raise SystemExit(main())
