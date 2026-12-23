#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""固定缓存构建的「流式 TTS ∥ 分片渲染」流水线（2026-12-23）。

串行现状：TTS 整段完成 → 16k 重采样 → 一次 /render → 写缓存（25s 台词 ≈ 28.5s）。
流水线：TTS 边生成边把凑满 4s 的音频交给渲染服务（卡2 与卡6 并行），最后把各片视频
**直接拼接（-c copy，不二次编码）**并混入整段音频（25s 台词 ≈ 18–19s）。

约定与边界：
  * 只用于固定缓存（离线）构建；线上实时链路（avatars/remote_m150_avatar.py）本来就分片渲染。
  * 分片头与实时链路一致：``X-Render-Start-Frame``（源素材 25fps 帧号）+
    ``X-Render-Audio-Offset-Ms``（前置上下文毫秒，服务端只当上下文、不出帧）。
  * 音频只在最后整段重采样一次 → 成片音轨无接缝；分片用的是带上下文的窗口，边界失真落在丢弃区。
  * 任一分片失败 / 无 ffmpeg → 回退「整段一次 /render」，保留完整音频，不重新 TTS。
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor

SAMPLE_RATE = 16000
SRC_SR = 24000            # Qwen3-TTS 输出采样率
SOURCE_FPS = 25           # 渲染素材帧率（与 remote_m150_avatar.SOURCE_FPS 一致）
CHUNK_SEC = float(os.getenv("KUNYU_FIXED_CACHE_CHUNK_SEC", "4.0") or 4.0)
CONTEXT_SEC = float(os.getenv("KUNYU_FIXED_CACHE_CONTEXT_SEC", "0.2") or 0.2)
MIN_TAIL_SEC = float(os.getenv("KUNYU_FIXED_CACHE_MIN_TAIL_SEC", "0.6") or 0.6)
RENDER_WORKERS = int(os.getenv("KUNYU_FIXED_CACHE_RENDER_WORKERS", "2") or 2)
#: 首片更短 → 第一帧更早出来（其余片仍是 CHUNK_SEC）
FIRST_CHUNK_SEC = float(os.getenv("KUNYU_FIXED_CACHE_FIRST_CHUNK_SEC", "2.0") or 2.0)


class PipelineCancelled(RuntimeError):
    """The caller superseded/cancelled this build while it was waiting."""


def _wait_for_live_idle(cancel_event=None) -> bool:
    """Background pre-warm waits for live TTS to finish (never competes with it)."""
    try:
        from tts import activity
    except Exception:  # noqa: BLE001 - pipeline remains usable standalone
        return True
    return activity.wait_for_live_idle(cancel_event=cancel_event)


def render_urls(primary: str = "", probe: bool = True, timeout: float = 1.5) -> list:
    """可用渲染端点列表。

    来源：``KUNYU_FIXED_CACHE_RENDER_URLS``（逗号分隔，可多实例）优先，否则用主端点。
    ``probe=True`` 时先探 ``/health``，把不可用的端点剔掉（迁移到单渲染实例的机器上
    也不会把分片发进黑洞）；全都不通时退回主端点，让正常报错/回退链路处理。
    """
    raw = os.getenv("KUNYU_FIXED_CACHE_RENDER_URLS", "").strip()
    urls = [u.strip().rstrip("/") for u in raw.split(",") if u.strip()]
    if not urls and primary:
        urls = [primary.rstrip("/")]
    if not probe or not urls:
        return urls
    import requests
    live = []
    for u in urls:
        try:
            if requests.get(f"{u}/health", timeout=timeout).status_code == 200:
                live.append(u)
        except Exception:  # noqa: BLE001
            pass
    return live or urls[:1]


def plan_chunks(total_samples: int, sample_rate: int = SAMPLE_RATE,
                chunk_sec: float = CHUNK_SEC, min_tail_sec: float = MIN_TAIL_SEC):
    """[0, total) 切成 [(start, end)]；尾片短于 min_tail_sec 就并进前一片。"""
    step = max(1, int(chunk_sec * sample_rate))
    spans, i = [], 0
    while i < total_samples:
        spans.append((i, min(total_samples, i + step)))
        i += step
    if len(spans) >= 2 and (spans[-1][1] - spans[-1][0]) < int(min_tail_sec * sample_rate):
        spans[-2] = (spans[-2][0], spans[-1][1])
        spans.pop()
    return spans


def chunk_headers(start_sample: int, context_samples: int,
                  sample_rate: int = SAMPLE_RATE, source_fps: int = SOURCE_FPS) -> dict:
    headers = {"Content-Type": "application/octet-stream",
               "X-Render-Start-Frame": str(max(0, start_sample * source_fps // sample_rate))}
    if context_samples > 0:
        headers["X-Render-Audio-Offset-Ms"] = str(context_samples * 1000 // sample_rate)
    return headers


def pcm16_wav(samples, sample_rate: int = SAMPLE_RATE) -> bytes:
    import numpy as np
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def resample(samples, sr_in: int, sr_out: int = SAMPLE_RATE):
    import numpy as np
    import resampy
    arr = np.asarray(samples, dtype=np.float32)
    if sr_in == sr_out or arr.size == 0:
        return arr
    return resampy.resample(arr, sr_orig=sr_in, sr_new=sr_out).astype(np.float32)


def stream_tts_16k(text: str, tts_server: str, voice: str, language: str,
                   task_type: str, initial_frames: int, timeout: float,
                   on_chunk=None, chunk_sec: float = CHUNK_SEC,
                   context_sec: float = CONTEXT_SEC, cancel_event=None):
    """读一次流式 TTS；凑满 chunk_sec 就把 (start16, end16, 片段16k, 上下文16k) 回调出去。

    返回整段 16k float32 音频（只重采样一次，无接缝）。
    """
    import numpy as np
    import requests
    body = {"input": text, "voice": voice, "response_format": "wav", "speed": 1.0,
            "language": language, "task_type": task_type, "stream": True,
            "stream_format": "audio"}
    if initial_frames and initial_frames > 0:
        body["initial_codec_chunk_frames"] = initial_frames

    header_skip = 44                 # vllm-omni 流式 wav：44 字节头 + s16le 单声道
    header_remaining = header_skip
    pending = bytearray()
    pcm24_parts = []
    total24 = 0
    # 分片边界放在 24k 采样域（96000 = 4.0s，能被 3 整除 → 16k 侧正好 64000）
    step24 = max(3, int(chunk_sec * SRC_SR) // 3 * 3)
    first_step24 = max(3, int(min(FIRST_CHUNK_SEC, chunk_sec) * SRC_SR) // 3 * 3)
    min_tail24 = max(3, int(MIN_TAIL_SEC * SRC_SR) // 3 * 3)
    ctx24 = max(0, int(context_sec * SRC_SR) // 3 * 3)
    dispatched24 = 0

    def _slice_and_emit(end24: int):
        nonlocal dispatched24
        start24 = dispatched24
        lo = max(0, start24 - ctx24)
        win = np.concatenate(pcm24_parts)[lo:end24] if pcm24_parts else np.zeros(0, np.float32)
        s16 = resample(win, SRC_SR)
        ctx16 = (start24 - lo) * SAMPLE_RATE // SRC_SR
        tail16 = (end24 - start24) * SAMPLE_RATE // SRC_SR
        seg = s16[ctx16:ctx16 + tail16]
        ctx = s16[:ctx16]
        if on_chunk is not None and seg.size:
            on_chunk(start24 * SAMPLE_RATE // SRC_SR, end24 * SAMPLE_RATE // SRC_SR, seg, ctx)
        dispatched24 = end24

    if not _wait_for_live_idle(cancel_event):
        raise PipelineCancelled("superseded")
    cancelled = lambda: cancel_event is not None and cancel_event.is_set()
    if cancelled():
        raise PipelineCancelled("superseded")
    with requests.post(f"{tts_server.rstrip('/')}/v1/audio/speech", json=body,
                      stream=True, timeout=(5, timeout)) as resp:
        resp.raise_for_status()
        for raw in resp.iter_content(chunk_size=None):
            if not raw:
                continue
            pending.extend(raw)
            if header_remaining:
                drop = min(header_remaining, len(pending))
                del pending[:drop]
                header_remaining -= drop
                if header_remaining or not pending:
                    continue
            usable = len(pending) // 2 * 2
            if not usable:
                continue
            payload = np.frombuffer(bytes(pending[:usable]),
                                    dtype="<i2").astype(np.float32) / 32768.0
            del pending[:usable]
            pcm24_parts.append(payload)
            total24 += payload.size
            if cancel_event is not None and cancel_event.is_set():
                raise PipelineCancelled("superseded")
            while total24 - dispatched24 >= (
                    (first_step24 if dispatched24 == 0 else step24) + min_tail24):
                _slice_and_emit(dispatched24 + (first_step24 if dispatched24 == 0 else step24))
    if total24 > dispatched24:
        if cancelled():
            raise PipelineCancelled("superseded")
        _slice_and_emit(total24)
    if cancelled():
        raise PipelineCancelled("superseded")
    full24 = np.concatenate(pcm24_parts) if pcm24_parts else np.zeros(0, np.float32)
    return resample(full24, SRC_SR)


def split_sentences(text: str, fine: bool = False) -> list:
    """按自然停顿切句并保留标点；<8 字的碎片并入前一句。

    ``fine=True`` 时再按「，、：」细分（并行更均衡，但会在逗号处新起一句，
    语气连续性需人工试听，故默认关闭；开关 KUNYU_FIXED_CACHE_SPLIT_FINE）。
    """
    pat = (r"[^。！？；!?;，、：,]+[。！？；!?;，、：,]?" if fine
           else r"[^。！？；!?;]+[。！？；!?;]?")
    parts = [p.strip() for p in re.findall(pat, text) if p.strip()]
    merged = []
    for p in parts:
        if merged and len(merged[-1]) < 8:
            merged[-1] += p
        else:
            merged.append(p)
    return merged or [text]


def concat_chunks(chunk_paths: list, audio16k, out_path: str) -> int:
    """视频流拷贝拼接（不二次编码）+ 混入整段音频；返回 mp4 字节数。"""
    if not chunk_paths or not shutil.which("ffmpeg"):
        raise RuntimeError("no chunks or ffmpeg missing")
    workdir = os.path.dirname(chunk_paths[0])
    listfile = os.path.join(workdir, "concat.txt")
    with open(listfile, "w", encoding="utf-8") as fh:
        for p in chunk_paths:
            fh.write("file '%s'\n" % os.path.abspath(p))
    video_only = os.path.join(workdir, "video_only.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
                    "-i", listfile, "-c", "copy", video_only],
                   check=True, capture_output=True)
    wav_path = os.path.join(workdir, "audio16k.wav")
    with open(wav_path, "wb") as fh:
        fh.write(pcm16_wav(audio16k))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", video_only, "-i", wav_path,
                    "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "128k", "-shortest", out_path],
                   check=True, capture_output=True)
    return os.path.getsize(out_path)


def synth_and_render(text: str, *, tts_server: str, voice: str, language: str = "Chinese",
                     task_type: str = "Base", initial_frames: int = 12,
                     render_url: str = "http://127.0.0.1:18830", timeout: float = 180.0,
                     chunk_sec: float = CHUNK_SEC, workers: int = RENDER_WORKERS,
                     cancel_event=None) -> dict:
    import numpy as np
    import requests

    import time
    _rr_lock = threading.Lock()
    _rr = {"n": 0}
    t0 = time.perf_counter()
    workdir = tempfile.mkdtemp(prefix="fixed-cache-pipe-")
    futures = []           # [(start16, future_of_mp4_path)]
    chunk_times = []
    urls = render_urls(render_url) or [render_url.rstrip("/")]
    pool = ThreadPoolExecutor(max_workers=max(1, workers))
    cancelled = lambda: cancel_event is not None and cancel_event.is_set()

    def _render_chunk(idx, start16, end16, seg, ctx):
        if cancelled():
            raise PipelineCancelled("superseded")
        hdr = chunk_headers(start16, ctx.size)
        body = pcm16_wav(np.concatenate([ctx, seg]) if ctx.size else seg)
        with _rr_lock:
            url = urls[_rr["n"] % len(urls)]
            _rr["n"] += 1
        t1 = time.perf_counter()
        r = requests.post(f"{url}/render", data=body, headers=hdr,
                          timeout=(5, 120))
        if cancelled():
            raise PipelineCancelled("superseded")
        if r.status_code != 200 or not r.content:
            raise RuntimeError(f"render HTTP {r.status_code}: {r.text[:160]}")
        path = os.path.join(workdir, f"chunk{idx:03d}.mp4")
        with open(path, "wb") as fh:
            fh.write(r.content)
        chunk_times.append(round(time.perf_counter() - t1, 2))
        return path

    def on_chunk(start16, end16, seg, ctx):
        idx = len(futures)
        futures.append((start16, pool.submit(
            _render_chunk, idx, start16, end16, seg, ctx)))

    try:
        audio16k = stream_tts_16k(text, tts_server, voice, language, task_type,
                                  initial_frames, timeout, on_chunk=on_chunk,
                                  chunk_sec=chunk_sec, cancel_event=cancel_event)
        if cancelled():
            raise PipelineCancelled("superseded")
        t_tts = time.perf_counter() - t0
        mp4_path = os.path.join(workdir, "final.mp4")
        stats = {"render_urls": len(urls), "tts_and_dispatch_s": round(t_tts, 2),
                 "chunks": len(futures),
                 "chunk_render_s": chunk_times, "audio_sec": round(audio16k.size / SAMPLE_RATE, 2)}
        try:
            paths = [f.result() for _, f in sorted(futures, key=lambda x: x[0])]
            if cancelled():
                raise PipelineCancelled("superseded")
            concat_chunks(paths, audio16k, mp4_path)
            stats["pipelined"] = True
            stats["concat_s"] = round(time.perf_counter() - t0 - t_tts, 2)
            stats["total_s"] = round(time.perf_counter() - t0, 2)
        except PipelineCancelled:
            raise
        except Exception as exc:                       # 任何分片问题 → 整段兜底（不重跑 TTS）
            if cancelled():
                raise PipelineCancelled("superseded")
            stats["pipelined"] = False
            stats["fallback"] = str(exc)[:200]
            fallback_ok = False
            last_err = ""
            for url in urls or [render_url.rstrip("/")]:
                if cancelled():
                    raise PipelineCancelled("superseded")
                r = requests.post(f"{url}/render", data=pcm16_wav(audio16k),
                                  headers={"Content-Type": "application/octet-stream"},
                                  timeout=(5, 120))
                if r.status_code == 200 and r.content:
                    with open(mp4_path, "wb") as fh:
                        fh.write(r.content)
                    fallback_ok = True
                    break
                last_err = f"render fallback HTTP {r.status_code}: {r.text[:160]}"
            if not fallback_ok:
                raise RuntimeError(last_err or "render fallback failed")
            stats["total_s"] = round(time.perf_counter() - t0, 2)
        pool.shutdown(wait=True)
        with open(mp4_path, "rb") as fh:
            mp4 = fh.read()
        return {"audio16k": audio16k, "mp4": mp4, "stats": stats}
    finally:
        try:
            # Never remove the workdir or release the caller's slot while a
            # cancelled render/TTS worker is still active inside it.
            pool.shutdown(wait=True, cancel_futures=True)
        except Exception:
            pass
        shutil.rmtree(workdir, ignore_errors=True)


def _sentence_audio(part, tts_server, voice, language, task_type, initial_frames,
                    timeout, chunk_sec, cancel_event=None):
    """单句一次流式请求 → 整段 16k 音频（句子内部不再分片下发）。"""
    return stream_tts_16k(part, tts_server, voice, language, task_type, initial_frames,
                          timeout, on_chunk=None, chunk_sec=chunk_sec,
                          cancel_event=cancel_event)


def synth_and_render_split(text: str, *, tts_server: str, voice: str,
                           language: str = "Chinese", task_type: str = "Base",
                           initial_frames: int = 12, render_url: str = "http://127.0.0.1:18830",
                           timeout: float = 180.0, chunk_sec: float = CHUNK_SEC,
                           workers: int = 4, cancel_event=None) -> dict:
    """分句并行 TTS + 顺序分片渲染（方案 C/D + 流水线）。

    各句并发合成；主线程按原句序号收齐（保证顺序），把连续音频切成 4s 片交渲染
    （第 1 句一完成就开始渲染，不等长句），最后直拼视频并混入整段音频。
    """
    import numpy as np
    import requests

    fine = os.getenv("KUNYU_FIXED_CACHE_SPLIT_FINE", "0").strip().lower() in ("1", "true", "on", "yes")
    parts = split_sentences(text, fine=fine)
    if len(parts) <= 1 or workers <= 1:
        return synth_and_render(text, tts_server=tts_server, voice=voice, language=language,
                                task_type=task_type, initial_frames=initial_frames,
                                render_url=render_url, timeout=timeout, chunk_sec=chunk_sec,
                                cancel_event=cancel_event)

    t0 = time.perf_counter()
    workdir = tempfile.mkdtemp(prefix="fixed-cache-split-")
    step = max(1, int(chunk_sec * SAMPLE_RATE))
    ctxn = max(0, int(CONTEXT_SEC * SAMPLE_RATE))
    min_tail = max(1, int(MIN_TAIL_SEC * SAMPLE_RATE))
    cancelled = lambda: cancel_event is not None and cancel_event.is_set()
    pool = ThreadPoolExecutor(max_workers=max(1, RENDER_WORKERS))
    lock = threading.Condition()
    results = {}
    chunk_times = []
    counter = {"n": 0, "rr": 0}
    rendered = []
    urls = render_urls(render_url) or [render_url.rstrip("/")]

    def _render(start16, seg, ctx):
        if cancelled():
            raise PipelineCancelled("superseded")
        body = pcm16_wav(np.concatenate([ctx, seg]) if ctx.size else seg)
        with lock:
            url = urls[counter["rr"] % len(urls)]
            counter["rr"] = counter["rr"] + 1
        t1 = time.perf_counter()
        r = requests.post(f"{url}/render", data=body,
                          headers=chunk_headers(start16, ctx.size), timeout=(5, 120))
        if cancelled():
            raise PipelineCancelled("superseded")
        if r.status_code != 200 or not r.content:
            raise RuntimeError(f"render HTTP {r.status_code}: {r.text[:160]}")
        with lock:
            idx = counter["n"]
            counter["n"] += 1
        path = os.path.join(workdir, f"chunk{idx:03d}.mp4")
        with open(path, "wb") as fh:
            fh.write(r.content)
        with lock:
            chunk_times.append(round(time.perf_counter() - t1, 2))
        return path

    def _synth(i, part):
        try:
            audio = _sentence_audio(part, tts_server, voice, language, task_type,
                                    initial_frames, timeout, chunk_sec,
                                    cancel_event=cancel_event)
        except Exception as exc:  # noqa: BLE001
            audio = exc
        with lock:
            results[i] = audio
            lock.notify_all()

    audio_parts = []

    def _dispatcher():
        buffered = np.zeros(0, dtype=np.float32)
        tail = np.zeros(0, dtype=np.float32)
        start16 = 0
        for next_i in range(len(parts)):
            with lock:
                while next_i not in results:
                    if cancelled():
                        raise PipelineCancelled("superseded")
                    lock.wait(0.5)
                got = results.pop(next_i)
            if isinstance(got, Exception):
                raise got
            if cancelled():
                raise PipelineCancelled("superseded")
            audio_parts.append(got)
            buffered = np.concatenate([buffered, got]) if buffered.size else got
            # Hold back MIN_TAIL_SEC so the final render request never gets a
            # sub-0.2s tail (render service rejects it with HTTP 500).
            while buffered.size >= step + min_tail:
                seg = buffered[:step]
                buffered = buffered[step:]
                rendered.append(pool.submit(_render, start16, seg, tail))
                tail = seg[-ctxn:] if ctxn else np.zeros(0, dtype=np.float32)
                start16 += step
        if buffered.size:
            rendered.append(pool.submit(_render, start16, buffered, tail))
        return start16

    try:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as tts_pool:
            futs = [tts_pool.submit(_synth, i, p) for i, p in enumerate(parts)]
            _dispatcher()
            for f in futs:
                if cancelled():
                    raise PipelineCancelled("superseded")
                f.result()
        if cancelled():
            raise PipelineCancelled("superseded")

        audio16k = np.concatenate(audio_parts) if audio_parts else np.zeros(0, dtype=np.float32)
        t_tts = time.perf_counter() - t0
        mp4_path = os.path.join(workdir, "final.mp4")
        stats = {"split_workers": workers, "render_urls": len(urls),
                 "parts": [len(p) for p in parts],
                 "tts_and_dispatch_s": round(t_tts, 2), "chunks": len(rendered),
                 "chunk_render_s": chunk_times,
                 "audio_sec": round(audio16k.size / SAMPLE_RATE, 2)}
        try:
            paths = [f.result() for f in rendered]
            if cancelled():
                raise PipelineCancelled("superseded")
            concat_chunks(paths, audio16k, mp4_path)
            stats["pipelined"] = True
            stats["total_s"] = round(time.perf_counter() - t0, 2)
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            if cancelled():
                raise PipelineCancelled("superseded")
            stats["pipelined"] = False
            stats["fallback"] = str(exc)[:200]
            fallback_ok = False
            last_err = ""
            for url in urls or [render_url.rstrip("/")]:
                if cancelled():
                    raise PipelineCancelled("superseded")
                r = requests.post(f"{url}/render", data=pcm16_wav(audio16k),
                                  headers={"Content-Type": "application/octet-stream"},
                                  timeout=(5, 120))
                if r.status_code == 200 and r.content:
                    with open(mp4_path, "wb") as fh:
                        fh.write(r.content)
                    fallback_ok = True
                    break
                last_err = f"render fallback HTTP {r.status_code}: {r.text[:160]}"
            if not fallback_ok:
                raise RuntimeError(last_err or "render fallback failed")
            stats["total_s"] = round(time.perf_counter() - t0, 2)
        pool.shutdown(wait=True)
        with open(mp4_path, "rb") as fh:
            mp4 = fh.read()
        return {"audio16k": audio16k, "mp4": mp4, "stats": stats}
    finally:
        try:
            # Physical render workers must exit before cleanup; the caller's
            # single slot stays occupied until this function returns.
            pool.shutdown(wait=True, cancel_futures=True)
        except Exception:
            pass
        shutil.rmtree(workdir, ignore_errors=True)


def synthesize_audio_split(text: str, *, tts_server: str, voice: str,
                           language: str = "Chinese", task_type: str = "Base",
                           initial_frames: int = 12, timeout: float = 180.0,
                           chunk_sec: float = CHUNK_SEC, workers: int = 4,
                           cancel_event=None) -> dict:
    """分句并行 TTS（audio-only presenter 用）：整段音频按原序拼好，不渲染。"""
    import numpy as np

    fine = os.getenv("KUNYU_FIXED_CACHE_SPLIT_FINE", "0").strip().lower() in (
        "1", "true", "on", "yes")
    parts = split_sentences(text, fine=fine)
    t0 = time.perf_counter()
    if len(parts) <= 1 or workers <= 1:
        audio16k = stream_tts_16k(text, tts_server, voice, language, task_type,
                                  initial_frames, timeout, on_chunk=None,
                                  chunk_sec=chunk_sec, cancel_event=cancel_event)
        return {"audio16k": audio16k, "stats": {
            "split_workers": 1, "parts": [len(text)],
            "tts_and_dispatch_s": round(time.perf_counter() - t0, 2),
            "audio_sec": round(audio16k.size / SAMPLE_RATE, 2),
            "pipelined": False}}
    results = [None] * len(parts)

    def _synth(i, part):
        try:
            results[i] = _sentence_audio(
                part, tts_server, voice, language, task_type, initial_frames,
                timeout, chunk_sec, cancel_event=cancel_event)
        except Exception as exc:  # noqa: BLE001
            results[i] = exc

    with ThreadPoolExecutor(max_workers=min(max(1, workers), len(parts))) as pool:
        futs = [pool.submit(_synth, i, p) for i, p in enumerate(parts)]
        for f in futs:
            if cancel_event is not None and cancel_event.is_set():
                raise PipelineCancelled("superseded")
            f.result()
    if cancel_event is not None and cancel_event.is_set():
        raise PipelineCancelled("superseded")
    for item in results:
        if isinstance(item, Exception):
            raise item
    audio16k = (np.concatenate(results) if results
                else np.zeros(0, dtype=np.float32))
    return {"audio16k": audio16k, "stats": {
        "split_workers": workers, "parts": [len(p) for p in parts],
        "tts_and_dispatch_s": round(time.perf_counter() - t0, 2),
        "audio_sec": round(audio16k.size / SAMPLE_RATE, 2),
        "pipelined": True}}
