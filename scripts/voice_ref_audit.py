#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""音色参考音频体检：找出会把 TTS 拖慢几倍的「长参考 ICL」音色。

背景（2026-12-23 实测，150 卡2 Qwen3-TTS-12Hz-1.7B-Base / vllm-omni v0.20.0）：

* 上传音色时**带 ``ref_text``** → 走 in-context（ICL）克隆，prompt = 参考音频的
  codec 帧（12.5 帧/秒）+ 文本；**每帧解码成本随 prompt 长度线性上升**。
* 上传时不带 ``ref_text`` → 走 x-vector（只用 2048 维 speaker embedding），
  prompt 只有文本，实测整段 RTF 0.63、首包 0.74s。
* 同一说话人、同一段参考音频，28.6s ICL 的整段 RTF 2.54（首包 4.9s），
  x-vector 只要 0.63（首包 0.74s）——差 4 倍，音色相似度 0.897 vs 0.884、CER 均为 0。

本脚本只读 ``/v1/audio/voices``（不写、不重启任何服务），按参考音频体积估算
时长并给出模式/风险判定，供上线前与换音色后核查：

  python3 scripts/voice_ref_audit.py                       # 默认查 8004 代理
  python3 scripts/voice_ref_audit.py --url http://127.0.0.1:8002 --json

退出码：0 无风险项；1 存在 SLOW 项（仅提示，不阻断）。
只用标准库，可直接在 150 上跑（``python3`` 即可）。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request

#: 24kHz / 16bit / mono WAV 的字节率；上传的参考音频实测都是这个格式。
DEFAULT_BYTES_PER_SEC = 24000 * 2
#: ICL 参考音频超过这个秒数就判为 SLOW（实测 6.0s→RTF 0.90、28.6s→RTF 2.54）。
DEFAULT_MAX_ICL_SEC = 6.0


def estimate_seconds(file_size: int, bytes_per_sec: int = DEFAULT_BYTES_PER_SEC) -> float:
    if not file_size or file_size <= 44 or bytes_per_sec <= 0:
        return 0.0
    return round((file_size - 44) / float(bytes_per_sec), 2)


def audit_voices(voices: list[dict], *, max_icl_sec: float = DEFAULT_MAX_ICL_SEC,
                 bytes_per_sec: int = DEFAULT_BYTES_PER_SEC) -> list[dict]:
    """``voices`` 来自 ``/v1/audio/voices`` 的 ``uploaded_voices`` 列表。"""
    rows = []
    for v in voices or []:
        name = str(v.get("name") or "")
        if not name:
            continue
        sec = estimate_seconds(int(v.get("file_size") or 0), bytes_per_sec)
        icl = bool(str(v.get("ref_text") or "").strip())
        mode = "icl" if icl else "xvec"
        if icl and sec > max_icl_sec:
            verdict = "SLOW"
            note = (f"ICL 参考 {sec:.1f}s > {max_icl_sec:.0f}s：prompt 约 {sec * 12.5:.0f} 帧 codec，"
                    "整段 RTF 会到 2-3x；改 x-vector（不带 ref_text 重新注册）或换短参考")
        elif icl and sec > max_icl_sec * 0.75:
            verdict = "WARN"
            note = f"ICL 参考 {sec:.1f}s 偏长（建议 ≤{max_icl_sec:.0f}s）"
        else:
            verdict = "OK"
            note = "x-vector（无参考 codec 前缀）" if not icl else "ICL 参考长度正常"
        rows.append({"name": name, "mode": mode, "ref_sec": sec,
                     "file_size": int(v.get("file_size") or 0),
                     "ref_chars": len(str(v.get("ref_text") or "")),
                     "verdict": verdict, "note": note})
    rows.sort(key=lambda r: ({"SLOW": 0, "WARN": 1, "OK": 2}[r["verdict"]], -r["ref_sec"]))
    return rows


def fetch_voices(url: str, timeout: float = 8.0) -> list[dict]:
    with urllib.request.urlopen(url.rstrip("/") + "/v1/audio/voices", timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data.get("uploaded_voices") or []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8004")
    ap.add_argument("--max-icl-sec", type=float, default=DEFAULT_MAX_ICL_SEC)
    ap.add_argument("--bytes-per-sec", type=int, default=DEFAULT_BYTES_PER_SEC)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        voices = fetch_voices(args.url)
    except Exception as exc:  # noqa: BLE001
        print(f"cannot read {args.url}/v1/audio/voices: {exc}", file=sys.stderr)
        return 2
    rows = audit_voices(voices, max_icl_sec=args.max_icl_sec, bytes_per_sec=args.bytes_per_sec)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        print(f"{'音色':<24}{'模式':<6}{'参考秒':>8}  {'判定':<6}说明")
        for r in rows:
            print(f"{r['name']:<24}{r['mode']:<6}{r['ref_sec']:>8.2f}  {r['verdict']:<6}{r['note']}")
    slow = sum(1 for r in rows if r["verdict"] == "SLOW")
    print(f"\n合计 {len(rows)} 个音色，SLOW {slow} 个", file=sys.stderr)
    return 1 if slow else 0


if __name__ == "__main__":
    raise SystemExit(main())
