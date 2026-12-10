#!/usr/bin/env python3
"""Content-level audio/video sync gate for a real browser playback session.

Why this exists: ``audio.currentTime - video.currentTime`` only proves the two
media elements share a clock.  It does *not* prove the lips move with the
voice.  This gate therefore samples, in a real Chromium page:

* the audio envelope from an AnalyserNode on the WebRTC audio track,
* the video content motion (mean absolute frame-to-frame pixel change),
* the two element clocks, decoded-frame counters and RTP stats.

It cross-correlates the audio envelope with the video motion envelope to get a
content lag in milliseconds, and it checks the server log for
``video frame drops``.  A run that reports a stable element offset but all
frames dropped (held/stale lips) fails the content-lag and motion checks.

The app under test is an isolated instance (its own state dirs, own port) that
uses the same config.yaml / .env / render / TTS as production, so the live
8010 stage session is never touched.

Usage:
    venv/bin/python tests/tools/av_sync_gate.py --id AVSYNC-20261208
    venv/bin/python tests/tools/av_sync_gate.py --video-policy delay
    venv/bin/python tests/tools/av_sync_gate.py --video-policy drop   # proves it fails

Outputs:
    tests/baseline/gates/<id>.json
    tests/baseline/gates/<id>.GATE.md
    tests/baseline/gates/<id>/samples.json, frames.json, marks.json, metrics.json, app.log

Exit 0: no failed checks (inspect REVIEW; NOT a content sign-off); 1: failed;
2: setup error; 3: inconclusive evidence when --require-evidence is requested.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import requests
import urllib3
from playwright.sync_api import sync_playwright

urllib3.disable_warnings()

ROOT = Path(__file__).resolve().parents[2]
GATES = ROOT / "tests" / "baseline" / "gates"
DEFAULT_TEXT = (
    "下面我们用一段较长的内容来检查音画同步。第一阶段，团队完成了数据接入、权限梳理和接口联调，"
    "所有关键路径都已经通过回归测试。第二阶段，我们会把风险清单逐项收敛，重点关注模型延迟、"
    "显存占用和网络抖动，并在每周例会上同步进展。最后，请各位负责人确认本月的交付节点，"
    "把待办事项写进纪要，散会后按计划推进。"
)
CONTENT_TEXT = "怕。爸爸慢慢说，别急。门外有人吗？哦，八点半，我们把白布铺好。"
WARMUP_TEXT = "预热检查，画面和声音都正常，稍后正式开始。"
SAMPLE_HZ = 20
SAMPLE_MS = 1000 // SAMPLE_HZ


def free_port(start: int = 8020, end: int = 8039) -> int:
    for port in range(start, end + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"no free port in {start}-{end}")


def load_env(path: Path) -> Dict[str, str]:
    try:
        from dotenv import dotenv_values  # type: ignore
        values = dotenv_values(path)
        return {k: str(v) for k, v in values.items() if v is not None}
    except Exception:
        env: Dict[str, str] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip("'\"")
        return env


def setup_runtime(port: int, avatar: str) -> Path:
    runtime = Path(tempfile.mkdtemp(prefix="kunyu-avsync-"))
    for rel in ("data/avatars", "meeting_host/cache/clips", "meeting_host/minutes",
                "meeting_host/show", "meeting_host/tmp", "evidence/traces", "evidence/logs"):
        (runtime / rel).mkdir(parents=True, exist_ok=True)

    import yaml
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    cfg["listenport"] = port
    cfg["avatar_id"] = avatar
    (runtime / "config.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

    for link, target in (
        (runtime / "web", ROOT / "web"),
        (runtime / "data" / "avatars" / avatar, ROOT / "data" / "avatars" / avatar),
        (runtime / "meeting_host" / "kb", ROOT / "meeting_host" / "kb"),
    ):
        if target.exists() and not link.exists():
            link.symlink_to(target, target_is_directory=True)
    return runtime


def start_app(runtime: Path, port: int, video_policy: Optional[str]) -> subprocess.Popen:
    env = load_env(ROOT / ".env")
    env.update({
        "PYTHONUNBUFFERED": "1",
        "HOST_SERVER_URL": f"https://127.0.0.1:{port}",
        "HOST_FIXED_CACHE_DIR": str(runtime / "meeting_host" / "cache"),
        "HOST_MINUTES_DIR": str(runtime / "meeting_host" / "minutes"),
        "HOST_TMP_DIR": str(runtime / "meeting_host" / "tmp"),
        "HOST_METRICS_DB": str(runtime / "meeting_host" / "metrics.db"),
        "KB_DIR": str(runtime / "meeting_host" / "kb"),
        "KUNYU_LOG_DIR": str(runtime / "evidence" / "logs"),
        "HOST_TRACE_DIR": str(runtime / "evidence" / "traces"),
        "HOST_TRACE_JSONL": "1",
        "KUNYU_TTS_WARMUP": "0",
        "TORCH_DEVICE_BACKEND_AUTOLOAD": "0",
    })
    if video_policy:
        env["REMOTE_RENDER_AUDIO_FIRST_VIDEO"] = video_policy
    env.setdefault("REMOTE_RENDER_AUDIO_FIRST", "1")
    log_path = runtime / "evidence" / "app.log"
    log_file = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "app.py"), "--config", str(runtime / "config.yaml"),
         "--listenport", str(port)],
        cwd=str(runtime), env=env, stdout=log_file, stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    proc.env = env  # type: ignore[attr-defined]
    proc.log_path = log_path  # type: ignore[attr-defined]
    return proc


def stop_app(proc: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), 15)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    try:
        proc.wait(timeout=15)
    except Exception:
        try:
            os.killpg(os.getpgid(proc.pid), 9)
        except Exception:
            pass


def wait_status(base: str, proc: subprocess.Popen, timeout: float = 60.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            r = requests.get(base + "/api/host/status", verify=False, timeout=2)
            if r.status_code == 200 and proc.poll() is None:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def get_json(base: str, path: str) -> Dict[str, Any]:
    r = requests.get(base + path, verify=False, timeout=15)
    return r.json()


def post_json(base: str, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    r = requests.post(base + path, json=payload, verify=False, timeout=20)
    return r.json()


def warm_services() -> Dict[str, Any]:
    """Warm the shared TTS and render services outside the app under test."""
    out: Dict[str, Any] = {}
    body = {
        "input": "预热检查。", "voice": "zh_meet_m01", "response_format": "wav",
        "speed": 1.0, "language": "Chinese", "task_type": "Base",
        "stream": True, "stream_format": "audio", "initial_codec_chunk_frames": 12,
    }
    t0 = time.perf_counter()
    try:
        with requests.post("http://127.0.0.1:8002/v1/audio/speech", json=body,
                           stream=True, timeout=120) as resp:
            total = 0
            for chunk in resp.iter_content(4096):
                total += len(chunk)
        out["tts_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        out["tts_bytes"] = total
    except Exception as exc:
        out["tts_error"] = str(exc)[:200]
    try:
        import io
        import wave
        samples = np.array([int(6000 * math.sin(2 * math.pi * 440 * i / 16000))
                            for i in range(9600)], dtype=np.int16)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(samples.tobytes())
        t1 = time.perf_counter()
        r = requests.post("http://127.0.0.1:18830/render", data=buf.getvalue(),
                          headers={"Content-Type": "application/octet-stream",
                                   "X-Render-Start-Frame": "0"}, timeout=60)
        out["render_ms"] = round((time.perf_counter() - t1) * 1000, 1)
        out["render_status"] = r.status_code
    except Exception as exc:
        out["render_error"] = str(exc)[:200]
    return out


def run_browser(base: str, text: str, duration: float, headful: bool = False,
                mouth_crop: tuple = (0.44, 0.20, 0.66, 0.42),
                content_text: str = "", content_duration: float = 12.0) -> Dict[str, Any]:
    result: Dict[str, Any] = {"errors": [], "console": []}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=not headful,
            args=[
                "--autoplay-policy=no-user-gesture-required",
                "--use-fake-device-for-media-stream",
                "--use-fake-ui-for-media-stream",
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
            ],
        )
        page = browser.new_page(ignore_https_errors=True, viewport={"width": 1440, "height": 900})
        page.on("pageerror", lambda exc: result["errors"].append(str(exc)[:400]))
        page.on("console", lambda msg: result["console"].append(f"{msg.type}: {msg.text}"[:400]))
        page.goto(base + "/index.html", wait_until="domcontentloaded", timeout=30000)
        page.bring_to_front()
        try:
            cdp = page.context.new_cdp_session(page)
            cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        except Exception:
            pass
        if page.locator("#btnStart").is_visible():
            page.click("#btnStart")

        media: Dict[str, Any] = {}
        for _ in range(80):
            media = page.evaluate(
                """() => { const v=document.getElementById('video'),
                a=document.getElementById('audio');
                return {video: !!v.srcObject, audio: !!a.srcObject,
                        vt: v.currentTime, at: a.currentTime,
                        visibility: document.visibilityState}; }"""
            )
            if media.get("video") and media.get("audio") and media["vt"] > 0.5 and media["at"] > 0.4:
                break
            time.sleep(0.5)
        result["media"] = media
        result["connected"] = bool(media.get("video") and media.get("audio"))

        # Stage session needs a moment to be registered by show-agent hello.
        state = {}
        for _ in range(30):
            state = (get_json(base, "/api/show/state") or {}).get("data") or {}
            if state.get("revision") is not None:
                break
            time.sleep(0.3)

        revision = int(state.get("revision") or 0)
        lease_resp = post_json(base, "/api/show/command", {
            "command_id": "avsync-lease", "expected_revision": revision,
            "actor": "avsync-gate", "action": "lease_acquire", "args": {"ttl_sec": 300},
        })
        lease_state = (lease_resp.get("data") or {}).get("state") or state
        revision = int(lease_state.get("revision", revision))
        lease = lease_state.get("lease") or {}
        lease_id = lease.get("id") if isinstance(lease, dict) else None
        result["lease"] = lease_id

        if not result.get("connected") and lease_id:
            # Show Control 模式下没有 #btnStart：用 avatar_start 让舞台页建会话。
            post_json(base, "/api/show/command", {
                "command_id": "avsync-avatar", "expected_revision": revision,
                "actor": "avsync-gate", "action": "avatar_start", "args": {},
                "lease_id": lease_id,
            })
            for _ in range(50):
                media = page.evaluate(
                    """() => { const v=document.getElementById('video'),
                    a=document.getElementById('audio');
                    return {video: !!v.srcObject, audio: !!a.srcObject,
                            vt: v && v.currentTime, at: a && a.currentTime}; }"""
                )
                if media.get("video") and media.get("audio") and (media.get("vt") or 0) > 0.5:
                    result["media"] = media
                    result["connected"] = True
                    break
                time.sleep(0.5)

        def say(kind_text: str, cmd_id: str, interrupt: bool) -> Dict[str, Any]:
            payload = {
                "command_id": cmd_id, "expected_revision": revision,
                "actor": "avsync-gate", "action": "say_text",
                "args": {"text": kind_text, "type": "echo", "interrupt": interrupt},
            }
            if lease_id:
                payload["lease_id"] = lease_id
            return post_json(base, "/api/show/command", payload)

        # Warm the app-side pipeline (TTS plugin, render request, video decode).
        result["warmup"] = {}
        for attempt in range(10):
            result["warmup"] = say(WARMUP_TEXT, f"avsync-warm-{attempt}", True)
            if result["warmup"].get("code") == 0:
                break
            time.sleep(0.5)
        time.sleep(4.0)
        # Warmup commands may bump the revision; re-read before the measured line.
        try:
            fresh = (get_json(base, "/api/show/state") or {}).get("data") or {}
            revision = int(fresh.get("revision", revision))
            lease = fresh.get("lease") or {}
            lease_id = lease.get("id") if isinstance(lease, dict) else lease_id
        except Exception:
            pass

        init_js = """async (crop) => {
              const v = document.getElementById('video');
              const a = document.getElementById('audio');
              window.__av = {samples: [], frames: [], t0: performance.now(), marks: []};
              try {
                window.__ac = new AudioContext();
                await window.__ac.resume();
                const src = window.__ac.createMediaStreamSource(a.srcObject);
                const an = window.__ac.createAnalyser();
                an.fftSize = 1024;
                src.connect(an);
                window.__an = an;
                window.__ad = new Float32Array(an.fftSize);
              } catch (e) { window.__acerr = String(e); }
              const c = document.createElement('canvas');
              c.width = 96; c.height = 54;
              const ctx = c.getContext('2d', {willReadFrequently: true});
              const mc = document.createElement('canvas');
              mc.width = 72; mc.height = 40;
              const mctx = mc.getContext('2d', {willReadFrequently: true});
              let prev = null, mprev = null;
              function diffOf(target, source, w, h) {
                const d = target.getContext('2d', {willReadFrequently: true})
                  .getImageData(0, 0, w, h).data;
                const px = new Float32Array(d.length / 4);
                let sum = 0, diff = 0;
                for (let i = 0; i < d.length; i += 4) {
                  const g = (d[i] + d[i+1] + d[i+2]) / 3;
                  px[i/4] = g; sum += g;
                  if (source) diff += Math.abs(g - source[i/4]);
                }
                return [sum / px.length, source ? diff / px.length : null, px];
              }
              window.__av.timer = setInterval(() => {
                let rms = null;
                if (window.__an) {
                  window.__an.getFloatTimeDomainData(window.__ad);
                  let s = 0;
                  for (const x of window.__ad) s += x * x;
                  rms = Math.sqrt(s / window.__ad.length);
                }
                let imgSum = null, imgDiff = null, mouthDiff = null;
                try {
                  ctx.drawImage(v, 0, 0, c.width, c.height);
                  const [sum, diff, px] = diffOf(c, prev, c.width, c.height);
                  imgSum = sum; imgDiff = diff; prev = px;
                } catch (e) {}
                try {
                  const sx = v.videoWidth * crop.mx1, sy = v.videoHeight * crop.my1;
                  const sw = v.videoWidth * (crop.mx2 - crop.mx1);
                  const sh = v.videoHeight * (crop.my2 - crop.my1);
                  mctx.drawImage(v, sx, sy, sw, sh, 0, 0, mc.width, mc.height);
                  const [, mdiff, mpx] = diffOf(mc, mprev, mc.width, mc.height);
                  mouthDiff = mdiff; mprev = mpx;
                } catch (e) {}
                const q = v.getVideoPlaybackQuality();
                window.__av.samples.push({
                  now: performance.now(), at: a.currentTime, vt: v.currentTime,
                  vf: q.totalVideoFrames, rms: rms, imgSum: imgSum,
                  imgDiff: imgDiff, mouthDiff: mouthDiff,
                });
              }, 50);
              const cb = (now, meta) => {
                window.__av.frames.push({now: now, media: meta.mediaTime,
                                         pres: meta.presentationTime,
                                         at: a.currentTime});
                v.requestVideoFrameCallback(cb);
              };
              v.requestVideoFrameCallback(cb);
              return {audio_analyser: !!window.__an, error: window.__acerr || null};
            }"""
        init = page.evaluate(init_js, {
            "mx1": mouth_crop[0], "my1": mouth_crop[1],
            "mx2": mouth_crop[2], "my2": mouth_crop[3],
        })
        result["init"] = init

        # Phase 1: irregular speech for an audio-envelope / mouth-motion probe.  Phase 2: natural prose for offset
        # stability, frame drops, fps and long-run drift.
        result["content_say"] = {}
        if content_text:
            page.evaluate("() => window.__av.marks.push({name: 'content_start', now: performance.now()})")
            for attempt in range(10):
                result["content_say"] = say(content_text, f"avsync-content-{attempt}", True)
                if result["content_say"].get("code") == 0:
                    break
                time.sleep(0.5)
            time.sleep(content_duration)
            page.evaluate("() => window.__av.marks.push({name: 'content_end', now: performance.now()})")

        page.evaluate("() => window.__av.marks.push({name: 'prose_start', now: performance.now()})")
        result["say"] = {}
        for attempt in range(10):
            result["say"] = say(text, f"avsync-say-{attempt}", True)
            if result["say"].get("code") == 0:
                break
            time.sleep(0.5)

        metrics: Dict[str, Any] = {}
        started = time.time()
        next_metrics = started + duration / 2
        while time.time() - started < duration:
            time.sleep(0.25)
            if not metrics and time.time() >= next_metrics:
                try:
                    metrics = get_json(base, "/api/admin/metrics")
                except Exception as exc:
                    metrics = {"error": str(exc)[:200]}

        try:
            result["status"] = get_json(base, "/api/host/status")
        except Exception as exc:
            result["status"] = {"error": str(exc)[:200]}
        try:
            result["metrics"] = metrics or get_json(base, "/api/admin/metrics")
        except Exception as exc:
            result["metrics"] = {"error": str(exc)[:200]}
        result["data"] = page.evaluate(
            """() => { const v=document.getElementById('video');
            const a=document.getElementById('audio');
            return {samples: window.__av.samples, frames: window.__av.frames,
                    marks: window.__av.marks,
                    vf: v.getVideoPlaybackQuality().totalVideoFrames,
                    vt: v.currentTime, at: a.currentTime}; }"""
        )
        try:
            result["rtc"] = page.evaluate(
                """async () => { if (!pc) return null; const s = await pc.getStats();
                const out = [];
                s.forEach(r => { if (r.type === 'inbound-rtp') out.push({
                  kind: r.kind, frames: r.framesDecoded, fps: r.framesPerSecond,
                  lost: r.packetsLost, jitter: r.jitter, energy: r.totalAudioEnergy,
                  width: r.frameWidth, height: r.frameHeight,
                  bytes: r.bytesReceived, nack: r.nackCount }); });
                return out; }"""
            )
        except Exception as exc:
            result["rtc"] = {"error": str(exc)[:200]}
        browser.close()
    return result


def moving_average(values: np.ndarray, window: int = 3) -> np.ndarray:
    if len(values) < window:
        return values
    kernel = np.ones(window) / window
    return np.convolve(values, kernel, mode="same")


def cross_correlation(a: np.ndarray, v: np.ndarray, max_lag: int = 20,
                      step_ms: int = 100) -> Dict[str, Any]:
    """Pearson correlation of audio envelope vs video motion at each lag.

    Positive lag means video happens *after* audio (video lags).
    """
    a = a - a.mean() if len(a) else a
    v = v - v.mean() if len(v) else v
    if len(a) < 20 or a.std() == 0 or v.std() == 0:
        return {"best_lag_ms": None, "best_corr": 0.0, "corr0": 0.0, "curve": {}}
    curve: Dict[str, float] = {}
    for lag in range(-max_lag, max_lag + 1):
        if lag > 0:
            aa, vv = a[:-lag], v[lag:]
        elif lag < 0:
            aa, vv = a[-lag:], v[:lag]
        else:
            aa, vv = a, v
        if len(aa) < 10 or aa.std() == 0 or vv.std() == 0:
            curve[str(lag * step_ms)] = 0.0
            continue
        curve[str(lag * step_ms)] = round(float(np.corrcoef(aa, vv)[0, 1]), 4)
    best_lag = max(curve, key=curve.get)
    return {
        "best_lag_ms": int(best_lag),
        "best_corr": curve[best_lag],
        "corr0": curve.get("0", 0.0),
        "curve": curve,
    }


def mouth_evidence(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Conservative envelope probe, NOT a phoneme/viseme recognizer.

    Use the observer's actual clock, not the requested setInterval cadence.
    A high peak alone can be a periodic alias. Return REVIEW for inadequate
    or ambiguous evidence; a stable RTP timeline must never upgrade it.
    """
    def review(reason: str) -> Dict[str, Any]:
        return {"status": "REVIEW", "reason": reason}

    if len(rows) < 40:
        return review("less than 40 mouth/audio samples")
    values = [[r.get(k) for k in ("now", "rms", "mouthDiff")] for r in rows]
    if any(x is None for row in values for x in row):
        return review("mouth ROI or audio measurement missing")
    pts = np.asarray(values, dtype=float)
    if not np.isfinite(pts).all():
        return review("non-finite mouth/audio sample")
    times, rms, motion = pts.T
    gaps = np.diff(times)
    if times[-1] - times[0] < 2000 or np.any(gaps <= 0) or np.max(gaps) > 3 * SAMPLE_MS:
        return review("insufficient or discontinuous sample clock")
    grid = np.arange(times[0], times[-1], SAMPLE_MS)
    a = np.interp(grid, times, rms)
    v = np.interp(grid, times, motion)
    speech = a >= max(0.004, 0.12 * float(a.max()))
    if speech.sum() < 20:
        return review("less than one second of measurable speech")
    if float(np.max(v[speech])) < 0.05:
        return {"status": "FAIL", "reason": "no measurable mouth-region motion during speech"}
    # Use the same central window for every lag so an edge outlier cannot win
    # simply because a different slice of the probe was compared. Exclude long
    # silence before and after the utterance from the statistic.
    radius = 12  # +/- 600 ms at 20 Hz
    live = np.flatnonzero(speech)
    left = max(radius, int(live[0]) - 3)
    right = min(len(a) - radius, int(live[-1]) + 4)
    if right - left < 30:
        return review("too little voiced interval with overlap for all lags")
    aa = a[left:right]
    if float(aa.std()) < 1e-6:
        return review("audio envelope has no distinct timing")
    scores = {}
    for lag in range(-radius, radius + 1):
        vv = v[left + lag:right + lag]
        if float(vv.std()) >= 1e-6:
            scores[lag] = float(np.corrcoef(aa, vv)[0, 1])
    if not scores:
        return review("mouth envelope has no distinct timing")
    best = max(scores, key=scores.get)
    rivals = [s for k, s in scores.items() if abs(k - best) >= 3]
    peak = scores[best]
    margin = peak - max(rivals, default=peak)
    result = {"lag_ms": best * SAMPLE_MS, "peak": round(peak, 3),
              "peak_margin": round(margin, 3), "samples": right - left}
    if peak < 0.55 or margin < 0.12 or abs(best) == radius:
        return dict(result, status="REVIEW", reason="weak, aliased, or search-boundary peak")
    if abs(best * SAMPLE_MS) > 150:
        return dict(result, status="FAIL", reason="clear envelope lag exceeds 150 ms")
    return dict(result, status="PASS", reason="clear mouth-motion envelope within 150 ms")


def prose_mouth_activity(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Liveness only, not viseme alignment. Never substitute body movement."""
    def result(status, reason):
        return {"status": status, "reason": reason}

    if len(rows) < 2:
        return result("REVIEW", "natural speech capture missing")
    try:
        clock, rms, motion = np.array([[r.get(k) for k in ("now", "rms", "mouthDiff")]
                                      for r in rows], dtype=float).T
    except (TypeError, ValueError):
        return result("REVIEW", "invalid natural speech measurement")
    dt = np.diff(clock)
    if (not np.isfinite([clock, rms, motion]).all() or (dt <= 0).any()
            or (dt > 3 * SAMPLE_MS).any() or (rms < 0).any() or (motion < 0).any()):
        return result("REVIEW", "natural speech clock, audio or mouth ROI incomplete")
    voiced = rms[1:] >= max(0.004, 0.12 * float(rms.max()))
    if dt[voiced].sum() < 1000:
        return result("REVIEW", "less than one second of measurable natural speech")
    # Accumulate observed VOICED time without motion. Pauses do not count as
    # speech; real movement (even during a pause) breaks a frozen interval.
    still_ms = weak_ms = longest = 0.0
    for elapsed, speaking, change in zip(dt, voiced, motion[1:]):
        delta = elapsed if speaking else 0.0
        still_ms = still_ms + delta if change == 0 else 0.0
        weak_ms = weak_ms + delta if change < 0.05 else 0.0
        longest = max(longest, weak_ms)
        if still_ms >= 1500:
            return result("FAIL", "mouth ROI unchanged for at least 1.5 s of voiced natural speech")
    if longest >= 1000 or not (motion[1:][voiced] >= 0.05).any():
        return result("REVIEW", "weak mouth motion during sustained natural speech")
    return result("PASS", "mouth ROI active in natural speech; not a phoneme alignment test")


def analyze(data: Dict[str, Any], log_text: str, env: Dict[str, str], duration: float,
            content_window_sec: float = 12.0) -> Dict[str, Any]:
    samples = data.get("samples") or []
    frames = data.get("frames") or []
    steady = [s for s in samples
              if s.get("at") is not None and s.get("vt") is not None
              and s["at"] > 0.5 and s["vt"] > 0.5
              and s.get("rms") is not None and s.get("imgDiff") is not None]
    out: Dict[str, Any] = {"sample_count": len(samples), "steady_count": len(steady)}

    if not steady:
        out.update({"error": "no steady samples"})
        return out

    t = np.array([s["now"] / 1000.0 for s in steady])
    at = np.array([s["at"] for s in steady])
    vt = np.array([s["vt"] for s in steady])
    rms = moving_average(np.array([s["rms"] for s in steady]), 3)
    motion = moving_average(np.array([s["imgDiff"] for s in steady]), 3)
    mouth = moving_average(np.array([s.get("mouthDiff") if s.get("mouthDiff") is not None
                                     else s["imgDiff"] for s in steady]), 3)
    vf = np.array([s["vf"] for s in steady])

    offsets = (at - vt) * 1000.0
    out["element_offset_ms"] = {
        "p50": round(float(np.median(offsets)), 1),
        "min": round(float(offsets.min()), 1),
        "max": round(float(offsets.max()), 1),
        "drift": round(float(offsets.max() - offsets.min()), 1),
    }
    if len(t) > 5:
        slope = float(np.polyfit(t - t[0], offsets, 1)[0] * 60.0)
        out["element_offset_slope_ms_per_min"] = round(slope, 2)

    max_rms = float(rms.max())
    speech_threshold = max(0.004, 0.12 * max_rms)
    speech = rms >= speech_threshold
    out["audio"] = {
        "rms_max": round(max_rms, 4),
        "rms_p50": round(float(np.median(rms)), 4),
        "speech_ratio": round(float(speech.mean()), 4),
        "speech_samples": int(speech.sum()),
        "threshold": round(speech_threshold, 4),
    }
    if speech.any():
        first, last = int(np.argmax(speech)), len(speech) - 1 - int(np.argmax(speech[::-1]))
    else:
        first, last = 0, len(speech) - 1
    lo = max(0, first - 5)
    hi = min(len(speech), last + 6)
    out["analysis_window"] = {"start_s": round(float(t[lo] - t[0]), 2),
                              "end_s": round(float(t[hi - 1] - t[0]), 2)}

    motion_active_threshold = max(0.05, 0.12 * float(motion.max()))
    active = motion >= motion_active_threshold
    if speech.any():
        motion_speech = motion[speech]
        active_speech = active[speech]
        out["video_motion"] = {
            "p50": round(float(np.median(motion_speech)), 4),
            "max": round(float(motion_speech.max()), 4),
            "active_ratio": round(float(active_speech.mean()), 4),
            "threshold": round(motion_active_threshold, 4),
        }
    else:
        out["video_motion"] = {"active_ratio": 0.0}

    # Mouth-region motion is the lip-sync signal; the physically meaningful
    # search band is +/-600 ms (a larger lag cannot be called "lip sync").
    # Phase 1 is a dedicated speech probe; analyze that phase when the
    # browser marked its end; otherwise fall back to the tail of the one phase.
    content_end_now = None
    for mark in data.get("marks") or []:
        if mark.get("name") == "content_end" and mark.get("now") is not None:
            content_end_now = float(mark["now"])
            break
    content_rows = ([s for s in steady if s["now"] <= content_end_now]
                    if content_end_now is not None else steady)
    # A missing mouth crop is not interchangeable with head/body motion.
    # A phase mark is required to exclude the warmup and later free prose.
    start = next((m["now"] for m in data.get("marks", [])
                  if m.get("name") == "content_start" and m.get("now") is not None), None)
    measured = [s for s in samples if start is not None and content_end_now is not None
                and start <= s["now"] <= content_end_now]
    # First frame difference requires a previous image; ignore only the initial
    # unprimed sample, not subsequent ROI capture failures.
    if measured and measured[0].get("mouthDiff") is None:
        measured = measured[1:]
    out["mouth_evidence"] = mouth_evidence(measured)
    prose_start = next((m.get("now") for m in data.get("marks") or []
                        if m.get("name") == "prose_start"), None)
    # New captures mark the request so even a missing/empty phase is visible.
    # Older two-phase captures marked only probe end; a probe-only fixture
    # without any later samples provides no natural-speech measurement.
    later = [r for r in samples if (prose_start is not None and r["now"] >= prose_start)
             or (prose_start is None and content_end_now is not None and r["now"] > content_end_now)]
    if prose_start is not None or later:
        out["prose_mouth_activity"] = prose_mouth_activity(later)
    if len(content_rows) >= 40:
        ct = np.array([s["now"] / 1000.0 for s in content_rows])
        crms = moving_average(np.array([s["rms"] for s in content_rows]), 3)
        cmotion = moving_average(np.array([s["imgDiff"] for s in content_rows]), 3)
        cmouth = moving_average(np.array([
            s.get("mouthDiff") if s.get("mouthDiff") is not None else s["imgDiff"]
            for s in content_rows]), 3)
        cspeech = crms >= max(0.004, 0.12 * float(crms.max()))
        if cspeech.any():
            cfirst = int(np.argmax(cspeech))
            clast = len(cspeech) - 1 - int(np.argmax(cspeech[::-1]))
            clo = max(0, cfirst - 3)
            chi = min(len(cspeech), clast + 4)
        else:
            clo, chi = 0, len(cspeech)
        if chi - clo >= 20:
            out["content_window"] = {
                "start_s": round(float(ct[clo] - ct[0]), 2),
                "end_s": round(float(ct[chi - 1] - ct[0]), 2),
                "seconds": round(float(ct[chi - 1] - ct[clo]), 2),
            }
            out["content_phase"] = {
                "samples": len(content_rows),
                "speech_ratio": round(float(cspeech.mean()), 4),
                "audio_rms_max": round(float(crms.max()), 4),
                "mouth_p50": round(float(np.median(cmouth[clo:chi])), 4),
                "mouth_max": round(float(cmouth[clo:chi].max()), 4),
            }
            cc = cross_correlation(crms[clo:chi], cmouth[clo:chi], max_lag=12,
                                   step_ms=SAMPLE_MS)
            out["content_lag"] = cc
            out["content_video_lag_ms"] = cc.get("best_lag_ms")
            out["content_lag_full_frame"] = cross_correlation(
                crms[clo:chi], cmotion[clo:chi], max_lag=40, step_ms=SAMPLE_MS)
            out["mouth_motion"] = {
                "p50": round(float(np.median(cmouth[clo:chi])), 4),
                "max": round(float(cmouth[clo:chi].max()), 4),
            }
        else:
            out["content_phase"] = {"samples": len(content_rows), "error": "too short"}
    if "content_lag" not in out:
        # No phase mark: correlate the final window of the single phase.
        content_lo = max(lo, hi - int(max(4.0, content_window_sec) * SAMPLE_HZ))
        if hi - content_lo < 40:
            content_lo = max(0, hi - 80)
        out["content_window"] = {
            "start_s": round(float(t[content_lo] - t[0]), 2),
            "end_s": round(float(t[hi - 1] - t[0]), 2),
            "seconds": round(float(t[hi - 1] - t[content_lo]), 2),
        }
        out["content_lag"] = cross_correlation(rms[content_lo:hi], mouth[content_lo:hi], max_lag=12,
                                                 step_ms=SAMPLE_MS)
        out["content_video_lag_ms"] = out["content_lag"].get("best_lag_ms")
        out["content_lag_full_frame"] = cross_correlation(
            rms[content_lo:hi], motion[content_lo:hi], max_lag=40, step_ms=SAMPLE_MS)
        out["mouth_motion"] = {
            "p50": round(float(np.median(mouth[content_lo:hi])), 4) if hi > content_lo else 0,
            "max": round(float(mouth[content_lo:hi].max()), 4) if hi > content_lo else 0,
        }

    span = float(t[-1] - t[0]) if len(t) > 1 else 0.0
    fps = float((vf[-1] - vf[0]) / span) if span > 1 else 0.0
    out["video_fps_from_quality"] = round(fps, 2)

    if frames and len(frames) > 2:
        pres = [f["pres"] for f in frames if f.get("pres") is not None]
        if len(pres) > 2:
            gaps = [b - a for a, b in zip(pres, pres[1:])]
            rvfc_fps = len(pres) / ((pres[-1] - pres[0]) / 1000.0) if pres[-1] > pres[0] else 0.0
            out["rvfc"] = {
                "callbacks": len(pres),
                "fps": round(rvfc_fps, 2),
                "gap_p50_ms": round(float(statistics.median(gaps)), 1),
                "gap_p99_ms": round(float(np.percentile(gaps, 99)), 1),
                "gap_max_ms": round(float(max(gaps)), 1),
                "dense": bool(rvfc_fps >= 28.0),
            }

    # Direct presentation offset: the video frame's media timestamp vs the
    # audio playhead at the moment the frame is presented.  This is not
    # envelope-correlation, so it does not suffer from the periodic-cadence
    # ambiguity of the mouth-motion diagnostic.
    frame_offset: Dict[str, Any] = {}
    if frames:
        win_frames = [f for f in frames
                      if f.get("media") is not None and f.get("at") is not None
                      and t[lo] <= f["now"] / 1000.0 <= t[hi - 1]]
        if len(win_frames) > 10:
            deltas = [(f["media"] - f["at"]) * 1000.0 for f in win_frames]
            absd = sorted(abs(d) for d in deltas)
            p95_abs = absd[min(len(absd) - 1, int(len(absd) * 0.95))]
            frame_offset = {
                "frames": len(deltas),
                "p50_ms": round(float(statistics.median(deltas)), 1),
                "p95_abs_ms": round(float(p95_abs), 1),
                "min_ms": round(float(min(deltas)), 1),
                "max_ms": round(float(max(deltas)), 1),
                "drift_ms": round(float(max(deltas) - min(deltas)), 1),
            }
            if len(win_frames) > 5:
                tf = np.array([f["now"] / 1000.0 for f in win_frames])
                df = np.array(deltas)
                frame_offset["slope_ms_per_min"] = round(
                    float(np.polyfit(tf - tf[0], df, 1)[0] * 60.0), 2)
    out["frame_av_offset_ms"] = frame_offset

    drops = [(int(a), int(b)) for a, b in re.findall(
        r"video frame drops=(\d+)/(\d+)", log_text)]
    # delay 策略不会记 “video frame drops”，但会记累计的 “video resync
    # drops=N/M”；N 每句 start 归零。按增量求和，避免把累计值当总量。
    resync = [(int(a), int(b)) for a, b in re.findall(
        r"video resync drops=(\d+)/(\d+)", log_text)]
    resync_total = 0
    resync_prev = 0
    for total, _frames in resync:
        resync_total += total if total < resync_prev else total - resync_prev
        resync_prev = total
    out["render"] = {
        "drops": sum(d for d, _ in drops),
        "frames_in_dropped_chunks": sum(tot for _, tot in drops),
        "chunks_with_drops": len(drops),
        "resync_drops": resync_total,
        "resync_reports": len(resync),
    }
    chunk_matches = re.findall(
        r"chunk audio=(\d+\.\d+)s render=(\d+\.\d+)s.*?prefetched=(True|False)", log_text)
    if chunk_matches:
        ratios = [float(r) / max(0.001, float(a)) for a, r, _ in chunk_matches]
        out["render"].update({
            "chunks": len(chunk_matches),
            "render_p50_s": round(float(statistics.median(
                [float(r) for _, r, _ in chunk_matches])), 2),
            "render_max_s": round(max(float(r) for _, r, _ in chunk_matches), 2),
            "render_to_audio_p50": round(float(statistics.median(ratios)), 3),
            "prefetched": sum(1 for _, _, p in chunk_matches if p == "True"),
        })
    out["video_policy"] = env.get("REMOTE_RENDER_AUDIO_FIRST_VIDEO", "drop")
    out["render_fps_env"] = env.get("KUNYU_RENDER_FPS", "")
    return out


def check(results: List[Dict[str, Any]], name: str, ok: bool, detail: str,
          metrics: Optional[Dict[str, Any]] = None, skip: bool = False) -> None:
    status = "SKIP" if skip else ("PASS" if ok else "FAIL")
    results.append({"name": name, "status": status, "detail": str(detail)[:900],
                    "metrics": metrics or {}})
    print(f"  [{status}] {name}: {detail}", flush=True)


def build_checks(bundle: Dict[str, Any]) -> List[Dict[str, Any]]:
    checks: List[Dict[str, Any]] = []
    result = bundle["browser"]
    analysis = bundle["analysis"]
    env = bundle["env"]
    # Bundles from a real run declare the endpoint; a standalone content
    # probe can be analyzed without pretending to have observed server health.
    live = bool(bundle.get("environment", {}).get("base") or "data" in result)

    def unavailable(name, detail):
        status = "REVIEW" if live else "SKIP"
        checks.append({"name": name, "status": status, "detail": detail, "metrics": {}})
        print(f"  [{status}] {name}: {detail}", flush=True)

    check(checks, "media.connected", result.get("connected", False),
          f"video={result.get('media', {}).get('video')} audio={result.get('media', {}).get('audio')} "
          f"vt={result.get('media', {}).get('vt')} at={result.get('media', {}).get('at')}")
    check(checks, "say_text.accepted", (result.get("say") or {}).get("code") == 0,
          json.dumps(result.get("say"), ensure_ascii=False)[:300])
    if bundle.get("environment", {}).get("content_phase"):
        check(checks, "say_text.content_accepted",
              (result.get("content_say") or {}).get("code") == 0,
              json.dumps(result.get("content_say"), ensure_ascii=False)[:300])

    off = analysis.get("element_offset_ms") or {}
    p50 = off.get("p50")
    check(checks, "av.element_offset_p50",
          p50 is not None and abs(p50) <= 150,
          f"p50={p50}ms (limit 150)", {"p50_ms": p50, "min": off.get("min"), "max": off.get("max")})
    drift = off.get("drift")
    check(checks, "av.element_offset_drift",
          drift is not None and drift <= 80,
          f"max-min={drift}ms over {analysis.get('analysis_window', {}).get('end_s')}s (limit 80)",
          {"drift_ms": drift})
    slope = analysis.get("element_offset_slope_ms_per_min")
    check(checks, "av.element_offset_slope",
          slope is not None and abs(slope) <= 10,
          f"slope={slope}ms/min (limit 10 -> <=300ms/30min)", {"slope_ms_per_min": slope})

    audio = analysis.get("audio") or {}
    check(checks, "av.speech_captured",
          audio.get("speech_ratio", 0) >= 0.10 and audio.get("speech_samples", 0) >= 20,
          f"speech_ratio={audio.get('speech_ratio')} samples={audio.get('speech_samples')}")

    vm = analysis.get("video_motion") or {}
    check(checks, "av.video_motion_active",
          vm.get("active_ratio", 0) >= 0.50,
          f"active_ratio={vm.get('active_ratio')} p50={vm.get('p50')} (limit >=0.50)")

    fa = analysis.get("frame_av_offset_ms") or {}
    if fa.get("frames") is None:
        checks.append({"name": "av.frame_media_offset", "status": "REVIEW",
                       "detail": "insufficient rVFC media/audio pairs", "metrics": {}})
    else:
        check(checks, "av.frame_media_offset",
              abs(fa.get("p50_ms", 0)) <= 100
              and fa.get("p95_abs_ms", 0) <= 150
              and fa.get("drift_ms", 0) <= 150,
              f"frame mediaTime - audio playhead: p50={fa.get('p50_ms')}ms "
              f"p95_abs={fa.get('p95_abs_ms')}ms drift={fa.get('drift_ms')}ms "
              f"slope={fa.get('slope_ms_per_min')}ms/min (limits |100|/150/150)",
              fa)

    probe = analysis.get("mouth_evidence") or {
        "status": "REVIEW", "reason": "no measured mouth/audio probe"}
    checks.append({"name": "av.mouth_envelope", "status": probe["status"],
                   "detail": (f"{probe['reason']}; lag={probe.get('lag_ms')} ms, "
                              f"peak={probe.get('peak')}, margin={probe.get('peak_margin')}"),
                   "metrics": probe})
    print(f"  [{probe['status']}] av.mouth_envelope: {probe}", flush=True)

    prose = analysis.get("prose_mouth_activity")
    if live and not any(m.get("name") == "prose_start" for m in
                        (result.get("data") or {}).get("marks") or []):
        unavailable("av.prose_mouth_activity", "natural speech phase mark missing")
    elif prose is not None:
        checks.append({"name": "av.prose_mouth_activity", "status": prose["status"],
                       "detail": prose["reason"], "metrics": prose})
        print(f"  [{prose['status']}] av.prose_mouth_activity: {prose}", flush=True)

    fps = analysis.get("video_fps_from_quality", 0)
    check(checks, "av.video_fps", fps >= 28.5, f"fps={fps} (limit >=28.5)",
          {"fps": fps})

    rtc = result.get("rtc") or []
    video_rtc = next((r for r in rtc if r.get("kind") == "video"), {}) if isinstance(rtc, list) else {}
    lost = video_rtc.get("lost")
    if lost is None:
        unavailable("av.packet_loss", "receiver packet-loss counter unavailable")
    else:
        check(checks, "av.packet_loss", lost <= 0,
              f"video packetsLost={lost}", {"lost": lost})

    render = analysis.get("render") or {}
    total_drops = int(render.get("drops", 0)) + int(render.get("resync_drops", 0))
    if not any(render.get(k) for k in ("chunks", "chunks_with_drops", "resync_reports")):
        unavailable("render.no_frame_drops", "no renderer chunk or drop telemetry")
    else:
        check(checks, "render.no_frame_drops",
              total_drops == 0,
              f"drops={render.get('drops')} resync_drops={render.get('resync_drops')} "
              f"in {render.get('chunks_with_drops')}+{render.get('resync_reports')} chunks "
              f"(policy={analysis.get('video_policy')})",
              {"drops": render.get("drops"), "resync_drops": render.get("resync_drops"),
               "chunks_with_drops": render.get("chunks_with_drops"),
               "resync_reports": render.get("resync_reports")})

    status = (result.get("status") or {}).get("data") or {}
    if (not status.get("render_error") and not status.get("render_audio_only")
            and not ("render_error" in status and isinstance(status.get("render_audio_only"), bool))):
        unavailable("render.no_error", "renderer status unavailable")
    else:
        check(checks, "render.no_error",
              not status.get("render_error") and not status.get("render_audio_only"),
              f"render_error={status.get('render_error')} audio_only={status.get('render_audio_only')}")

    metrics = result.get("metrics") or {}
    webrtc = (((metrics.get("data") or {}).get("webrtc") or {}) if isinstance(metrics.get("data"), dict)
              else (metrics.get("webrtc") or {}))
    peers = webrtc.get("peers") or []
    peer_video = (peers[0] or {}).get("video") if peers else {}
    gap_p99 = (peer_video or {}).get("gap_p99_ms")
    if gap_p99 is None:
        check(checks, "webrtc.video_gap_p99", False, "metrics unavailable", skip=True)
    else:
        check(checks, "webrtc.video_gap_p99", gap_p99 <= 120,
              f"gap_p99={gap_p99}ms max={peer_video.get('max_gap_ms')} (limit 120)",
              {"gap_p99_ms": gap_p99, "max_gap_ms": peer_video.get("max_gap_ms")})

    rvfc = analysis.get("rvfc") or {}
    if rvfc.get("dense"):
        check(checks, "browser.rvfc_gap_p99", rvfc.get("gap_p99_ms", 0) <= 120,
              f"gap_p99={rvfc.get('gap_p99_ms')}ms gap_max={rvfc.get('gap_max_ms')}ms fps={rvfc.get('fps')}",
              rvfc)
    elif gap_p99 is None:
        unavailable("browser.rvfc_gap_p99", "sparse browser callbacks and no server gap measurement")
    else:
        check(checks, "browser.rvfc_gap_p99", True,
              f"rVFC callbacks sparse ({rvfc.get('callbacks')} / fps {rvfc.get('fps')}); "
              "gap check covered by server metrics", skip=True)
    return checks


def summarize(checks: List[Dict[str, Any]]) -> Dict[str, int]:
    out = {"PASS": 0, "FAIL": 0, "REVIEW": 0, "SKIP": 0}
    for c in checks:
        out[c["status"]] = out.get(c["status"], 0) + 1
    return out


def gate_exit(summary: Dict[str, int], require_evidence: bool) -> int:
    # Keep non-strict callers working; the report still says REVIEW, not PASS.
    return 1 if summary["FAIL"] else 3 if require_evidence and summary["REVIEW"] else 0


def write_report(bundle: Dict[str, Any], gate_id: str, out_json: Path, out_md: Path,
                 evidence_dir: Path) -> None:
    checks = bundle["checks"]
    summary = summarize(checks)
    analysis = bundle["analysis"]
    result = bundle["browser"]
    env = bundle["env"]

    out_json.write_text(json.dumps({
        "id": gate_id,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": summary,
        "checks": checks,
        "analysis": analysis,
        "config": {
            "video_policy": analysis.get("video_policy"),
            "render_fps": analysis.get("render_fps_env"),
            "audio_first": env.get("REMOTE_RENDER_AUDIO_FIRST"),
            "decode_lead": env.get("REMOTE_RENDER_AUDIO_FIRST_DECODE_LEAD"),
            "queue_lead": env.get("REMOTE_RENDER_VIDEO_QUEUE_LEAD"),
            "lookahead": env.get("REMOTE_RENDER_AUDIO_FIRST_LOOKAHEAD"),
            "first_chunk_sec": env.get("REMOTE_RENDER_FIRST_CHUNK_SEC"),
            "chunk_sec": env.get("REMOTE_RENDER_CHUNK_SEC"),
        },
        "environment": bundle["environment"],
        "rtc": result.get("rtc"),
        "status": (result.get("status") or {}).get("data"),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = [
        f"# A/V sync gate — {gate_id}",
        "",
        f"- Created: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"- Result: **{summary['PASS']} PASS / {summary['FAIL']} FAIL / {summary['REVIEW']} REVIEW / {summary['SKIP']} SKIP**",
        f"- Browser: headless Chromium, 1440×900, real WebRTC playback",
        f"- App: isolated instance `{bundle['environment']['base']}` using production "
        f"config.yaml/.env, render 18830, TTS 8002",
        f"- Video policy: `{analysis.get('video_policy')}`; render fps "
        f"`{analysis.get('render_fps_env')}`; audio-first "
        f"`{env.get('REMOTE_RENDER_AUDIO_FIRST')}`",
        "",
        "## Checks",
        "",
        "| Check | Status | Detail |",
        "|---|---|---|",
    ]
    for c in checks:
        lines.append(f"| `{c['name']}` | **{c['status']}** | {c['detail'].replace('|', '/')} |")
    lines += [
        "",
        "## Measurements",
        "",
        f"- Element offset (audio.currentTime - video.currentTime): "
        f"p50 **{analysis.get('element_offset_ms', {}).get('p50')} ms**, "
        f"min {analysis.get('element_offset_ms', {}).get('min')} ms, "
        f"max {analysis.get('element_offset_ms', {}).get('max')} ms, "
        f"drift {analysis.get('element_offset_ms', {}).get('drift')} ms",
        f"- Frame media offset (video frame mediaTime - audio playhead at "
        f"presentation): p50 **{(analysis.get('frame_av_offset_ms') or {}).get('p50_ms')} ms**, "
        f"p95_abs {(analysis.get('frame_av_offset_ms') or {}).get('p95_abs_ms')} ms, "
        f"drift {(analysis.get('frame_av_offset_ms') or {}).get('drift_ms')} ms, "
        f"slope {(analysis.get('frame_av_offset_ms') or {}).get('slope_ms_per_min')} ms/min",
        f"- Legacy diagnostic lag (fixed-cadence estimate, ±600 ms search, "
        f"final {analysis.get('content_window', {}).get('seconds')}s): "
        f"**{analysis.get('content_video_lag_ms')} ms** "
        f"(best corr {(analysis.get('content_lag') or {}).get('best_corr')}, "
        f"lag0 corr {(analysis.get('content_lag') or {}).get('corr0')})",
        f"- Content phase: {analysis.get('content_phase', {}).get('samples')} samples, "
        f"speech_ratio {analysis.get('content_phase', {}).get('speech_ratio')}, "
        f"mouth p50 {analysis.get('content_phase', {}).get('mouth_p50')}",
        f"- Full-frame motion lag (head/body, reference only): "
        f"{(analysis.get('content_lag_full_frame') or {}).get('best_lag_ms')} ms "
        f"(corr {(analysis.get('content_lag_full_frame') or {}).get('best_corr')})",
        f"- Mouth motion (pixel diff): p50 {(analysis.get('mouth_motion') or {}).get('p50')}, "
        f"max {(analysis.get('mouth_motion') or {}).get('max')}",
        f"- Video motion during speech: active ratio "
        f"{(analysis.get('video_motion') or {}).get('active_ratio')}, "
        f"p50 pixel diff {(analysis.get('video_motion') or {}).get('p50')}",
        f"- Video fps (decoded frames / wall time): {analysis.get('video_fps_from_quality')}",
        f"- Render chunks: {analysis.get('render', {}).get('chunks')}, "
        f"render p50 {analysis.get('render', {}).get('render_p50_s')}s, "
        f"render/audio p50 {analysis.get('render', {}).get('render_to_audio_p50')}, "
        f"prefetched {analysis.get('render', {}).get('prefetched')}",
        f"- Frame drops: **{analysis.get('render', {}).get('drops')}** "
        f"in {analysis.get('render', {}).get('chunks_with_drops')} chunks; "
        f"resync drops **{analysis.get('render', {}).get('resync_drops')}** "
        f"in {analysis.get('render', {}).get('resync_reports')} reports",
        f"- RTC: {json.dumps(result.get('rtc'), ensure_ascii=False)[:500]}",
        "",
        "## Verdict",
        "",
        ("**FAIL** — see failed checks above."
         if summary["FAIL"] else
         "**REVIEW** — required mouth or presentation evidence is inconclusive. Inspect a "
         "synchronized recording of the stage; clock checks cannot clear this result."
         if summary["REVIEW"] else
         "**PASS** — measured transport and mouth-envelope checks passed. This "
         "is not proof of phoneme/viseme accuracy or venue-device playback."),
        "",
        "## Artifacts",
        "",
        f"- `{evidence_dir.name}/samples.json` — {SAMPLE_HZ} Hz audio RMS / video pixel-diff / clocks",
        f"- `{evidence_dir.name}/frames.json` — requestVideoFrameCallback timestamps",
        f"- `{evidence_dir.name}/metrics.json` — `/api/admin/metrics` snapshot",
        f"- `{evidence_dir.name}/app.log` — isolated app log (chunk/drop evidence)",
        "",
        "## Why not element offset alone",
        "",
        "The failed `drop` run had a constant 27 ms element offset while the server dropped "
        "all frames of a chunk and held a stale frame. Element clocks share the WebRTC "
        "stream clock, so they can look aligned while the lips are frozen. This gate adds "
        "audio-envelope vs video-motion correlation and the server drop counter.",
    ]
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Content-level A/V sync gate")
    parser.add_argument("--id", default="", help="gate id / output basename")
    parser.add_argument("--text", default=DEFAULT_TEXT)
    parser.add_argument("--content-text", default=CONTENT_TEXT,
                        help="irregular speech used for the content-lag phase")
    parser.add_argument("--content-duration", type=float, default=12.0)
    parser.add_argument("--no-content-phase", action="store_true")
    parser.add_argument("--duration", type=float, default=38.0)
    parser.add_argument("--content-window", type=float, default=12.0,
                        help="seconds at the end of speech used for content-lag correlation")
    parser.add_argument("--video-policy", choices=["drop", "delay"], default=None,
                        help="override REMOTE_RENDER_AUDIO_FIRST_VIDEO (default: .env)")
    parser.add_argument("--require-evidence", action="store_true",
                        help="exit 3 when measurements require manual review")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--headful", action="store_true")
    parser.add_argument("--keep-runtime", action="store_true")
    parser.add_argument("--no-warmup", action="store_true")
    args = parser.parse_args()

    gate_id = args.id or "AVSYNC-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    GATES.mkdir(parents=True, exist_ok=True)
    evidence_dir = GATES / gate_id
    evidence_dir.mkdir(parents=True, exist_ok=True)

    if args.port and not 8020 <= args.port <= 8039:
        parser.error("--port must be an isolated gate port in 8020..8039")
    port = free_port(args.port, args.port) if args.port else free_port()
    base = f"https://127.0.0.1:{port}"
    import yaml
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    avatar = cfg.get("avatar_id")

    print(f"[gate] id={gate_id} base={base} avatar={avatar}", flush=True)
    environment = {"base": base, "port": port, "avatar": avatar,
                   "content_phase": not args.no_content_phase,
                   "content_duration": args.content_duration,
                   "mouth_crop": [0.44, 0.20, 0.66, 0.42]}
    if args.no_warmup:
        environment["warmup"] = {"skipped": True}
    else:
        print("[gate] warming shared TTS/render ...", flush=True)
        environment["warmup"] = warm_services()

    runtime = setup_runtime(port, avatar)
    env_preview = load_env(ROOT / ".env")
    if args.video_policy:
        env_preview["REMOTE_RENDER_AUDIO_FIRST_VIDEO"] = args.video_policy
    env_preview.setdefault("REMOTE_RENDER_AUDIO_FIRST", "1")
    proc = start_app(runtime, port, args.video_policy)
    try:
        if not wait_status(base, proc, 60):
            print("[gate] FAIL: isolated app did not become ready", flush=True)
            stop_app(proc)
            return 2
        print("[gate] app ready; running browser measurement ...", flush=True)
        browser = run_browser(base, args.text, args.duration, args.headful,
                              content_text=("" if args.no_content_phase else args.content_text),
                              content_duration=args.content_duration)
        stop_app(proc)
        log_text = ""
        try:
            proc.log_path  # type: ignore[attr-defined]
            lv = runtime / "evidence" / "logs" / "livetalking.log"
            if lv.exists():
                log_text = lv.read_text(encoding="utf-8", errors="ignore")
            if proc.log_path.exists():  # type: ignore[attr-defined]
                log_text += "\n" + proc.log_path.read_text(encoding="utf-8", errors="ignore")
        except Exception as exc:
            environment["log_error"] = str(exc)[:200]

        analysis = analyze(browser["data"], log_text, proc.env, args.duration,  # type: ignore[attr-defined]
                           args.content_window)
        bundle = {
            "browser": browser,
            "analysis": analysis,
            "env": proc.env,  # type: ignore[attr-defined]
            "environment": environment,
        }
        checks = build_checks(bundle)
        bundle["checks"] = checks
        summary = summarize(checks)

        (evidence_dir / "samples.json").write_text(
            json.dumps(browser["data"].get("samples") or [], ensure_ascii=False) + "\n",
            encoding="utf-8")
        (evidence_dir / "frames.json").write_text(
            json.dumps(browser["data"].get("frames") or [], ensure_ascii=False) + "\n",
            encoding="utf-8")
        (evidence_dir / "marks.json").write_text(
            json.dumps(browser["data"].get("marks") or []) + "\n", encoding="utf-8")
        (evidence_dir / "metrics.json").write_text(
            json.dumps(browser.get("metrics") or {}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        if log_text:
            (evidence_dir / "app.log").write_text(log_text, encoding="utf-8")

        out_json = GATES / f"{gate_id}.json"
        out_md = GATES / f"{gate_id}.GATE.md"
        write_report(bundle, gate_id, out_json, out_md, evidence_dir)

        print(f"[gate] {summary['PASS']} PASS / {summary['FAIL']} FAIL / "
              f"{summary['REVIEW']} REVIEW / {summary['SKIP']} SKIP", flush=True)
        print(f"[gate] report: {out_md}", flush=True)
        if not args.keep_runtime:
            shutil.rmtree(runtime, ignore_errors=True)
        return gate_exit(summary, args.require_evidence)
    finally:
        try:
            stop_app(proc)
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
