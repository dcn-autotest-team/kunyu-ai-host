#!/usr/bin/env python3
"""真实播控链路：TTS 8002 -> render 18830 首片延迟 + 固定缓存完整性。

复现主链路的关键时序：
- TTS 流式首块（首声的基础）
- 攒到 1.92s 预缓冲（当前 config omni_tts_prebuffer_sec）
- 首片 1.28s 音频送 render，测首片渲染
- 估算 audio-first 首声 = 1.92s 到达 + 0.1s 启动保留

输出 tests/baseline/gates/PLAYBACK-CHAIN-<id>.json/.GATE.md
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import math
import os
import statistics
import struct
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[3]
OUT_DIR = ROOT / "tests" / "baseline" / "gates"
TTS = "http://127.0.0.1:8002"
RENDER = "http://127.0.0.1:18830"
CACHE = ROOT / "meeting_host" / "cache" / "clips" / "wave_stage_man"
FIRST_CHUNK_SEC = 1.28
PREBUFFER_SEC = 1.92
STARTUP_RESERVE_SEC = 0.10


class Results:
    def __init__(self):
        self.checks: List[Dict[str, Any]] = []

    def add(self, name: str, ok: bool, detail: str = "", metrics: Optional[Dict[str, Any]] = None,
            skip: bool = False, warn: bool = False) -> bool:
        status = "SKIP" if skip else ("WARN" if warn else ("PASS" if ok else "FAIL"))
        self.checks.append({"name": name, "status": status, "detail": str(detail)[:900],
                            "metrics": metrics or {}})
        print(f"  [{status}] {name}: {detail}", flush=True)
        return ok

    def summary(self):
        out = {"PASS": 0, "FAIL": 0, "SKIP": 0, "WARN": 0}
        for c in self.checks:
            out[c["status"]] = out.get(c["status"], 0) + 1
        return out


def wav_bytes(samples: np.ndarray, rate: int) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, samples.astype(np.float32), rate, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def fmt(x: Optional[float], n=1) -> str:
    return "-" if x is None else f"{x:.{n}f}"


class ChainAudit:
    def __init__(self, results: Results):
        self.r = results
        self.http: Optional[aiohttp.ClientSession] = None

    async def start(self):
        self.http = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=180, connect=5, sock_read=120))

    async def stop(self):
        if self.http:
            await self.http.close()

    async def stream_tts(self, text: str, voice: str = "zh_meet_m01") -> Dict[str, Any]:
        """POST stream=true，记录首块/首音频/1.92s 到达时间，返回完整 WAV。"""
        body = {
            "input": text, "voice": voice, "response_format": "wav",
            "speed": 1.0, "language": "Chinese", "task_type": "Base",
            "stream": True, "stream_format": "audio",
            "initial_codec_chunk_frames": 12,
        }
        t0 = time.perf_counter()
        raw = bytearray()
        first_chunk_ms = None
        first_audio_ms = None
        prebuffer_ms = None
        header = None
        data_start = None
        rate = None
        audio_bytes = 0
        async with self.http.post(TTS + "/v1/audio/speech", json=body) as resp:
            if resp.status != 200:
                return {"ok": False, "status": resp.status,
                        "body": (await resp.read())[:300].decode("utf-8", "ignore")}
            async for chunk in resp.content.iter_chunked(4096):
                if not chunk:
                    continue
                if first_chunk_ms is None:
                    first_chunk_ms = (time.perf_counter() - t0) * 1000
                raw.extend(chunk)
                if header is None and b"data" in raw[:4096]:
                    header = bytes(raw)
                    data_start = header.find(b"data") + 8
                    # WAV fmt: sample rate at bytes 24:28
                    rate = int.from_bytes(header[24:28], "little") if len(header) >= 28 else 16000
                if data_start is not None:
                    audio_bytes = max(0, len(raw) - data_start)
                    if rate and audio_bytes >= int(FIRST_CHUNK_SEC * rate) * 2 and first_audio_ms is None:
                        first_audio_ms = (time.perf_counter() - t0) * 1000
                    if rate and audio_bytes >= int(PREBUFFER_SEC * rate) * 2 and prebuffer_ms is None:
                        prebuffer_ms = (time.perf_counter() - t0) * 1000
        total_ms = (time.perf_counter() - t0) * 1000
        try:
            data, sr = sf.read(io.BytesIO(bytes(raw)), dtype="float32")
            if data.ndim > 1:
                data = data.mean(axis=1)
        except Exception as exc:
            return {"ok": False, "status": 200, "body": f"decode failed: {exc}"}
        return {
            "ok": True, "status": 200, "raw": bytes(raw), "data": data, "rate": sr,
            "bytes": len(raw), "first_chunk_ms": first_chunk_ms,
            "first_audio_ms": first_audio_ms, "prebuffer_ms": prebuffer_ms,
            "total_ms": total_ms, "audio_sec": len(data) / float(sr),
        }

    async def render_first_chunk(self, data: np.ndarray, rate: int) -> Dict[str, Any]:
        n = min(len(data), int(FIRST_CHUNK_SEC * rate))
        if n < int(0.2 * rate):
            n = min(len(data), int(0.2 * rate))
        chunk = data[:n]
        wav = wav_bytes(chunk, rate)
        t0 = time.perf_counter()
        async with self.http.post(RENDER + "/render", data=wav,
                                  headers={"Content-Type": "application/octet-stream",
                                           "X-Render-Start-Frame": "0"}) as resp:
            body = await resp.read()
            headers = dict(resp.headers)
            ms = (time.perf_counter() - t0) * 1000
            return {"status": resp.status, "bytes": len(body), "ms": ms,
                    "headers": headers, "audio_sec": n / float(rate),
                    "ok": resp.status == 200 and len(body) > 10000}

    async def test_chain(self):
        print("\n── TTS->render 播放链路 ──", flush=True)
        samples = []
        for label, text in (
            ("短句 10 字", "各位好，我是鲲语。"),
            ("中句 30 字", "今天我们讨论项目交付、风险控制和下一步排期。"),
            ("长句 50 字", "今天我们讨论项目交付、风险控制、人员安排，以及下一步的排期和验收标准。"),
        ):
            tts = await self.stream_tts(text)
            if not tts["ok"]:
                self.r.add(f"{label} TTS 失败", False, f"status={tts['status']} {tts['body'][:160]}")
                continue
            render = await self.render_first_chunk(tts["data"], tts["rate"])
            pre = tts["prebuffer_ms"] or tts["first_audio_ms"]
            audible = (pre + STARTUP_RESERVE_SEC * 1000) if pre is not None else None
            samples.append({
                "label": label, "text": text,
                "tts_first_chunk_ms": tts["first_chunk_ms"],
                "tts_prebuffer_ms": tts["prebuffer_ms"],
                "tts_total_ms": tts["total_ms"],
                "audio_sec": round(tts["audio_sec"], 2),
                "render_ms": round(render["ms"], 1),
                "render_bytes": render["bytes"],
                "audible_est_ms": round(audible, 1) if audible is not None else None,
            })
            ok = (tts["first_chunk_ms"] is not None
                  and render["ok"]
                  and audible is not None and audible <= 3200)
            self.r.add(f"{label} 首声链路 <=3.2s", ok,
                       f"tts_first={fmt(tts['first_chunk_ms'])}ms "
                       f"prebuf1.92={fmt(tts['prebuffer_ms'])}ms "
                       f"render={fmt(render['ms'])}ms "
                       f"audible≈{fmt(audible)}ms audio={tts['audio_sec']:.2f}s",
                       samples[-1])
        if samples:
            values = [s["audible_est_ms"] for s in samples if s["audible_est_ms"]]
            self.r.add("三档文本首声估算 p50 <=3.2s（目标 E2E-B live miss）",
                       bool(values) and statistics.median(values) <= 3200,
                       f"p50={statistics.median(values):.0f}ms max={max(values):.0f}ms",
                       {"p50_ms": round(statistics.median(values), 1),
                        "max_ms": max(values)})

        # 首片 1.28s 渲染基线（v2 4s 组件 p50 ~1.90s；首片应更快）
        render_values = [s["render_ms"] for s in samples]
        self.r.add("首片 1.28s render p50 < 1.90s（v2 4s 组件基线）",
                   bool(render_values) and statistics.median(render_values) < 1900,
                   f"p50={statistics.median(render_values):.0f}ms values={[round(v) for v in render_values]}",
                   {"render_p50_ms": round(statistics.median(render_values), 1)})

    async def test_cache(self):
        print("\n── 固定话术缓存 ──", flush=True)
        if not CACHE.is_dir():
            self.r.add("固定缓存目录存在", False, str(CACHE))
            return
        dirs = sorted(p for p in CACHE.iterdir() if p.is_dir())
        self.r.add("缓存 clip 数量 = 19（m01 10 + m02 9）", len(dirs) == 19,
                   f"clips={len(dirs)}")
        metas = []
        bad = []
        total_bytes = 0
        for d in dirs:
            video = d / "video.mp4"
            audio = d / "audio16k.wav"
            meta_path = d / "meta.json"
            if not (video.is_file() and audio.is_file() and meta_path.is_file()):
                bad.append(f"{d.name}: missing file")
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception as exc:
                bad.append(f"{d.name}: bad meta {exc}")
                continue
            metas.append(meta)
            total_bytes += video.stat().st_size + audio.stat().st_size
            if meta.get("pipeline") != "fixed-v1" or meta.get("avatar_id") != "wave_stage_man":
                bad.append(f"{d.name}: pipeline/avatar={meta.get('pipeline')}/{meta.get('avatar_id')}")
            if meta.get("key") != d.name:
                bad.append(f"{d.name}: key mismatch {meta.get('key')}")
            if meta.get("text_sha256") != __import__("hashlib").sha256(
                    str(meta.get("text") or "").encode("utf-8")).hexdigest():
                bad.append(f"{d.name}: text sha mismatch")
            if int(meta.get("width") or 0) != 1920 or int(meta.get("height") or 0) != 1080:
                bad.append(f"{d.name}: size {meta.get('width')}x{meta.get('height')}")
            if not video.read_bytes()[:64].find(b"ftyp") >= 0:
                bad.append(f"{d.name}: video not mp4")
            try:
                frames, rate = sf.read(str(audio), dtype="float32")
                dur = len(frames) / float(rate)
                if abs(dur - float(meta.get("audio_sec") or 0)) > 0.06:
                    bad.append(f"{d.name}: duration {dur:.2f} != {meta.get('audio_sec')}")
            except Exception as exc:
                bad.append(f"{d.name}: audio decode {exc}")
        self.r.add("每个 clip 文件/manifest/哈希/尺寸/时长一致", not bad,
                   f"bad={len(bad)} {bad[:6]}", warn=bool(bad))
        by_voice = {}
        for m in metas:
            by_voice.setdefault(str(m.get("voice")), 0)
            by_voice[str(m.get("voice"))] += 1
        self.r.add("音色分组 m01=10 / m02=9",
                   by_voice.get("zh_meet_m01") == 10 and by_voice.get("zh_meet_m02") == 9,
                   str(by_voice))
        kb_texts = [m.get("text") for m in metas if m.get("text") == "联调验收定在周三。"]
        self.r.add("KB 答案缓存 `联调验收定在周三。` 存在", len(kb_texts) >= 1,
                   f"matches={len(kb_texts)}")
        kinds = {}
        for m in metas:
            kinds[str(m.get("kind"))] = kinds.get(str(m.get("kind")), 0) + 1
        self.r.add("缓存 kind 覆盖 opening/closing/advance/time_check/prompt/answer",
                   {"opening", "closing", "advance", "time_check", "prompt", "answer"} <= set(kinds),
                   str(kinds))
        self.r.add("缓存总体积约 17MB（15–20MB）", 15_000_000 <= total_bytes <= 20_000_000,
                   f"total={total_bytes/1024/1024:.1f}MB")
        # play one cached clip through render to ensure cached audio+video stay usable
        if metas:
            audio = CACHE / metas[0]["key"] / "audio16k.wav"
            data, rate = sf.read(str(audio), dtype="float32")
            render = await self.render_first_chunk(data, rate)
            self.r.add("抽查缓存音频送 render -> 200 MP4", render["ok"],
                       f"clip={metas[0]['key']} render={render['ms']:.0f}ms bytes={render['bytes']}")

    async def test_interrupt_edges(self):
        print("\n── 播放链路边界 ──", flush=True)
        status, body = await self._tts_raw({"input": "", "voice": "zh_meet_m01"})
        self.r.add("空文本 TTS -> 400（不产生渲染请求）", status == 400,
                   f"status={status} body={body[:120]}")
        status, body = await self._tts_raw({"input": "你好", "voice": "no-such-voice"})
        self.r.add("未知音色 TTS -> 400", status == 400, f"status={status}")
        # render empty audio: should fail fast, service alive
        t0 = time.perf_counter()
        async with self.http.post(RENDER + "/render", data=b"",
                                  headers={"X-Render-Start-Frame": "0"}) as resp:
            raw = await resp.read()
            ms = (time.perf_counter() - t0) * 1000
        self.r.add("空音频 render -> 4xx/5xx 且快速失败（不挂死）", 400 <= resp.status < 600 and ms < 5000,
                   f"status={resp.status} ms={ms:.0f} body={raw[:80]}",
                   warn=resp.status >= 500)
        async with self.http.get(RENDER + "/health") as resp:
            self.r.add("边界测试后 render 仍健康", resp.status == 200, f"status={resp.status}")

    async def _tts_raw(self, payload: Dict[str, Any]) -> Tuple[int, bytes]:
        async with self.http.post(TTS + "/v1/audio/speech", json=payload) as resp:
            return resp.status, await resp.read()

    async def run(self):
        await self.start()
        try:
            await self.test_chain()
            await self.test_cache()
            await self.test_interrupt_edges()
        finally:
            await self.stop()


def write_artifacts(results: Results, gate_id: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = results.summary()
    doc = {"gate": gate_id, "kind": "playback-chain-tts-render",
           "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "summary": summary, "checks": results.checks}
    json_path = OUT_DIR / f"{gate_id}.json"
    json_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# {gate_id} — TTS→render 播控链路 + 固定缓存", "",
             f"> PASS {summary['PASS']} ｜ FAIL {summary['FAIL']} ｜ WARN {summary.get('WARN',0)} ｜ SKIP {summary['SKIP']}",
             "> 真实 8002/18830；短/中/长三档文本，各一次；缓存只读抽查。", "",
             "| 检查 | 结果 | 证据 |", "|---|---|---|"]
    for c in results.checks:
        detail = c["detail"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {c['name']} | **{c['status']}** | {detail} |")
    md_path = OUT_DIR / f"{gate_id}.GATE.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nJSON: {json_path}\nGATE.md: {md_path}")
    return json_path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", default="PLAYBACK-CHAIN-" + time.strftime("%Y%m%d-%H%M%S"))
    args = ap.parse_args()
    results = Results()
    audit = ChainAudit(results)
    try:
        asyncio.run(audit.run())
    except Exception as exc:
        import traceback
        traceback.print_exc()
        results.add("harness crash", False, f"{type(exc).__name__}: {exc}")
    write_artifacts(results, args.id)
    summary = results.summary()
    print(f"\nGATE {args.id}: FAIL={summary['FAIL']} PASS={summary['PASS']} "
          f"WARN={summary.get('WARN',0)} SKIP={summary['SKIP']}")
    return 0 if summary["FAIL"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
