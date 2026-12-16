#!/usr/bin/env python3
"""Measured performance baseline for the Kunyu 150 stack.

Covers every model/service used by the live host flow:
  ASR   qwen3-asr (8001, 主用) / SenseVoice int8 (18800, 降级链首)
                          POST http://127.0.0.1:8001/v1/... 或 18800/asr
  TTS   vllm-omni         POST http://127.0.0.1:8002/v1/audio/speech (stream)
  LLM   qwen4-35b         POST http://127.0.0.1:18010/v1/chat/completions (stream)
                          （18010 为在用后端，只绑回环；环境变量名沿用 MAGPIE_BASE_URL）
  Render MuseTalk         POST http://127.0.0.1:18830/render
  E2E   real WebRTC run   tests/tools/run_host_scenario.py

Examples
--------
  venv/bin/python scripts/bench_baseline.py all --run 20261204_full
  venv/bin/python scripts/bench_baseline.py asr,tts,llm,render --run smoke
  venv/bin/python scripts/bench_baseline.py e2e --run e2e_only

Reports (small, commit these):
  tests/baseline/<run>/{env,asr,tts,llm,render,e2e_metrics,baseline}.json
  tests/baseline/<run>/summary.md
Media/logs (large, keep on the box):
  meeting_host/baseline/<run>/
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
from datetime import datetime
from pathlib import Path

import numpy as np
import requests
import soundfile as sf
import yaml
import warnings
from urllib3.exceptions import InsecureRequestWarning

warnings.filterwarnings("ignore", category=InsecureRequestWarning)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except Exception:
    pass

from utils.llm_compat import thinking_off_extra_body  # noqa: E402
from scripts.gate_log_parse import parse_log_line  # noqa: E402

API = os.getenv("BENCH_API", "https://127.0.0.1:8010").rstrip("/")
ASR_URL = os.getenv("HOST_ASR_URL", "http://127.0.0.1:18800").rstrip("/")
TTS_URL = os.getenv("KUNTAI_TTS_URL_BENCH", "http://127.0.0.1:8002").rstrip("/")
LLM_URL = os.getenv("MAGPIE_BASE_URL", "http://127.0.0.1:18010/v1").rstrip("/")
RENDER_URL = os.getenv("HOST_RENDER_URL", "http://127.0.0.1:18830").rstrip("/")
LOG_FILE = Path(os.getenv("KUNYU_LOG_FILE", "/var/log/kunyu-ai-host/livetalking.log"))

BASELINE_WAV = ROOT / "web/baseline/meeting.wav"
BASELINE_SPEC = ROOT / "web/baseline/meeting.json"

SUPPRESS_TLS = {"verify": False}

# ── small utilities ───────────────────────────────────────────────


def read_config() -> dict:
    return yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def baseline_voice(cfg: dict) -> str:
    """Voice used by every TTS baseline call (same fallback as the request body)."""
    return str(cfg.get("REF_FILE") or "zh_female_ref1").strip()


def write_baseline_meta(report_dir: Path, voice: str | None) -> dict:
    """Write the baseline voice sidecar next to the component JSONs."""
    meta = {
        "schema": "kunyu.baseline_meta.v1",
        "voice": str(voice).strip() if voice else None,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    write_json(Path(report_dir) / "meta.json", meta)
    return meta


def stats(values) -> dict:
    vals = [float(v) for v in values if v is not None and np.isfinite(v)]
    if not vals:
        return {"n": 0}
    ordered = sorted(vals)

    def pct(p):
        if len(ordered) == 1:
            return ordered[0]
        idx = (len(ordered) - 1) * p
        lo, hi = int(np.floor(idx)), int(np.ceil(idx))
        return ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo)

    return {
        "n": len(vals),
        "mean": round(float(statistics.mean(vals)), 4),
        "p50": round(float(pct(0.50)), 4),
        "p90": round(float(pct(0.90)), 4),
        "min": round(float(min(vals)), 4),
        "max": round(float(max(vals)), 4),
    }


def ms(value: float) -> str:
    return f"{value * 1000:.0f}ms"


def s(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2f}s"


PUNCT_RE = re.compile(
    r"[\s，。！？、；：,.!?;:\"'“”‘’（）()\[\]【】《》<>…—–-]+"
)


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return PUNCT_RE.sub("", text)


def edit_distance(ref: str, hyp: str) -> int:
    if not ref:
        return len(hyp)
    prev = list(range(len(hyp) + 1))
    for i, rc in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, hc in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rc != hc))
        prev = cur
    return prev[-1]


def cer(ref: str, hyp: str) -> tuple[float, int, int]:
    r, h = normalize_text(ref), normalize_text(hyp)
    if not r:
        return 0.0, 0, len(h)
    dist = edit_distance(r, h)
    return dist / len(r), dist, len(r)


def similarity(ref: str, hyp: str) -> float:
    return max(0.0, 1.0 - cer(ref, hyp)[0])


def wav_bytes(samples: np.ndarray, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, samples, sample_rate, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def load_mono(path: Path) -> tuple[np.ndarray, int]:
    data, rate = sf.read(str(path), dtype="float32", always_2d=True)
    return data.mean(axis=1), rate


# ── environment snapshot ──────────────────────────────────────────


def sh(cmd: str, timeout: float = 10) -> str:
    try:
        out = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return (out.stdout or out.stderr or "").strip()
    except Exception as exc:
        return f"<failed: {exc}>"


def service_processes() -> dict:
    lines = sh("ss -lntp 2>/dev/null | grep -E ':8010|:8002|:18010|:18800|:18830'")
    pids = sorted(set(re.findall(r"pid=(\d+)", lines)))
    info = {}
    for pid in pids:
        cmd = Path(f"/proc/{pid}/cmdline")
        try:
            raw = cmd.read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace").strip()
        except Exception:
            raw = "<gone>"
        info[pid] = raw[:240]
    return {"ports": lines, "processes": info}


def env_snapshot() -> dict:
    cfg = read_config()
    health = {}
    probes = {
        "asr_18800": f"{ASR_URL}/healthz",
        "tts_8002": f"{TTS_URL}/health",
        "llm_18010": f"{LLM_URL}/models",
        "render_18830": f"{RENDER_URL}/health",
    }
    for name, url in probes.items():
        try:
            r = requests.get(url, timeout=5, **SUPPRESS_TLS if url.startswith("https") else {})
            try:
                body = r.json()
            except ValueError:
                body = r.text[:200]
            health[name] = {"status": r.status_code, "body": body}
        except Exception as exc:
            health[name] = {"error": str(exc)}

    tts_voices = {}
    try:
        r = requests.get(f"{TTS_URL}/v1/audio/voices", timeout=5)
        tts_voices = r.json()
    except Exception as exc:
        tts_voices = {"error": str(exc)}

    npu = sh("npu-smi info", timeout=20)
    npu_proc = sh("npu-smi info -t proc-mem -i 6", timeout=20)
    key_env = {k: os.getenv(k) for k in (
        "HOST_ASR_BACKEND", "HOST_ASR_URL", "HOST_SERVER_URL", "MAGPIE_BASE_URL",
        "HOST_LLM_MODEL", "LLM_DISABLE_THINKING", "HOST_SMART_TURN", "KUNTAI_TTS_URL",
    )}
    versions = {}
    for mod in ("torch", "aiortc", "av", "numpy", "requests"):
        try:
            versions[mod] = __import__(mod).__version__
        except Exception:
            versions[mod] = None
    return {
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "host": sh("hostname"),
        "arch": sh("uname -m"),
        "kernel": sh("uname -r"),
        "version_file": (ROOT / "VERSION").read_text().strip() if (ROOT / "VERSION").exists() else None,
        "python": sys.version.split()[0],
        "config": cfg,
        "env": key_env,
        "health": health,
        "tts_voices": tts_voices,
        "services": service_processes(),
        "npu": npu,
        "npu_card6_proc_mem": npu_proc,
        "cpu": sh("lscpu | grep -E 'Model name|Architecture|CPU\\(s\\)'"),
        "memory": sh("free -h"),
        "versions": versions,
    }


ENV_CACHE = None


def current_env() -> dict:
    global ENV_CACHE
    if ENV_CACHE is None:
        ENV_CACHE = env_snapshot()
    return ENV_CACHE


# ── ASR ───────────────────────────────────────────────────────────


def asr_request(wav: bytes, timeout=(2, 15)) -> tuple[str, float]:
    t0 = time.perf_counter()
    r = requests.post(f"{ASR_URL}/asr", files={"file": ("utterance.wav", wav, "audio/wav")}, timeout=timeout)
    elapsed = time.perf_counter() - t0
    r.raise_for_status()
    return (r.json().get("text") or "").strip(), elapsed


def run_asr(reps: int = 2) -> dict:
    audio, rate = load_mono(BASELINE_WAV)
    spec = json.loads(BASELINE_SPEC.read_text(encoding="utf-8"))
    segments = spec.get("segments") or []
    if rate != 16000:
        raise RuntimeError(f"baseline wav must be 16k, got {rate}")

    rows = []
    # warmup (also verifies health)
    warm_slice = audio[int(segments[1]["start"] * rate): int(segments[1]["end"] * rate)]
    asr_request(wav_bytes(warm_slice))
    for idx, seg in enumerate(segments):
        start = max(0.0, float(seg["start"]) - 0.15)
        end = min(len(audio) / rate, float(seg["end"]) + 0.15)
        clip = audio[int(start * rate): int(end * rate)]
        ref = seg.get("text") or ""
        wav = wav_bytes(clip)
        for rep in range(reps):
            try:
                hyp, latency = asr_request(wav)
                err, dist, ref_chars = cer(ref, hyp)
                rows.append({
                    "index": idx,
                    "rep": rep,
                    "audio_s": round(len(clip) / rate, 3),
                    "latency_s": round(latency, 4),
                    "rtf": round(latency / max(len(clip) / rate, 1e-6), 4),
                    "ref": ref,
                    "hyp": hyp,
                    "cer": round(err, 4),
                    "edit_distance": dist,
                    "ref_chars": ref_chars,
                })
            except Exception as exc:
                rows.append({"index": idx, "rep": rep, "error": str(exc)})

    ok = [r for r in rows if "latency_s" in r]
    total_audio = sum(r["audio_s"] for r in ok)
    total_latency = sum(r["latency_s"] for r in ok)
    overall_cer = (sum(r["edit_distance"] for r in ok) / sum(r["ref_chars"] for r in ok)) if ok else None

    streaming = run_asr_streaming(segments, audio, rate, reps=max(1, reps))
    return {
        "endpoint": f"{ASR_URL}/asr",
        "model_health": current_env().get("health", {}).get("asr_18800"),
        "batch": {
            "reps_per_segment": reps,
            "segments": len(segments),
            "latency_s": stats([r["latency_s"] for r in ok]),
            "latency_per_audio_s": stats([r["latency_s"] / r["audio_s"] for r in ok]),
            "rtf": stats([r["rtf"] for r in ok]),
            "cer": round(overall_cer, 4) if overall_cer is not None else None,
            "cer_per_segment": [
                {"index": i, "cer": round(float(np.mean([r["cer"] for r in ok if r["index"] == i])), 4)}
                for i in range(len(segments)) if any(r["index"] == i for r in ok)
            ],
            "throughput_audio_x_realtime": round(total_audio / total_latency, 3) if total_latency else None,
            "total_audio_s": round(total_audio, 2),
            "total_latency_s": round(total_latency, 2),
        },
        "streaming_vad": streaming,
        "per_call": rows,
    }


def run_asr_streaming(segments, audio, rate, reps=1) -> dict:
    """Real-time paced feed through KuntaiASR to measure final latency after speech end."""
    try:
        from host.kuntai_asr import FRAME_BYTES, KuntaiASR, VAD_RMS
    except Exception as exc:
        return {"error": f"cannot import KuntaiASR: {exc}"}

    # Pick the longest 3-8s segment with real speech.
    cand = [i for i, s in enumerate(segments)
            if 3 <= float(s["end"]) - float(s["start"]) <= 8]
    idx = max(cand, key=lambda i: float(segments[i]["end"]) - float(segments[i]["start"])) if cand else 0
    seg = segments[idx]
    clip = audio[int(seg["start"] * rate): int(seg["end"] * rate)]
    rows = []
    for rep in range(reps):
        final = {}
        done = threading.Event()

        def on_final(text):
            final["text"] = text
            final["t"] = time.perf_counter()
            done.set()

        asr = KuntaiASR(on_final=on_final)
        asr.start()
        if not asr.connected:
            return {"error": f"ASR not connected: {asr.error}"}
        lead = np.zeros(int(0.5 * rate), dtype=np.float32)
        tail = np.zeros(int(1.4 * rate), dtype=np.float32)
        stream = np.concatenate([lead, clip, tail])
        last_voice = None
        t_start = time.perf_counter()
        for off in range(0, len(stream), int(0.1 * rate)):
            frame = stream[off: off + int(0.1 * rate)]
            raw = (np.clip(frame, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
            if len(raw) < FRAME_BYTES:
                raw += b"\x00" * (FRAME_BYTES - len(raw))
            asr.send_pcm(raw)
            rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
            if rms >= VAD_RMS:
                last_voice = time.perf_counter()
            time.sleep(0.1)
        done.wait(12)
        final_t = final.get("t", time.perf_counter())
        rows.append({
            "rep": rep,
            "segment_index": idx,
            "ref": seg.get("text", ""),
            "hyp": final.get("text", ""),
            "last_voice_to_final_s": round(final_t - last_voice, 4) if last_voice else None,
            "total_feed_s": round(final_t - t_start, 4),
            "cer": round(cer(seg.get("text", ""), final.get("text", ""))[0], 4),
            "timed_out": final.get("text") is None,
        })
        try:
            asr.close()
        except Exception:
            pass
    vals = [r["last_voice_to_final_s"] for r in rows if r.get("last_voice_to_final_s") is not None]
    return {
        "segment_index": rows[0]["segment_index"] if rows else None,
        "audio_s": round(len(clip) / rate, 2),
        "last_voice_to_final_s": stats(vals),
        "cer": round(float(np.mean([r["cer"] for r in rows if r["cer"] is not None])), 4) if rows else None,
        "per_rep": rows,
        "note": "KuntaiASR 600ms silence window + HTTP inference, fed in real time",
    }


# ── TTS ───────────────────────────────────────────────────────────


TTS_TEXTS = [
    ("opening", "各位好，我是本次会议的 AI 主持鲲语。今天有3项议程：项目进展、联调风险、行动确认。现在开始第一项：项目进展，预计1分钟。"),
    ("answer", "今天依次讨论项目进展、联调风险、行动确认。现在是第1项，项目进展。"),
    ("advance", "项目进展先到这里。接下来进入第2项：联调风险，预计1分钟。"),
    ("time_check", "本项刚开始，预计需要1分钟。"),
    ("closing", "今天的会议到这里，我是鲲语，已经把结论和待办整理到纪要里。散会。"),
]


def parse_wav_stream(header: bytes, fallback_rate: int):
    """Return (rate, channels, data_offset) or fallback for raw PCM."""
    if header[:4] != b"RIFF":
        return fallback_rate, 1, 0
    pos = 12
    rate, channels, bits = fallback_rate, 1, 16
    while pos + 8 <= len(header):
        cid = header[pos: pos + 4]
        size = int.from_bytes(header[pos + 4: pos + 8], "little")
        if cid == b"fmt " and pos + 8 + 16 <= len(header):
            channels = int.from_bytes(header[pos + 10: pos + 12], "little") or 1
            rate = int.from_bytes(header[pos + 12: pos + 16], "little") or fallback_rate
            bits = int.from_bytes(header[pos + 22: pos + 24], "little") or 16
        if cid == b"data":
            return rate, channels, pos + 8
        pos += 8 + size
    return rate, channels, None


def tts_stream(text: str, cfg: dict, save_24k: Path | None = None) -> dict:
    voice = baseline_voice(cfg)
    body = {
        "input": text,
        "voice": voice,
        "response_format": cfg.get("omni_tts_format", "wav"),
        "speed": 1.0,
        "language": cfg.get("omni_tts_language", "Chinese"),
        "task_type": cfg.get("omni_tts_task_type", "Base"),
        "stream": True,
        "stream_format": "audio",
    }
    if int(cfg.get("omni_tts_initial_codec_chunk_frames") or 0) > 0:
        body["initial_codec_chunk_frames"] = int(cfg["omni_tts_initial_codec_chunk_frames"])
    fallback_rate = int(cfg.get("omni_tts_src_sr") or 24000)
    prebuffer = float(cfg.get("omni_tts_prebuffer_sec") or 0)

    t0 = time.perf_counter()
    r = requests.post(f"{TTS_URL}/v1/audio/speech", json=body, stream=True, timeout=(3, 20))
    r.raise_for_status()
    header_buf = bytearray()
    pcm = bytearray()
    rate, channels, data_off = fallback_rate, 1, None
    first_byte = first_audio = prebuffer_at = None
    last_chunk = t0
    max_gap = 0.0
    chunks = 0
    for chunk in r.iter_content(chunk_size=None):
        if not chunk:
            continue
        now = time.perf_counter()
        chunks += 1
        if first_byte is None:
            first_byte = now - t0
        max_gap = max(max_gap, now - last_chunk)
        last_chunk = now
        if data_off is None:
            header_buf.extend(chunk)
            rate, channels, data_off = parse_wav_stream(bytes(header_buf), fallback_rate)
            if data_off is None:
                if len(header_buf) > 65536:  # not a WAV header: treat as raw PCM
                    rate, channels, data_off = fallback_rate, 1, 0
                    pcm.extend(header_buf)
                    header_buf.clear()
                else:
                    continue
            else:
                pcm.extend(header_buf[data_off:])
                header_buf.clear()
        else:
            pcm.extend(chunk)
        if pcm and first_audio is None:
            first_audio = now - t0
        audio_sec = len(pcm) / max(rate * channels * 2, 1)
        if prebuffer and prebuffer_at is None and audio_sec >= prebuffer:
            prebuffer_at = now - t0
    done = time.perf_counter() - t0
    audio_sec = len(pcm) / max(rate * channels * 2, 1)
    samples = np.frombuffer(bytes(pcm), dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    if save_24k is not None and samples.size:
        save_24k.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(save_24k), samples, rate, subtype="PCM_16")
    return {
        "text": text,
        "chars": len(text),
        "ttfb_s": round(first_byte, 4) if first_byte is not None else None,
        "first_audio_s": round(first_audio, 4) if first_audio is not None else None,
        "prebuffer_ready_s": round(prebuffer_at, 4) if prebuffer_at is not None else None,
        "prebuffer_sec": prebuffer,
        "total_s": round(done, 4),
        "audio_s": round(audio_sec, 4),
        "supply_ratio": round(audio_sec / done, 3) if done else None,
        "rtf": round(done / audio_sec, 3) if audio_sec else None,
        "chunks": chunks,
        "max_chunk_gap_s": round(max_gap, 3),
        "rate": rate,
        "channels": channels,
    }


def run_tts(reps: int = 3) -> dict:
    cfg = read_config()
    voice = baseline_voice(cfg)
    media = MEDIA / "tts"
    # warmup, not measured
    warm = tts_stream("预热。", cfg)
    rows = []
    samples_16k = None
    for label, text in TTS_TEXTS:
        save_path = media / f"{label}.wav"
        for rep in range(reps):
            rec = tts_stream(text, cfg, save_24k=save_path if rep == 0 else None)
            rec.update({"label": label, "rep": rep})
            rows.append(rec)
            if label == "answer" and rep == 0 and save_path.exists():
                data, sr = load_mono(save_path)
                if sr != 16000:
                    import resampy
                    data = resampy.resample(data.astype(np.float32), sr, 16000)
                samples_16k = data
    if samples_16k is not None:
        # 4s is the production first/render chunk size (2.1s) with some headroom.
        samples_16k = samples_16k[:16000 * 4]
        if samples_16k.size < 16000:
            samples_16k = np.pad(samples_16k, (0, 16000 - samples_16k.size))
        sf.write(str(MEDIA / "render_input_16k.wav"), samples_16k, 16000, subtype="PCM_16")

    def agg(key):
        return stats([r[key] for r in rows if r.get(key) is not None])

    by_label = {}
    for label, _ in TTS_TEXTS:
        subset = [r for r in rows if r["label"] == label]
        by_label[label] = {
            "chars": subset[0]["chars"] if subset else None,
            "ttfb_s": stats([r["ttfb_s"] for r in subset]),
            "first_audio_s": stats([r["first_audio_s"] for r in subset]),
            "prebuffer_ready_s": stats([r["prebuffer_ready_s"] for r in subset]),
            "total_s": stats([r["total_s"] for r in subset]),
            "audio_s": stats([r["audio_s"] for r in subset]),
            "supply_ratio": stats([r["supply_ratio"] for r in subset]),
        }
    return {
        "endpoint": f"{TTS_URL}/v1/audio/speech",
        "model_health": current_env().get("health", {}).get("tts_8002"),
        "voice": voice,
        "request": {"voice": voice, "task_type": cfg.get("omni_tts_task_type"),
                    "language": cfg.get("omni_tts_language"),
                    "initial_codec_chunk_frames": cfg.get("omni_tts_initial_codec_chunk_frames"),
                    "prebuffer_sec": cfg.get("omni_tts_prebuffer_sec")},
        "warmup": warm,
        "aggregate": {
            "ttfb_s": agg("ttfb_s"),
            "first_audio_s": agg("first_audio_s"),
            "prebuffer_ready_s": agg("prebuffer_ready_s"),
            "total_s": agg("total_s"),
            "audio_s": agg("audio_s"),
            "supply_ratio": agg("supply_ratio"),
            "rtf": agg("rtf"),
            "max_chunk_gap_s": agg("max_chunk_gap_s"),
        },
        "by_label": by_label,
        "per_call": rows,
    }


# ── LLM ───────────────────────────────────────────────────────────


LLM_SYSTEM = (
    "你是会议 AI 主持鲲语。只输出一句不超过30字的中文口语回答，只给结论；禁止markdown、分点、"
    "编号、括号和推理。优先依据记录；记录没有的，先说“记录里未提及”，再说“这是常识判断”。"
    "不要编造具体事实或数字。"
)
LLM_CONTEXT = "\n".join(f"- {x}" for x in [
    "后端接口已经完成了80%，剩下的是权限和审计。",
    "下一项的预算谁负责？",
    "主持人请介绍一下今天的议程。",
    "我补充一个风险。",
    "我说完了。",
    "下一项吧。",
    "主持人还剩几分钟。",
    "主持人，请问联调验收定在周几？",
    "我们确认由张伟跟进权限，周三完成验收。",
    "好，散会吧。",
])
LLM_CASES = [
    ("agenda", "主持人请介绍一下今天的议程。", 64),
    ("citation", "主持人，请问联调验收定在周几？", 64),
    ("risk", "目前最大的风险你怎么看？", 64),
]


def llm_stream(question: str, max_tokens: int, cfg: dict) -> dict:
    body = {
        "model": cfg.get("llm_model") or "qwen4-35b",
        "messages": [
            {"role": "system", "content": LLM_SYSTEM},
            {"role": "user", "content": f"会议记录：\n{LLM_CONTEXT}\n\n问题：{question}"},
        ],
        "max_tokens": max_tokens,
        "temperature": 0,
        "stop": ["。", "\n"],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    extra = thinking_off_extra_body()
    if extra:
        body.update(extra)
    t0 = time.perf_counter()
    r = requests.post(f"{LLM_URL}/chat/completions", json=body, stream=True, timeout=(3, 60))
    r.raise_for_status()
    ttft = None
    text_parts = []
    usage = {}
    for line in r.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            obj = json.loads(data)
        except ValueError:
            continue
        usage = obj.get("usage") or usage
        for choice in obj.get("choices") or []:
            delta = choice.get("delta") or {}
            piece = delta.get("content")
            if piece:
                if ttft is None:
                    ttft = time.perf_counter() - t0
                text_parts.append(piece)
    total = time.perf_counter() - t0
    text = "".join(text_parts).strip()
    completion = usage.get("completion_tokens")
    if completion is None:
        completion = len(text)
    return {
        "question": question,
        "max_tokens": max_tokens,
        "ttft_s": round(ttft, 4) if ttft is not None else None,
        "total_s": round(total, 4),
        "chars": len(text),
        "completion_tokens": completion,
        "tokens_per_s": round(completion / total, 2) if completion and total else None,
        "text": text,
        "usage": usage,
    }


def run_llm(reps: int = 2) -> dict:
    cfg = read_config()
    # warmup
    llm_stream("你好。", 16, cfg)
    rows = []
    for label, question, max_tokens in LLM_CASES:
        for rep in range(reps):
            rec = llm_stream(question, max_tokens, cfg)
            rec.update({"label": label, "rep": rep})
            rows.append(rec)
    return {
        "endpoint": f"{LLM_URL}/chat/completions",
        "model": cfg.get("llm_model"),
        "model_health": current_env().get("health", {}).get("llm_18010"),
        "system_prompt": LLM_SYSTEM,
        "context": LLM_CONTEXT,
        "aggregate": {
            "ttft_s": stats([r["ttft_s"] for r in rows]),
            "total_s": stats([r["total_s"] for r in rows]),
            "completion_tokens": stats([r["completion_tokens"] for r in rows]),
            "tokens_per_s": stats([r["tokens_per_s"] for r in rows]),
        },
        "per_call": rows,
    }


# ── render ────────────────────────────────────────────────────────


def render_once(wav_path: Path) -> dict:
    data = wav_path.read_bytes()
    t0 = time.perf_counter()
    r = requests.post(f"{RENDER_URL}/render", data=data,
                      headers={"Content-Type": "application/octet-stream"}, timeout=(5, 90))
    latency = time.perf_counter() - t0
    r.raise_for_status()
    mp4 = r.content
    meta = {"bytes": len(mp4), "latency_s": round(latency, 4)}
    try:
        import av
        container = av.open(io.BytesIO(mp4))
        stream = container.streams.video[0]
        frames = stream.frames
        if not frames:
            frames = sum(1 for _ in container.decode(video=0))
        duration = float(stream.duration * stream.time_base) if stream.duration else None
        if duration is None and stream.average_rate and frames:
            duration = frames / float(stream.average_rate)
        meta.update({
            "width": stream.width,
            "height": stream.height,
            "fps": float(stream.average_rate) if stream.average_rate else None,
            "frames": frames,
            "video_s": round(duration, 3) if duration else None,
            "container": container.format.name,
        })
    except Exception as exc:
        meta["decode_error"] = str(exc)
    audio_s = sf.info(str(wav_path)).duration
    meta["input_audio_s"] = round(audio_s, 3)
    meta["rtf"] = round(latency / audio_s, 3) if audio_s else None
    return meta


def run_render(reps: int = 3) -> dict:
    wav_path = MEDIA / "render_input_16k.wav"
    if not wav_path.exists():
        # fallback: 4s from the baseline meeting audio
        audio, rate = load_mono(BASELINE_WAV)
        sf.write(str(wav_path), audio[: rate * 4], rate, subtype="PCM_16")
    render_once(wav_path)  # warmup
    rows = [render_once(wav_path) for _ in range(reps)]
    return {
        "endpoint": f"{RENDER_URL}/render",
        "model_health": current_env().get("health", {}).get("render_18830"),
        "input_wav": str(wav_path.relative_to(ROOT)),
        "input_audio_s": rows[0].get("input_audio_s") if rows else None,
        "aggregate": {
            "latency_s": stats([r["latency_s"] for r in rows]),
            "rtf": stats([r.get("rtf") for r in rows]),
        },
        "per_call": rows,
    }


# ── E2E ───────────────────────────────────────────────────────────


def api_get(path: str):
    return requests.get(f"{API}{path}", timeout=10, **SUPPRESS_TLS).json()


def api_post(path: str, payload=None):
    return requests.post(f"{API}{path}", json=payload or {}, timeout=20, **SUPPRESS_TLS).json()


def ensure_idle() -> dict:
    status = api_get("/api/host/status").get("data") or {}
    brain = status.get("brain") or {}
    live = status.get("running") or brain.get("state") in ("discussing", "closing")
    if live:
        raise RuntimeError("a meeting is running; stop it before the e2e baseline")
    sessions = api_get("/api/admin/sessions").get("data", {}).get("sessions", [])
    if sessions:
        print(f"[bench] note: {len(sessions)} idle page session(s); the e2e offer will take over")
    return status


def _server_log_tz():
    """kunyu-app 用 TZ=Asia/Shanghai 写日志，门禁进程通常跑在 UTC。

    只用于无时区的旧格式时间戳；ISO-8601 行自带偏移，不经过这里。
    不显式换算会把日志 epoch 当成 UTC，和录屏/feed 的客户端 epoch 差 8 小时
    （2026-12-08 e2e.opening_audio 报 28801s 就是这个原因）。
    """
    name = (os.getenv("KUNYU_LOG_TZ", "Asia/Shanghai") or "Asia/Shanghai").strip()
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # tzdata 缺失时退回进程本地时区（旧行为）
        return None


_LOG_TZ = _server_log_tz()


def parse_server_log(text: str) -> list[dict]:
    events = []
    for line in text.splitlines():
        parsed = parse_log_line(line, default_tz=_LOG_TZ)
        if parsed is None:
            continue
        level, msg = parsed.level, parsed.msg
        epoch = parsed.t
        ev = {"t": round(epoch, 3), "level": level, "msg": msg}
        mm = re.match(r"OmniTTS first chunk latency: (\d+\.\d+)s", msg)
        if mm:
            ev.update(kind="tts_first_chunk", value=float(mm.group(1)))
        mm = re.match(r"OmniTTS first sound: \+(\d+\.\d+)s", msg)
        if mm:
            ev.update(kind="tts_first_sound", value=float(mm.group(1)))
        mm = re.match(r"OmniTTS stream done: mode=(\w+), wall=(\d+\.\d+)s, first_sound=(\S+), "
                      r"buffered=(\d+\.\d+)s, audio=(\d+\.\d+)s", msg)
        if mm:
            fs = mm.group(3)
            ev.update(kind="tts_done", mode=mm.group(1), wall=float(mm.group(2)),
                      first_sound=None if fs == "none" else float(fs.rstrip("s")),
                      buffered=float(mm.group(4)), audio=float(mm.group(5)))
        mm = re.match(r"\[RemoteM150\] chunk audio=(\d+\.\d+)s render=(\d+\.\d+)s start=(\w+) end=(\w+)", msg)
        if mm:
            ev.update(kind="render_chunk", audio=float(mm.group(1)), render=float(mm.group(2)),
                      is_start=mm.group(3), is_end=mm.group(4))
        mm = re.match(r"\[ASR-150\] (\d+\.\d+)s audio=(\d+\.\d+)s text=(.*)", msg)
        if mm:
            ev.update(kind="asr_infer", latency=float(mm.group(1)), audio=float(mm.group(2)),
                      text=mm.group(3))
        mm = re.match(r"\[HOST\] say\((\w+)\): (.*)", msg)
        if mm:
            ev.update(kind="say", say_kind=mm.group(1), text=mm.group(2))
        mm = re.match(r"\[HOST\] transcript: (.*)", msg)
        if mm:
            ev.update(kind="transcript", text=mm.group(1))
        events.append(ev)
    return events


def _first_audio_after(rms_per_sec: list[dict], record_start_epoch: float, after_epoch: float,
                       threshold: float = 0.01):
    for item in rms_per_sec:
        epoch = record_start_epoch + float(item.get("sec", 0))
        if epoch >= after_epoch - 0.5 and float(item.get("rms") or 0) > threshold:
            return epoch, float(item.get("rms") or 0)
    return None, None


RTP_TIMESTAMP_MODULUS = 1 << 32


def _frame_seconds(frame: dict) -> float:
    rate = float(frame.get("sample_rate") or 0)
    samples = float(frame.get("samples") or 0)
    return samples / rate if rate > 0 and samples > 0 else 0.02


def _silent_frame(frame: dict) -> bool:
    """rms==0 and no sample above the threshold: the stale drain signature."""
    return (frame.get("first_above_threshold_sample") is None
            and float(frame.get("rms") or 0.0) == 0.0)


def _receiver_onset(frames: list[dict], start_ns: int, end_ns: int) -> dict:
    """Audible onset in one receiver speech interval, with its stale head.

    A sentence can open with the previous line's tail drain: frames the receiver
    still holds whose RTP pts belongs to the previous grid. aiortc
    (JitterBuffer capacity=16, prefetch=4) replays them before this sentence's
    packets, so 0.02-0.32 s of the previous line's silence sits inside this
    interval's clock. That silence is not this response's audio: onset is the
    first audible sample, ``head_ns`` reports the stale playout so callers
    charge latency to the response itself, and ``speech_start_to_first_audible``
    keeps the raw interval visible.

    Attribution: RTP pts decides which frames belong to this sentence when every
    frame in the interval carries one (the stale head ends at the grid jump).
    Otherwise the contiguous inaudible prefix is the head (drain frames have
    rms==0 and no sample above the threshold).
    """
    span = [f for f in frames if start_ns <= f["received_ns"] < end_ns]

    onset = None
    for f in span:
        sample = f.get("first_above_threshold_sample")
        rate = f.get("sample_rate") or 0
        if sample is None or rate <= 0 or not 0 <= sample < (f.get("samples") or 0):
            continue
        candidate = f["received_ns"] + round(sample / rate * 1e9)
        if candidate < end_ns:
            onset = candidate
            break

    pts_ok = bool(span) and all(
        isinstance(f.get("pts"), int) and (f.get("sample_rate") or 0) > 0 for f in span)
    head, head_pts = [], "none"
    if pts_ok:
        prev = None
        for index, f in enumerate(span):
            if prev is not None:
                ticks = round(_frame_seconds(prev) * prev["sample_rate"])
                if (f["pts"] - prev["pts"]) % RTP_TIMESTAMP_MODULUS > ticks:
                    head, head_pts = span[:index], "previous_grid"
                    break
            prev = f
        else:
            head_pts = "current_grid"
    else:
        prefix = []
        for f in span:
            if not _silent_frame(f):
                break
            prefix.append(f)
        if prefix:
            head, head_pts = prefix, "unknown"

    head_ns = 0
    if head:
        head_ns = int(round(head[-1]["received_ns"] - start_ns + _frame_seconds(head[-1]) * 1e9))
    return {"onset_ns": onset, "head_ns": head_ns, "head_frames": len(head), "head_pts": head_pts}


def _pcm_response_evidence(cap, feed_epoch, host_log, transcript):
    """Attribute an onset only inside a unique, closed receiver speech interval."""
    feed = int(cap["feed_sent_ns"])
    def to_ns(epoch):
        return feed + round((float(epoch) - feed_epoch) * 1e9)

    by_id = {}
    for mark in cap.get("speech_events") or []:
        tid = mark.get("_trace_id")
        if tid and mark.get("status") in ("start", "end"):
            by_id.setdefault(tid, []).append(mark)
    intervals = {}
    for tid, marks in by_id.items():
        starts = [m for m in marks if m["status"] == "start"]
        ends = [m for m in marks if m["status"] == "end"]
        if len(starts) == len(ends) == 1:
            a, b = starts[0], ends[0]
            if a["received_ns"] < b["received_ns"]:
                intervals[tid] = (a, b["received_ns"])

    frames = sorted(cap.get("frames") or [], key=lambda f: f["received_ns"])

    # A receiver start for a different trace invalidates the attribution from
    # that point, even if the second trace never delivered an end marker.
    all_starts = [m for m in cap.get("speech_events") or [] if m.get("status") == "start"]
    rows, used, opening = [], set(), None
    for index, log in enumerate(host_log):
        kind, t = log.get("kind"), log.get("t")
        if kind not in ("opening", "answer", "advance", "prompt", "time_check"):
            continue
        prev = [x for x in transcript if t is not None and 0 <= float(t) - float(x["t"]) < 15]
        log_turn = log.get("_turn_id", log.get("turn_id"))
        if log_turn is not None:
            prev = [x for x in prev if str(x.get("turn_id")) == str(log_turn)]
        src = max(prev, key=lambda x: float(x["t"])) if prev and kind != "opening" else None
        src_time = to_ns(src["t"]) if src else feed
        row = {"kind": kind, "final_to_audio_s": None, "speech_start_to_audio_s": None,
               "speech_start_to_first_audible_s": None, "final_to_speech_start_s": None,
               "stale_head_s": None, "stale_head_frames": None, "stale_head_pts": None,
               "onset_missing": False,
               "transcript": ((src or {}).get("text") or "")[:30]}
        if kind != "opening":
            rows.append(row)
        if t is None or (src is None and kind != "opening"):
            continue
        log_id = log.get("_trace_id") or log.get("trace_id")
        turn = log.get("_turn_id", log.get("turn_id", (src or {}).get("turn_id")))
        # Legacy host_log has times rounded to 0.1 s, not trace IDs. It may
        # match only one same-kind bounded marker, never a nearest neighbour.
        next_action = min((to_ns(x["t"]) for x in host_log[index+1:] if x.get("t") is not None),
                          default=float("inf"))
        candidates = []
        for tid, (a, end) in intervals.items():
            start = a["received_ns"]
            mt = a.get("_turn_id")
            if tid in used or (log_id is not None and tid != log_id):
                continue
            if a.get("kind") not in (None, kind) or (turn is not None and mt is not None and str(mt) != str(turn)):
                continue
            identified = log_id is not None or (turn is not None and mt is not None)
            if not identified and (a.get("kind") != kind or start < to_ns(t) - 50_000_000):
                continue
            if start < src_time or (not identified and start >= next_action):
                continue
            # Overlapping marker windows cannot identify the owner of a PCM sample.
            if any(m.get("_trace_id") != tid and start <= m["received_ns"] < end for m in all_starts):
                continue
            if any(k != tid and aa["received_ns"] <= start < ee for k, (aa, ee) in intervals.items()):
                continue
            candidates.append((tid, start, end))
        if len(candidates) != 1:
            continue
        tid, start, end = candidates[0]
        used.add(tid)
        onset_info = _receiver_onset(frames, start, end)
        if onset_info["onset_ns"] is None:
            if kind != "opening":
                row["onset_missing"] = True
            continue
        onset = onset_info["onset_ns"]
        head_ns = onset_info["head_ns"]
        if kind == "opening":
            opening = {"first_audio_s": round((onset - feed) / 1e9, 3)}
        else:
            row.update(
                # 上一句 tail drain 的数字静音停在本句头部（pts 属上句网格、
                # rms==0），不是本句的音频：从首个可听帧起算，并把这段静音
                # 单独报出来，原始区间仍可在 speech_start_to_first_audible_s 看到。
                final_to_audio_s=round((onset - src_time - head_ns) / 1e9, 3),
                speech_start_to_audio_s=round((onset - start - head_ns) / 1e9, 3),
                speech_start_to_first_audible_s=round((onset - start) / 1e9, 3),
                final_to_speech_start_s=round((start - src_time) / 1e9, 3),
                stale_head_s=round(head_ns / 1e9, 3),
                stale_head_frames=onset_info["head_frames"],
                stale_head_pts=onset_info["head_pts"],
            )
    return {"clock": "receiver_monotonic_ns", "opening_from_feed_s": opening,
            "final_to_audio_s": stats(r["final_to_audio_s"] for r in rows),
            "speech_start_to_audio_s": stats(r["speech_start_to_audio_s"] for r in rows),
            "speech_start_to_first_audible_s": stats(r["speech_start_to_first_audible_s"] for r in rows),
            "final_to_speech_start_s": stats(r["final_to_speech_start_s"] for r in rows),
            "stale_head_s": stats(r["stale_head_s"] for r in rows),
            "missing_onset": sum(1 for r in rows if r["onset_missing"]),
            "per_action": rows}


def run_e2e(reps: int = 1) -> dict:
    ensure_idle()
    e2e_dir = MEDIA / "e2e"
    e2e_dir.mkdir(parents=True, exist_ok=True)
    spec = json.loads(BASELINE_SPEC.read_text(encoding="utf-8"))
    agenda_path = e2e_dir / "agenda.json"
    write_json(agenda_path, spec.get("agenda") or [])
    log_offset = LOG_FILE.stat().st_size if LOG_FILE.exists() else 0
    cmd = [
        sys.executable, str(ROOT / "tests/tools/run_host_scenario.py"),
        "--wav", str(BASELINE_WAV), "--out", str(e2e_dir),
        "--server", API, "--agenda", str(agenda_path),
        "--meeting-id", "host-baseline-v1",
        # 门禁不复用舞台页当前节目会话：固定缓存 key 含音色，页面选了别的
        # 音色时复用它会让 E2E-A（全缓存 0.5s）必然 miss。
        "--new-session",
        "--timeout", "240", "--settle", "8",
    ]
    if os.getenv("KUNYU_E2E_REF_AUDIO"):
        cmd += ["--refaudio", os.environ["KUNYU_E2E_REF_AUDIO"]]
    if os.getenv("KUNYU_E2E_PCM_TIMING") == "1":
        cmd.append("--pcm-timing")
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=300)
    run_s = time.perf_counter() - t0
    (e2e_dir / "run.log").write_text(proc.stdout + "\n--- STDERR ---\n" + proc.stderr, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError(f"e2e tool failed rc={proc.returncode}; see {e2e_dir/'run.log'}")
    log_slice = ""
    if LOG_FILE.exists():
        with LOG_FILE.open("rb") as fh:
            fh.seek(log_offset)
            log_slice = fh.read().decode("utf-8", "replace")
    (e2e_dir / "server_log.txt").write_text(log_slice, encoding="utf-8")
    events = parse_server_log(log_slice)
    write_json(e2e_dir / "server_events.json", events)

    bundle = json.loads((e2e_dir / "result.json").read_text(encoding="utf-8"))
    final = bundle.get("final_status") or {}
    brain = final.get("brain") or {}
    wav_t0 = final.get("wav_started_at") or next(
        (p.get("wav_started_at") for p in bundle.get("polls") or [] if p.get("wav_started_at")), None)
    feed_t0 = bundle.get("feed_start_epoch")
    rec_t0 = bundle.get("record_start_epoch")
    transcript = brain.get("transcript") or []
    host_log = brain.get("host_log") or []
    rms = bundle.get("avatar_rms_per_sec") or []

    # ASR final latency + CER per manifest segment.
    matches = []
    for idx, seg in enumerate(spec.get("segments") or []):
        if not wav_t0:
            break
        # Utterances normally final within ~1s of the manifest end. Keep the
        # window tight so the next speaker is not folded into this segment.
        win = [x for x in transcript
               if (wav_t0 + float(seg["start"]) - 0.5) <= float(x.get("t", 0)) <=
               (wav_t0 + float(seg["end"]) + 2.5)]
        if not win:
            continue
        ordered = sorted(win, key=lambda x: float(x.get("t", 0)))
        hyp = "".join(str(x.get("text") or "") for x in ordered).strip()
        sim = similarity(seg.get("text", ""), hyp)
        if sim < 0.30:
            continue
        matches.append({
            "index": idx,
            "ref": seg.get("text", ""),
            "hyp": hyp,
            "similarity": round(sim, 3),
            "latency_s": round(float(ordered[-1]["t"]) - (wav_t0 + float(seg["end"])), 3),
            "cer": round(cer(seg.get("text", ""), hyp)[0], 3),
        })
    # Similarity filters are useful to measure final timing, not accuracy.
    # Score the whole reference and capture once: unmatched phrases, extra
    # recognitions, and wrong text must all count in the reported corpus CER.
    reference = "".join(seg.get("text") or "" for seg in spec.get("segments") or [])
    recognized = "".join(str(x.get("text") or "") for x in sorted(transcript, key=lambda x: x["t"]))
    corpus_cer = cer(reference, recognized)[0] if wav_t0 and normalize_text(reference) else None

    # Decision latency: final transcript -> host action queued.
    decisions = []
    for log in host_log:
        t = log.get("t")
        if not t:
            continue
        prev = [x for x in transcript if float(x.get("t", 0)) <= float(t) and float(t) - float(x.get("t")) < 15]
        if not prev:
            continue
        src = max(prev, key=lambda x: float(x.get("t")))
        decisions.append({
            "kind": log.get("kind"), "text": (log.get("text") or "")[:40],
            "transcript": (src.get("text") or "")[:40],
            "decision_s": round(float(t) - float(src.get("t")), 3),
        })

    # Host first audible after an action (TTS prebuffer + render).
    audible = []
    if rec_t0:
        for log in host_log:
            t = log.get("t")
            epoch, level = _first_audio_after(rms, rec_t0, float(t) + 0.2)
            if epoch is not None:
                audible.append({"kind": log.get("kind"), "first_audio_s": round(epoch - float(t), 3),
                                "rms": round(level, 4)})
    opening = None
    if feed_t0 and rec_t0:
        epoch, level = _first_audio_after(rms, rec_t0, float(feed_t0), threshold=0.008)
        if epoch is not None:
            opening = {"first_audio_s": round(epoch - float(feed_t0), 3), "rms": round(level, 4)}
    response = []
    for log in host_log:
        t = log.get("t")
        prev = [x for x in transcript if float(x.get("t", 0)) <= float(t) and float(t) - float(x.get("t")) < 15]
        if not prev or not rec_t0:
            continue
        src = max(prev, key=lambda x: float(x.get("t")))
        epoch, _ = _first_audio_after(rms, rec_t0, float(t) + 0.2)
        if epoch is not None:
            response.append({
                "kind": log.get("kind"),
                "transcript": (src.get("text") or "")[:30],
                "final_to_first_audio_s": round(epoch - float(src.get("t")), 3),
            })

    # Speech-line latency from the server log: say -> TTS first sound -> render chunk.
    speech = []
    says = [e for e in events if e.get("kind") == "say"]
    cache = [(e["t"], m.group(1), m.group(2)) for e in events if
             (m := re.match(r"\[RemoteM150\] cache (hit|miss) kind=(\S+) chars=\d+", e.get("msg", "")))]
    for index, say in enumerate(says):
        t_say = float(say["t"])
        # A renderer record emitted by a later line is never this line's sound.
        stop = float(says[index + 1]["t"]) if index + 1 < len(says) else float("inf")
        prior = float(says[index - 1]["t"]) if index else float("-inf")
        outcomes = [(status, kind) for t, status, kind in cache if prior < t <= t_say]
        if outcomes == [("hit", say.get("say_kind"))]:
            continue
        tts = next((e for e in events if e.get("kind") == "tts_first_sound"
                    and t_say <= float(e["t"]) < min(t_say + 12, stop)), None)
        render = next((e for e in events if tts and e.get("kind") == "render_chunk"
                       and max(t_say, float(tts["t"]) - 0.2) <= float(e["t"]) < min(float(tts["t"]) + 15, stop)
                       and e.get("is_start") == "True"), None)
        prev = [e for e in events if e.get("kind") == "transcript"
                and float(e["t"]) <= t_say and t_say - float(e["t"]) < 12]
        src = max(prev, key=lambda e: float(e["t"])) if prev else None
        speech.append({
            "kind": say.get("say_kind"),
            "say_epoch": round(t_say, 3),
            "text": (say.get("text") or "")[:40],
            "say_to_tts_first_s": round(float(tts["t"]) - t_say, 3) if tts else None,
            "tts_first_sound_s": round(float(tts["value"]), 3) if tts else None,
            "say_to_audio_s": round(float(render["t"]) - t_say, 3) if render else None,
            "final_to_audio_s": round(float(render["t"]) - float(src["t"]), 3) if src and render else None,
            "render_chunk_s": (render or {}).get("render"),
        })
    opening_speech = next((x for x in speech if x["kind"] == "opening"), None)
    pcm_audio = None
    cap = bundle.get("pcm_capture") or {}
    if cap.get("feed_sent_ns") is not None and feed_t0 is not None:
        pcm_audio = _pcm_response_evidence(cap, float(feed_t0), host_log, transcript)

    # Server-side stage stats.
    tts_first = [e["value"] for e in events if e.get("kind") == "tts_first_sound"]
    tts_first_chunk = [e["value"] for e in events if e.get("kind") == "tts_first_chunk"]
    tts_wall = [e["wall"] for e in events if e.get("kind") == "tts_done"]
    tts_audio = [e["audio"] for e in events if e.get("kind") == "tts_done"]
    render = [e["render"] for e in events if e.get("kind") == "render_chunk"]
    asr_infer = [e["latency"] for e in events if e.get("kind") == "asr_infer"]

    return {
        "run_s": round(run_s, 2),
        "wav_s": sf.info(str(BASELINE_WAV)).duration,
        "sessionid": bundle.get("sessionid"),
        "feed_start_epoch": feed_t0,
        "wav_start_epoch": wav_t0,
        "record_start_epoch": rec_t0,
        "transcript_count": len(transcript),
        "host_log_count": len(host_log),
        "host_actions": [{"kind": x.get("kind"), "text": (x.get("text") or "")[:50]}
                         for x in host_log],
        "minutes_path": brain.get("minutes_path"),
        "asr": {
            "matched_segments": len(matches),
            "cer": round(corpus_cer, 4) if corpus_cer is not None else None,
            "final_latency_s": stats([m["latency_s"] for m in matches]),
            "per_segment": matches,
            "server_infer_s": stats(asr_infer),
        },
        "host_decision": {
            "decision_s": stats([d["decision_s"] for d in decisions]),
            "per_action": decisions,
        },
        "host_audio": {
            "opening_first_audio": opening,
            "first_audio_after_action_s": stats([x["first_audio_s"] for x in audible]),
            "per_action": audible,
        },
        "response": {
            "final_to_first_audio_s": stats([x["final_to_first_audio_s"] for x in response]),
            "per_action": response,
        },
        "host_speech": {
            "per_line": speech,
            "say_to_tts_first_s": stats([x["say_to_tts_first_s"] for x in speech]),
            "say_to_audio_s": stats([x["say_to_audio_s"] for x in speech]),
            "final_to_audio_s": (pcm_audio or {}).get("final_to_audio_s") or stats(
                [x["final_to_audio_s"] for x in speech if x.get("final_to_audio_s") is not None]),
            "opening": opening_speech,
            # 没有 PCM 直采时用录屏 RMS 的客户端时钟测量（同一时钟，不混日志时区）。
            "opening_from_feed_s": ((pcm_audio or {}).get("opening_from_feed_s") or {}).get("first_audio_s")
                if pcm_audio else ((opening or {}).get("first_audio_s") if opening else None),
        },
        "pcm_audio": pcm_audio,
        "server_tts": {
            "first_chunk_s": stats(tts_first_chunk),
            "first_sound_s": stats(tts_first),
            "wall_s": stats(tts_wall),
            "audio_s": stats(tts_audio),
            "supply_ratio": stats([a / w for a, w in zip(tts_audio, tts_wall) if w]),
        },
        "server_render": {
            "chunk_render_s": stats(render),
            "chunks": len(render),
        },
        "server_events": {"tts_done": len(tts_wall), "render_chunks": len(render),
                          "asr_infers": len(asr_infer)},
        "artifact_dir": str(e2e_dir.relative_to(ROOT)),
    }


# ── report ────────────────────────────────────────────────────────


def build_summary(env: dict, results: dict) -> str:
    lines = ["# 鲲语 150 性能基线", "",
             f"- 生成时间：{env.get('created_at')}",
             f"- 版本：`{env.get('version_file')}`",
             f"- 主机/架构：{env.get('host')} / {env.get('arch')} / {env.get('kernel')}",
             f"- 配置：ASR `{ASR_URL}`，TTS `{TTS_URL}`，LLM `{LLM_URL}`，Render `{RENDER_URL}`",
             ""]

    asr = results.get("asr") or {}
    batch = asr.get("batch") or {}
    if batch:
        lines += ["## ASR（SenseVoice int8，18800）", "",
                  "| 指标 | 值 |", "|---|---|",
                  f"| 单次请求延迟 p50 / p90 | {s(batch['latency_s'].get('p50', 0))} / {s(batch['latency_s'].get('p90', 0))} |",
                  f"| RTF（延迟/音频时长）p50 | {batch['rtf'].get('p50')} |",
                  f"| 吞吐（音频秒/墙钟秒） | {batch.get('throughput_audio_x_realtime')}x |",
                  f"| CER（基线会议 15 段） | {batch.get('cer')} |",
                  f"| VAD 600ms + 推理：说完→final | {s((asr.get('streaming_vad') or {}).get('last_voice_to_final_s', {}).get('p50', 0))} |",
                  ""]

    tts = results.get("tts") or {}
    agg = tts.get("aggregate") or {}
    if agg:
        lines += ["## TTS（Qwen3-TTS 1.7B，8002）", "",
                  "| 指标 | 值 |", "|---|---|",
                  f"| 首字节 TTFB p50 | {s(agg['ttfb_s'].get('p50', 0))} |",
                  f"| 首个音频样本 p50 | {s(agg['first_audio_s'].get('p50', 0))} |",
                  f"| 预缓冲 {(tts.get('request') or {}).get('prebuffer_sec')}s 就绪 p50 | {s(agg['prebuffer_ready_s'].get('p50', 0))} |",
                  f"| 整句合成完成 p50 | {s(agg['total_s'].get('p50', 0))} |",
                  f"| 供给比（音频秒/墙钟秒）p50 | {agg['supply_ratio'].get('p50')}x |",
                  f"| 最大块间空档 p90 | {s(agg['max_chunk_gap_s'].get('p90', 0))} |",
                  ""]

    llm = results.get("llm") or {}
    lagg = llm.get("aggregate") or {}
    if lagg:
        lines += ["## LLM（qwen4-35b，18010）", "",
                  "| 指标 | 值 |", "|---|---|",
                  f"| 首 token p50 | {s(lagg['ttft_s'].get('p50', 0))} |",
                  f"| 整段回答 p50 | {s(lagg['total_s'].get('p50', 0))} |",
                  f"| 输出 token/s p50 | {lagg['tokens_per_s'].get('p50')} |",
                  ""]

    render = results.get("render") or {}
    ragg = render.get("aggregate") or {}
    if ragg:
        lines += ["## Avatar 渲染（MuseTalk，18830）", "",
                  "| 指标 | 值 |", "|---|---|",
                  f"| 4s 语音渲染延迟 p50 | {s(ragg['latency_s'].get('p50', 0))} |",
                  f"| 渲染 RTF（延迟/音频时长）p50 | {ragg['rtf'].get('p50')} |",
                  ""]

    e2e = results.get("e2e") or {}
    if e2e:
        e = e2e.get("asr") or {}
        d = (e2e.get("host_decision") or {}).get("decision_s") or {}
        hs = e2e.get("host_speech") or {}
        r = hs.get("final_to_audio_s") or {}
        lines += ["## 端到端（166s 双人会议，真实 WebRTC）", "",
                  "| 指标 | 值 |", "|---|---|",
                  f"| 总运行时长 | {s(e2e.get('run_s', 0))} |",
                  f"| 转写条数 / 主持动作 | {e2e.get('transcript_count')} / {e2e.get('host_log_count')} |",
                  f"| ASR 服务端推理 p50 | {s((e.get('server_infer_s') or {}).get('p50', 0))} |",
                  f"| ASR CER（匹配段） | {e.get('cer')} |",
                  f"| 转写 final→主持动作入队 p50 | {s(d.get('p50', 0))} |",
                  f"| 动作入队→主持人首声 p50 | {s((hs.get('say_to_audio_s') or {}).get('p50', 0))} |",
                  f"| **用户说完→主持人首声 p50** | **{s(r.get('p50', 0))}** |",
                  f"| 开场首声（feed→首个音频） | {s(hs.get('opening_from_feed_s', 0))} |",
                  ""]

    lines += ["## 基线用途与复现", "",
              "所有原始测量在 `tests/baseline/<run>/*.json`，媒体/日志在 `meeting_host/baseline/<run>/`。",
              "复现：`venv/bin/python scripts/bench_baseline.py all --run <name>`。",
              "优化时按上表逐项对比，禁止只报单句最快值；统一用 p50/p90 和同一测试集。", ""]
    return "\n".join(lines) + "\n"


# ── main ──────────────────────────────────────────────────────────


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("components", nargs="?", default="all",
                        help="all or comma list: asr,tts,llm,render,e2e")
    parser.add_argument("--run", default=datetime.now().strftime("%Y%m%d_full"))
    parser.add_argument("--reps", type=int, default=0, help="override reps per component")
    args = parser.parse_args()

    global REPORT, MEDIA
    REPORT = ROOT / "tests/baseline" / args.run
    MEDIA = ROOT / "meeting_host/baseline" / args.run
    REPORT.mkdir(parents=True, exist_ok=True)
    MEDIA.mkdir(parents=True, exist_ok=True)

    components = ["asr", "tts", "llm", "render", "e2e"] if args.components == "all" else \
        [x.strip() for x in args.components.split(",") if x.strip()]

    global ENV_CACHE
    env = current_env()
    write_json(REPORT / "env.json", env)
    print(f"[bench] run={args.run} report={REPORT} media={MEDIA}")
    print(f"[bench] components={components}")

    results = {}
    for name in components:
        print(f"[bench] {name}: start")
        t0 = time.perf_counter()
        try:
            if name == "asr":
                results[name] = run_asr(reps=max(1, args.reps or 2))
            elif name == "tts":
                results[name] = run_tts(reps=max(1, args.reps or 3))
            elif name == "llm":
                results[name] = run_llm(reps=max(1, args.reps or 2))
            elif name == "render":
                ensure_idle()
                results[name] = run_render(reps=max(1, args.reps or 3))
            elif name == "e2e":
                results[name] = run_e2e()
            else:
                print(f"[bench] unknown component {name}; skip")
                continue
            write_json(REPORT / f"{name}.json", results[name])
            print(f"[bench] {name}: done in {time.perf_counter() - t0:.1f}s")
        except Exception as exc:
            results[name] = {"error": str(exc), "traceback": traceback.format_exc()}
            write_json(REPORT / f"{name}.json", results[name])
            print(f"[bench] {name}: FAILED: {exc}")
            if name == "e2e":
                break

    aggregate = {"run": args.run, "env": env, "results": results}
    write_json(REPORT / "baseline.json", aggregate)
    tts_result = results.get("tts") if isinstance(results.get("tts"), dict) else None
    recorded_voice = (tts_result or {}).get("request", {}).get("voice")
    if not recorded_voice:
        try:
            recorded_voice = baseline_voice(read_config())
        except Exception:
            recorded_voice = None
    meta = write_baseline_meta(REPORT, recorded_voice)
    print(f"[bench] baseline voice: {meta.get('voice') or 'unknown'}")
    (REPORT / "summary.md").write_text(build_summary(env, results), encoding="utf-8")
    print(f"[bench] summary: {REPORT/'summary.md'}")
    return 0 if not any(v.get("error") for v in results.values() if isinstance(v, dict)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
