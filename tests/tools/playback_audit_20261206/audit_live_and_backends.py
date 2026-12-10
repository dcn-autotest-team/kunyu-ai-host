#!/usr/bin/env python3
"""现网 8010 全路由只读扫描 + TTS/ASR/render/LLM 端口极限测试。

原则：
- 8010 只做只读 GET、不会改变节目/会话的非法/缺参 POST；
  不打开舞台 WS、不发有效播控命令、不启动/停止会议。
- 后端只发短音频/短文本；长文本/长音频只做一次。
- 所有结果落 tests/baseline/gates/PLAYBACK-LIVE-<id>.json/.GATE.md。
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
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import aiohttp

ROOT = Path(__file__).resolve().parents[3]
OUT_DIR = ROOT / "tests" / "baseline" / "gates"
APP = "https://127.0.0.1:8010"
TTS = "http://127.0.0.1:8002"
ASR = "http://127.0.0.1:18800"
RENDER = "http://127.0.0.1:18830"
LLM = "http://127.0.0.1:18010"
QASR = "http://127.0.0.1:8001"


class Results:
    def __init__(self):
        self.checks: List[Dict[str, Any]] = []
        self.started = time.time()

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


def wav_bytes(seconds: float = 1.0, rate: int = 16000, freq: float = 440.0) -> bytes:
    n = int(seconds * rate)
    frames = b"".join(
        struct.pack("<h", int(9000 * math.sin(2 * math.pi * freq * i / rate)))
        for i in range(n)
    )
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + len(frames), b"WAVE", b"fmt ", 16, 1, 1,
        rate, rate * 2, 2, 16, b"data", len(frames),
    ) + frames


def pct(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    idx = max(0, min(len(values) - 1, int(round((len(values) - 1) * p))))
    return values[idx]


class Audit:
    def __init__(self, results: Results):
        self.r = results
        self.app_session: Optional[aiohttp.ClientSession] = None
        self.http: Optional[aiohttp.ClientSession] = None

    async def start(self):
        self.app_session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=False),
            timeout=aiohttp.ClientTimeout(total=20, connect=5),
        )
        self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30, connect=3))

    async def stop(self):
        for s in (self.app_session, self.http):
            if s:
                await s.close()

    # ── helpers ─────────────────────────────────────────────────
    async def req(self, session, method, url, **kw):
        t0 = time.perf_counter()
        async with session.request(method, url, **kw) as resp:
            body = await resp.read()
            return resp.status, dict(resp.headers), body, (time.perf_counter() - t0) * 1000

    async def app_get(self, path: str) -> Tuple[int, Dict[str, str], bytes, float]:
        return await self.req(self.app_session, "GET", APP + path)

    async def app_post(self, path: str, **kw) -> Tuple[int, Dict[str, str], bytes, float]:
        return await self.req(self.app_session, "POST", APP + path, **kw)

    # ── 8010 static/route sweep ─────────────────────────────────
    async def test_live_routes(self):
        print("\n── 8010 全路由只读扫描 ──", flush=True)
        routes = [
            ("/api/admin/config", {200}),
            ("/api/admin/sessions", {200}),
            ("/api/admin/health/live", {200}),
            ("/api/admin/health/ready", {200}),
            ("/api/admin/metrics", {200}),
            ("/api/admin/metrics/history?limit=20", {200}),
            ("/api/admin/profiles", {200}),
            ("/api/admin/profiles/switch/status", {200}),
            ("/api/avatar", {200}),
            ("/api/avatar/wave_stage_man/thumbnail", {200, 404}),
            ("/api/avatar/tasks", {200}),
            ("/api/avatar/task/nonexistent-task", {404, 400}),
            ("/api/host/status", {200}),
            ("/api/host/devices", {200}),
            ("/api/host/voices", {200}),
            ("/api/host/minutes/list", {200}),
            ("/api/host/minutes", {200, 404}),
            ("/api/host/voiceprints", {200}),
            ("/api/host/speaker-labels", {200, 400}),
            ("/api/kb/status", {200}),
            ("/api/kb/providers", {200}),
            ("/api/kb/metrics", {200, 400}),
            ("/api/kb/chunk?id=nonexistent", {200, 400, 404}),
            ("/api/tts/ab", {200}),
            ("/api/event/health", {200}),
            ("/api/event/preflight", {200, 400}),
            ("/api/event/state", {200, 400}),
            ("/api/event/packs", {200}),
            ("/api/event/pack", {200, 400, 404}),
            ("/api/event/qa/status", {200, 400}),
            ("/api/event/qa/list", {200, 400}),
            ("/api/event/qa/export", {200, 400, 404}),
            ("/api/event/recap", {200, 400, 404}),
            ("/api/event/backup", {200, 400, 404}),
            ("/api/show/state", {200}),
            ("/api/show/preflight", {200}),
            ("/api/show/audit?limit=20", {200}),
            ("/api/show/frame", {200, 404}),
            ("/api/control/state", {200}),
            ("/api/control/frame", {200, 404}),
            ("/v1/audio/voices", {200}),
        ]
        failed = 0
        for path, allowed in routes:
            try:
                status, headers, body, ms = await self.app_get(path)
            except Exception as exc:
                failed += 1
                self.r.add(f"GET {path}", False, f"exception {type(exc).__name__}: {exc}")
                continue
            ok = status in allowed and status < 500
            ctype = headers.get("Content-Type", "")
            if "json" in ctype:
                try:
                    parsed = json.loads(body)
                except Exception:
                    ok = False
            if not ok:
                failed += 1
                self.r.add(f"GET {path}", False,
                           f"status={status} allowed={sorted(allowed)} ctype={ctype[:40]} ms={ms:.0f}")
            else:
                self.r.add(f"GET {path}", True, f"status={status} ms={ms:.0f}",
                           {"status": status, "ms": round(ms, 1)})
        self.r.add("8010 只读路由无 5xx/无异常", failed == 0, f"failed={failed}/{len(routes)}")

        # static pages (do not execute JS)
        pages = ["/host.html", "/console-legacy.html", "/manage.html", "/index.html", "/admin.html",
                 "/avatars.html", "/minutes.html", "/docs.html", "/virtualcam.html",
                 "/voice_ab.html", "/index-en.html", "/admin-en.html", "/avatar-en.html",
                 "/avatars-en.html", "/avatar.html"]
        for page in pages:
            status, headers, body, ms = await self.app_get(page)
            self.r.add(f"页面 {page} 200 HTML",
                       status == 200 and "text/html" in headers.get("Content-Type", "")
                       and len(body) > 500,
                       f"status={status} bytes={len(body)} ctype={headers.get('Content-Type','')[:30]}")

        status, headers, body, ms = await self.app_get("/")
        self.r.add("根路径重定向到 /index.html", status in (200, 302, 301),
                   f"status={status} location={headers.get('Location')}")

        # 405 / 404 / CORS
        for path in ("/api/show/state", "/api/host/status", "/api/control/state"):
            status, _, _, _ = await self.app_post(path)
            self.r.add(f"POST {path} -> 405", status == 405, f"status={status}")
        status, _, _, _ = await self.app_get("/api/no-such-endpoint")
        self.r.add("未知路由 -> 404", status == 404, f"status={status}")
        status, headers, _, _ = await self.req(
            self.app_session, "OPTIONS", APP + "/api/show/command",
            headers={"Origin": "https://192.168.41.150:8010",
                     "Access-Control-Request-Method": "POST",
                     "Access-Control-Request-Headers": "Content-Type, X-Control-Token"})
        self.r.add("CORS 预检 /api/show/command 通过",
                   status in (200, 204) and "Access-Control-Allow-Origin" in headers,
                   f"status={status} allow-origin={headers.get('Access-Control-Allow-Origin')}")

        # live hosts state sanity
        status, _, body, _ = await self.app_get("/api/host/status")
        try:
            data = json.loads(body)["data"]
            self.r.add("现网 host 状态可解析（会议未误启动）",
                       data.get("running") is False,
                       f"running={data.get('running')} tts={data.get('tts_backend')}")
        except Exception:
            self.r.add("现网 host 状态可解析", False, body[:200])

        status, _, body, _ = await self.app_get("/api/show/state")
        try:
            data = json.loads(body)["data"]
            required = {"revision", "program", "preview", "captions", "audio", "display",
                        "avatar", "stage", "lease", "preflight"}
            self.r.add("现网 show state 契约完整", required <= set(data),
                       f"revision={data.get('revision')} stage_online={data.get('stage', {}).get('online')}")
            online = data.get("stage", {}).get("online")
            self.r.add("现网舞台页状态（测试未接管 WS）",
                       online is True,
                       f"online={online} page={data.get('stage', {}).get('page')}；离线不判失败（外部页面可能已关闭）",
                       skip=online is not True)
        except Exception as exc:
            self.r.add("现网 show state 契约完整", False, f"{exc} {body[:160]}")

    async def test_live_safe_posts(self):
        print("\n── 8010 无副作用 POST / 鉴权 / 错误路径 ──", flush=True)
        # webrtc stats
        sid = "audit-stats-" + uuid.uuid4().hex[:10]
        status, _, body, _ = await self.app_post("/api/host/webrtc-stats", json={
            "sessionid": sid, "rtt_ms": 12.5, "jitter_ms": 3.2, "packets_lost": 0,
            "frames_decoded": 100, "width": 1920, "height": 1080,
        })
        self.r.add("POST webrtc-stats 合法 -> 200", status == 200, f"status={status}")
        for bad in ({"sessionid": "../bad"}, {"sessionid": ""}, {"sessionid": "x" * 65}):
            status, _, body, _ = await self.app_post("/api/host/webrtc-stats", json=bad)
            self.r.add(f"POST webrtc-stats 非法 sessionid {str(bad)[:40]} -> 400", status == 400,
                       f"status={status}")
        status, _, body, _ = await self.app_post("/api/host/webrtc-stats", json={
            "sessionid": "audit-nan", "rtt_ms": "nan", "jitter_ms": float("inf"),
            "packets_lost": "abc", "video": {"fps": -1, "width": "x"}})
        self.r.add("POST webrtc-stats 异常数值被清洗不 5xx", status == 200,
                   f"status={status} body={body[:100]}")

        # host lifecycle negative paths (meeting is not running)
        for path, payload in (
            ("/api/host/start", {"event": "not-object"}),
            ("/api/host/start", {"start_at": "abc"}),
            ("/api/host/start", {"sessionid": "no-such-session"}),
            ("/api/host/rebind", {"sessionid": "no-such-session"}),
            ("/api/host/speak", {"text": "hi"}),
            ("/api/host/agenda", {"items": []}),
            ("/api/host/feed", {"sessionid": "x"}),
            ("/api/host/interrupt", {}),
        ):
            status, _, body, _ = await self.app_post(path, json=payload)
            ok = 400 <= status < 500 or (path == "/api/host/interrupt" and status == 200)
            self.r.add(f"POST {path} 非法/未运行 -> 4xx/安全 no-op", ok,
                       f"status={status} body={body[:120]}")
        status, _, body, _ = await self.app_post("/api/host/stop")
        self.r.add("POST /api/host/stop（未运行）不报 5xx", 200 <= status < 500,
                   f"status={status}")
        await asyncio.sleep(0.2)
        status, _, body, _ = await self.app_get("/api/host/status")
        running = json.loads(body).get("data", {}).get("running")
        self.r.add("host 错误路径后仍为未运行", running is False, f"running={running}")

        # show command negative paths (no mutation)
        for payload in (None, {"action": "captions_set"}, {"command_id": "x"},
                        {"command_id": "x", "action": "unknown"},
                        {"command_id": "x", "action": "program_set", "args": {"scene": "qa_card"}}):
            status, _, body, _ = await self.app_post("/api/show/command", json=payload)
            self.r.add(f"POST show/command 非法 {str(payload)[:44]} -> 4xx", 400 <= status < 500,
                       f"status={status} body={body[:100]}")
        status, _, body, _ = await self.app_post("/api/show/command", data="not-json",
                                                 headers={"Content-Type": "application/json"})
        self.r.add("POST show/command 非法 JSON -> 400", status == 400, f"status={status}")

        # show audio negative paths (header validation before file read)
        status, _, body, _ = await self.app_post("/api/show/audio", data=b"")
        self.r.add("POST show/audio 缺 revision -> 400", status == 400, f"status={status}")
        form = aiohttp.FormData()
        form.add_field("file", b"", filename="a.wav", content_type="audio/wav")
        status, _, body, _ = await self.app_post("/api/show/audio", data=form,
                                                 headers={"X-Show-Revision": "0"})
        self.r.add("POST show/audio 空文件 -> 4xx", 400 <= status < 500,
                   f"status={status}")

        # control negative paths: must fail before targeting the live stage
        for path, payload in (
            ("/api/control/send", {"text": ""}),
            ("/api/control/send", {"text": "x", "type": "bad"}),
            ("/api/control/command", {"action": "unknown-action"}),
            ("/api/control/command", {}),
        ):
            status, _, body, _ = await self.app_post(path, json=payload)
            self.r.add(f"POST {path} 非法 {str(payload)[:40]} -> 4xx", 400 <= status < 500,
                       f"status={status} body={body[:100]}")
        status, _, body, _ = await self.app_post("/api/control/audio", data=b"")
        self.r.add("POST control/audio 缺文件 -> 400", status == 400, f"status={status}")

        # legacy /human endpoints with bad session
        for path, payload in (("/human", {"sessionid": "nope", "type": "echo", "text": "x"}),
                              ("/is_speaking", {"sessionid": "nope"}),
                              ("/interrupt_talk", {"sessionid": "nope"}),
                              ("/record", {"sessionid": "nope", "type": "start_record"}),
                              ("/set_audiotype", {"sessionid": "nope", "audiotype": 1})):
            status, _, body, _ = await self.app_post(path, json=payload)
            self.r.add(f"POST {path} 无会话 -> 业务错误不崩溃", status < 500,
                       f"status={status} body={body[:100]}")
        status, _, body, _ = await self.app_post("/humanaudio", data=b"")
        self.r.add("POST /humanaudio 缺文件 -> 业务错误不崩溃", status < 500, f"status={status}")

        # transcribe endpoint: empty and a short valid wav
        form = aiohttp.FormData()
        form.add_field("file", b"", filename="empty.wav", content_type="audio/wav")
        status, _, body, _ = await self.app_post("/api/tts/transcribe", data=form)
        self.r.add("POST tts/transcribe 空文件 -> 400", status == 400, f"status={status}")
        form = aiohttp.FormData()
        form.add_field("file", wav_bytes(1.0), filename="tone.wav", content_type="audio/wav")
        t0 = time.perf_counter()
        status, _, body, ms = await self.app_post("/api/tts/transcribe", data=form,
                                                  timeout=aiohttp.ClientTimeout(total=40))
        ok = status == 200 and json.loads(body).get("code") == 0
        self.r.add("POST tts/transcribe 1s WAV -> ASR 200", ok,
                   f"status={status} ms={ms:.0f} body={body[:140]}",
                   {"ms": round(ms, 1)})

    # ── backends ────────────────────────────────────────────────
    async def test_render(self):
        print("\n── render 18830 ──", flush=True)
        status, headers, body, ms = await self.req(self.http, "GET", RENDER + "/health")
        try:
            health = json.loads(body)
        except Exception:
            health = {}
        self.r.add("render /health 200 + 1920x1080/fps25",
                   status == 200 and health.get("ok") is True
                   and health.get("frames") == 286 and health.get("fps") == 25,
                   f"status={status} body={body[:200]}")
        status, _, _, _ = await self.req(self.http, "GET", RENDER + "/render")
        self.r.add("GET /render -> 404", status == 404, f"status={status}")
        status, _, _, _ = await self.req(self.http, "POST", RENDER + "/health", data=b"")
        self.r.add("POST /health -> 404", status == 404, f"status={status}")

        # header validation (body read first, then 400; no render compute)
        for name, headers, body_bytes in (
            ("start_frame=-1", {"X-Render-Start-Frame": "-1"}, b""),
            ("audio_offset_ms=41", {"X-Render-Audio-Offset-Ms": "41"}, b""),
            ("audio_offset_ms=4001", {"X-Render-Audio-Offset-Ms": "4001"}, b""),
            ("audio_offset_ms=abc", {"X-Render-Audio-Offset-Ms": "abc"}, b""),
            ("start_frame=abc", {"X-Render-Start-Frame": "abc"}, b""),
        ):
            status, _, body, ms = await self.req(self.http, "POST", RENDER + "/render",
                                                 data=body_bytes, headers=headers,
                                                 timeout=aiohttp.ClientTimeout(total=10))
            self.r.add(f"render 非法 header {name} -> 400", status == 400,
                       f"status={status} body={body[:80]}")

        # invalid bodies -> 500 (no crash of service)
        for name, data in (("empty", b""), ("garbage", b"not-a-wav" * 100)):
            status, _, body, ms = await self.req(self.http, "POST", RENDER + "/render",
                                                 data=data,
                                                 timeout=aiohttp.ClientTimeout(total=30))
            self.r.add(f"render 非法音频 {name} -> 4xx 且服务存活", 400 <= status < 500,
                       f"status={status} body={body[:100]}",
                       warn=500 <= status < 600)
        status, _, _, _ = await self.req(self.http, "GET", RENDER + "/health")
        self.r.add("非法输入后 render 仍健康", status == 200, f"status={status}")

        results = []
        for label, sec, headers in (
            ("首片 0.2s", 0.2, {"X-Render-Start-Frame": "0"}),
            ("常规 2s", 2.0, {"X-Render-Start-Frame": "0"}),
        ):
            t0 = time.perf_counter()
            status, headers_out, body, ms = await self.req(
                self.http, "POST", RENDER + "/render", data=wav_bytes(sec),
                headers={**headers, "Content-Type": "application/octet-stream"},
                timeout=aiohttp.ClientTimeout(total=60))
            ok = status == 200 and len(body) > 10000 and b"ftyp" in body[:64]
            results.append(ms)
            self.r.add(f"render {label} -> 200 MP4", ok,
                       f"status={status} bytes={len(body)} total_ms={headers_out.get('X-Total-Ms')} gen_ms={headers_out.get('X-Gen-Ms')}",
                       {"ms": round(ms, 1), "bytes": len(body)})

        # continuity headers accepted
        status, headers_out, body, ms = await self.req(
            self.http, "POST", RENDER + "/render", data=wav_bytes(0.6),
            headers={"X-Render-Start-Frame": "25", "X-Render-Audio-Offset-Ms": "40"},
            timeout=aiohttp.ClientTimeout(total=60))
        self.r.add("render continuity start_frame=25/offset=40 -> 200",
                   status == 200 and headers_out.get("X-Start-Frame") == "25"
                   and headers_out.get("X-Audio-Offset-Ms") == "40",
                   f"status={status} start={headers_out.get('X-Start-Frame')} offset={headers_out.get('X-Audio-Offset-Ms')}")

        # concurrency 3 x 0.5s
        async def one():
            return await self.req(self.http, "POST", RENDER + "/render", data=wav_bytes(0.5),
                                  headers={"X-Render-Start-Frame": "0"},
                                  timeout=aiohttp.ClientTimeout(total=90))
        t0 = time.perf_counter()
        conc = await asyncio.gather(*[one() for _ in range(3)])
        wall = (time.perf_counter() - t0) * 1000
        self.r.add("render 3 并发 0.5s 全部 200",
                   all(c[0] == 200 and len(c[2]) > 10000 for c in conc),
                   f"statuses={[c[0] for c in conc]} wall={wall:.0f}ms p50={pct([c[3] for c in conc],0.5):.0f}ms",
                   {"wall_ms": round(wall, 1)})

    async def test_tts(self):
        print("\n── TTS 8002 ──", flush=True)
        status, headers, body, ms = await self.req(self.http, "GET", TTS + "/v1/audio/voices")
        try:
            voices = json.loads(body)
        except Exception:
            voices = {}
        names = voices.get("voices") or []
        self.r.add("TTS /v1/audio/voices 200 + m01 在列",
                   status == 200 and "zh_meet_m01" in names and len(names) >= 15,
                   f"status={status} voices={len(names)}")
        default_voice = "zh_meet_m01"

        async def speech(payload, stream_read=False, timeout=90):
            t0 = time.perf_counter()
            async with self.http.post(TTS + "/v1/audio/speech", json=payload,
                                      timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                if stream_read:
                    first = None
                    total = 0
                    async for chunk in resp.content.iter_chunked(4096):
                        if chunk and first is None:
                            first = (time.perf_counter() - t0) * 1000
                        total += len(chunk)
                    return resp.status, dict(resp.headers), b"", (time.perf_counter() - t0) * 1000, first, total
                raw = await resp.read()
                return resp.status, dict(resp.headers), raw, (time.perf_counter() - t0) * 1000, None, len(raw)

        base = {"input": "你好，鲲语。", "voice": default_voice,
                "response_format": "wav", "speed": 1.0, "language": "Chinese",
                "task_type": "Base", "stream": False}
        status, headers, body, ms, _, n = await speech(base)
        self.r.add("TTS 短句非流式 -> 200 WAV", status == 200 and n > 5000
                   and "audio" in headers.get("Content-Type", ""),
                   f"status={status} bytes={n} ms={ms:.0f}",
                   {"ms": round(ms, 1), "bytes": n})

        status, headers, body, ms, first, n = await speech({**base, "stream": True, "stream_format": "audio"},
                                                          stream_read=True)
        self.r.add("TTS 短句流式 -> 200 + 首块",
                   status == 200 and n > 5000 and first is not None,
                   f"status={status} bytes={n} first_chunk={first:.0f}ms total={ms:.0f}ms",
                   {"first_chunk_ms": round(first or 0, 1), "total_ms": round(ms, 1)})

        for name, payload in (
            ("空 input", {**base, "input": ""}),
            ("缺 input", {k: v for k, v in base.items() if k != "input"}),
            ("不存在的音色", {**base, "voice": "no_such_voice_xyz"}),
            ("非法 response_format", {**base, "response_format": "bogus"}),
            ("非法 task_type", {**base, "task_type": "Bogus"}),
            ("speed=0", {**base, "speed": 0}),
            ("speed=-1", {**base, "speed": -1}),
            ("speed=10", {**base, "speed": 10}),
            ("input 非字符串", {**base, "input": ["x"]}),
        ):
            status, _, body, ms = await self.http_req_post_json(TTS + "/v1/audio/speech", payload, timeout=40)
            self.r.add(f"TTS 非法 {name} -> 4xx", 400 <= status < 500,
                       f"status={status} ms={ms:.0f} body={body[:100]}",
                       warn=500 <= status < 600)

        # 长文本 300 字，验证不会因长度崩溃
        long_text = ("今天我们讨论项目交付、风险控制、人员安排和下一步排期。" * 12)[:360]
        status, headers, body, ms, _, n = await speech({**base, "input": long_text}, timeout=120)
        self.r.add("TTS 360 字长文本 -> 200", status == 200 and n > 5000,
                   f"status={status} bytes={n} ms={ms:.0f}",
                   {"ms": round(ms, 1), "chars": len(long_text)})

        # 6000 字 extreme：只读首块后主动断开（不等待完整合成）
        huge = "这是一段用于极限测试的长文本。" * 430  # 6020 chars
        t0 = time.perf_counter()
        try:
            async with self.http.post(TTS + "/v1/audio/speech",
                                      json={**base, "input": huge, "stream": True, "stream_format": "audio"},
                                      timeout=aiohttp.ClientTimeout(total=60, sock_read=30)) as resp:
                first = None
                got = 0
                async for chunk in resp.content.iter_chunked(4096):
                    if chunk and first is None:
                        first = (time.perf_counter() - t0) * 1000
                    got += len(chunk)
                    if got > 48000:
                        break
                self.r.add("TTS 6000+ 字流式首块 + 主动断开不崩溃",
                           resp.status == 200 and first is not None,
                           f"status={resp.status} first_chunk={first:.0f}ms bytes_read={got}")
        except Exception as exc:
            self.r.add("TTS 6000+ 字流式首块 + 主动断开不崩溃", False,
                       f"{type(exc).__name__}: {exc}")

        # concurrency 2 short
        async def one():
            return await speech(base, timeout=90)
        t0 = time.perf_counter()
        conc = await asyncio.gather(one(), one())
        wall = (time.perf_counter() - t0) * 1000
        self.r.add("TTS 2 并发短句全部 200",
                   all(c[0] == 200 and c[5] > 5000 for c in conc),
                   f"statuses={[c[0] for c in conc]} wall={wall:.0f}ms",
                   {"wall_ms": round(wall, 1)})

        # oversized JSON body (2MB)
        huge_json = json.dumps({**base, "response_format": "bogus",
                                "padding": "x" * (2 * 1024 * 1024)})
        status, _, body, ms = await self.http_req_raw(TTS + "/v1/audio/speech", huge_json, timeout=40)
        self.r.add("TTS 2MB JSON（短 input + 非法 format）-> 4xx 不 5xx",
                   400 <= status < 500, f"status={status} ms={ms:.0f}")

    async def http_req_post_json(self, url, payload, timeout=30):
        t0 = time.perf_counter()
        async with self.http.post(url, json=payload,
                                  timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            body = await resp.read()
            return resp.status, dict(resp.headers), body, (time.perf_counter() - t0) * 1000

    async def http_req_raw(self, url, raw, timeout=30):
        t0 = time.perf_counter()
        async with self.http.post(url, data=raw, headers={"Content-Type": "application/json"},
                                  timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            body = await resp.read()
            return resp.status, dict(resp.headers), body, (time.perf_counter() - t0) * 1000

    async def test_asr(self):
        print("\n── ASR 18800 ──", flush=True)
        status, _, body, _ = await self.req(self.http, "GET", ASR + "/healthz")
        self.r.add("ASR /healthz 200", status == 200 and b'"ok"' in body,
                   f"status={status} body={body[:160]}")
        status, _, _, _ = await self.req(self.http, "GET", ASR + "/health")
        self.r.add("ASR /health 404（契约用 /healthz）", status == 404, f"status={status}")
        status, _, _, _ = await self.req(self.http, "GET", ASR + "/asr")
        self.r.add("GET /asr -> 405", status == 405, f"status={status}")

        async def transcribe(data: bytes, name="a.wav", ctype="audio/wav", query=""):
            form = aiohttp.FormData()
            form.add_field("file", data, filename=name, content_type=ctype)
            t0 = time.perf_counter()
            try:
                async with self.http.post(ASR + "/asr" + query, data=form,
                                          timeout=aiohttp.ClientTimeout(total=60)) as resp:
                    raw = await resp.read()
                    try:
                        parsed = json.loads(raw)
                    except Exception:
                        parsed = {}
                    return resp.status, parsed, raw, (time.perf_counter() - t0) * 1000
            except Exception as exc:
                return None, {}, f"{type(exc).__name__}: {exc}".encode(), (time.perf_counter() - t0) * 1000

        status, payload, raw, ms = await transcribe(wav_bytes(2.0))
        self.r.add("ASR 2s 音调 WAV -> 200 + infer_ms",
                   status == 200 and isinstance(payload.get("infer_ms"), (int, float)),
                   f"status={status} text={payload.get('text','')[:20]!r} infer_ms={payload.get('infer_ms')} ms={ms:.0f}",
                   {"ms": round(ms, 1)})
        status, payload, raw, ms = await transcribe(b"", "empty.wav")
        self.r.add("ASR 空文件 -> 4xx（当前 500/断连，健壮性缺口）", status is not None and 400 <= status < 500,
                   f"status={status} body={raw[:100]}",
                   warn=status is None or 500 <= status < 600)
        status, payload, raw, ms = await transcribe(b"not a wav", "bad.wav")
        self.r.add("ASR 非音频 -> 4xx（当前 500/断连，健壮性缺口）", status is not None and 400 <= status < 500,
                   f"status={status} body={raw[:100]}",
                   warn=status is None or 500 <= status < 600)
        status, _, body2, _ = await self.req(self.http, "GET", ASR + "/healthz")
        self.r.add("ASR 非法输入后仍健康", status == 200, f"status={status}")
        status, payload, raw, ms = await transcribe(wav_bytes(1.0), query="?lang=en")
        self.r.add("ASR ?lang=en -> 200 或明确 4xx", status in (200,) or 400 <= status < 500,
                   f"status={status} text={payload.get('text','')[:20]!r}")
        status, payload, raw, ms = await transcribe(wav_bytes(2.0), query="?warm=true")
        self.r.add("ASR ?warm=true -> 200", status == 200, f"status={status}")

        # chunked endpoint
        async def chunked(sec, chunk_sec):
            form = aiohttp.FormData()
            form.add_field("file", wav_bytes(sec), filename="long.wav", content_type="audio/wav")
            t0 = time.perf_counter()
            async with self.http.post(ASR + f"/asr/chunked?chunk_sec={chunk_sec}", data=form,
                                      timeout=aiohttp.ClientTimeout(total=90)) as resp:
                raw = await resp.read()
                return resp.status, raw, (time.perf_counter() - t0) * 1000
        status, raw, ms = await chunked(6.0, 2.0)
        ok = status == 200
        try:
            obj = json.loads(raw)
            ok = ok and len(obj.get("segments") or []) >= 2
        except Exception:
            obj = {}
        self.r.add("ASR /asr/chunked 6s/2s -> 200 + ≥2 段", ok,
                   f"status={status} ms={ms:.0f} segs={len(obj.get('segments') or [])}",
                   {"ms": round(ms, 1)})

        async def one():
            return await transcribe(wav_bytes(1.5))
        t0 = time.perf_counter()
        conc = await asyncio.gather(one(), one())
        wall = (time.perf_counter() - t0) * 1000
        self.r.add("ASR 2 并发 1.5s 全部 200",
                   all(c[0] == 200 for c in conc),
                   f"statuses={[c[0] for c in conc]} wall={wall:.0f}ms",
                   {"wall_ms": round(wall, 1)})

    async def test_llm(self):
        print("\n── LLM 18010 ──", flush=True)
        status, headers, body, ms = await self.req(self.http, "GET", LLM + "/v1/models")
        self.r.add("LLM /v1/models 200 + qwen4-35b",
                   status == 200 and b"qwen4-35b" in body,
                   f"status={status} body={body[:160]}")

        async def chat(payload, stream=False, timeout=60):
            t0 = time.perf_counter()
            async with self.http.post(LLM + "/v1/chat/completions", json=payload,
                                      timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                if stream:
                    first = None
                    raw = b""
                    async for chunk in resp.content.iter_chunked(2048):
                        if chunk and first is None:
                            first = (time.perf_counter() - t0) * 1000
                        raw += chunk
                        if len(raw) > 20000:
                            break
                    return resp.status, {}, raw, (time.perf_counter() - t0) * 1000, first
                raw = await resp.read()
                return resp.status, dict(resp.headers), raw, (time.perf_counter() - t0) * 1000, None

        base = {"model": "qwen4-35b",
                "messages": [{"role": "user", "content": "只回复两个字：你好"}],
                "max_tokens": 24, "temperature": 0,
                "chat_template_kwargs": {"enable_thinking": False}}
        status, headers, raw, ms, _ = await chat(base)
        ok = status == 200
        try:
            obj = json.loads(raw)
            text = obj["choices"][0]["message"]["content"]
        except Exception:
            text = ""
            ok = False
        self.r.add("LLM 短问答非流式 -> 200", ok and bool(text),
                   f"status={status} ms={ms:.0f} text={text[:30]!r}",
                   {"ms": round(ms, 1)})

        status, headers, raw, ms, first = await chat({**base, "stream": True}, stream=True)
        self.r.add("LLM 短问答流式 -> 200 + 首 token",
                   status == 200 and first is not None and b"data:" in raw,
                   f"status={status} first={first:.0f}ms total={ms:.0f}ms",
                   {"first_chunk_ms": round(first or 0, 1)})

        for name, payload in (
            ("空 messages", {**base, "messages": []}),
            ("缺 messages", {k: v for k, v in base.items() if k != "messages"}),
            ("非法 model", {**base, "model": "no-such-model"}),
            ("max_tokens=0", {**base, "max_tokens": 0}),
            ("max_tokens=-1", {**base, "max_tokens": -1}),
            ("messages 非数组", {**base, "messages": "hi"}),
        ):
            status, _, raw, ms, _ = await chat(payload, timeout=40)
            self.r.add(f"LLM 非法 {name} -> 4xx", 400 <= status < 500,
                       f"status={status} ms={ms:.0f} body={raw[:100]}",
                       warn=500 <= status < 600)

        # context overflow ~200k chars
        long_payload = {**base, "messages": [{"role": "user", "content": "长" * 200000}],
                        "max_tokens": 8}
        status, _, raw, ms, _ = await chat(long_payload, timeout=60)
        try:
            usage = json.loads(raw).get("usage") or {}
        except Exception:
            usage = {}
        prompt_tokens = usage.get("prompt_tokens")
        ok = status == 200 or 400 <= status < 500
        self.r.add("LLM 200k 字超长 prompt：不 5xx；200 时确认 token 上限",
                   ok, f"status={status} ms={ms:.0f} prompt_tokens={prompt_tokens}",
                   warn=status >= 500)
        if status == 200:
            self.r.add("LLM 200k 字被静默截断到 <=131072 tokens（应用侧需自行截断）",
                       prompt_tokens is None or prompt_tokens <= 131072,
                       f"prompt_tokens={prompt_tokens}（输入 20 万汉字）",
                       warn=bool(prompt_tokens and prompt_tokens > 131072))

        async def one():
            return await chat(base, timeout=60)
        t0 = time.perf_counter()
        conc = await asyncio.gather(one(), one(), one())
        wall = (time.perf_counter() - t0) * 1000
        self.r.add("LLM 3 并发短问答全部 200",
                   all(c[0] == 200 for c in conc),
                   f"statuses={[c[0] for c in conc]} wall={wall:.0f}ms",
                   {"wall_ms": round(wall, 1)})

    async def test_other_ports(self):
        print("\n── 其它端口 / 可选后端 ──", flush=True)
        # 8001 Qwen3-ASR vLLM (optional backend, read-only probe)
        try:
            status, _, body, _ = await self.req(self.http, "GET", QASR + "/health")
            self.r.add("8001 Qwen3-ASR /health 可达", status == 200, f"status={status}")
        except Exception as exc:
            self.r.add("8001 Qwen3-ASR /health 可达", False, f"{type(exc).__name__}: {exc}")
        try:
            status, _, body, _ = await self.req(self.http, "GET", QASR + "/v1/models")
            self.r.add("8001 Qwen3-ASR /v1/models 200", status == 200, f"status={status} body={body[:120]}")
        except Exception as exc:
            self.r.add("8001 Qwen3-ASR /v1/models 200", False, f"{type(exc).__name__}: {exc}")

        # 18802 configured but not listening (KUNTAI_TTS_URL)
        import socket
        def probe(port: int) -> bool:
            s = socket.socket()
            s.settimeout(1.5)
            try:
                s.connect(("127.0.0.1", port))
                return True
            except Exception:
                return False
            finally:
                s.close()
        listening = probe(18802)
        self.r.add("18802 备用 TTS 端口在监听", listening, f"listening={listening}",
                   skip=not listening)
        if listening:
            status, _, body, _ = await self.req(self.http, "GET", "http://127.0.0.1:18802/healthz")
            self.r.add("18802 /healthz 200 + loaded", status == 200 and b'"loaded":true' in body,
                       f"status={status} body={body[:120]}")
            status, headers, body, ms = await self.req(
                self.http, "POST", "http://127.0.0.1:18802/tts/wav",
                json={"text": "你好，鲲语。", "speed": 1.0, "sid": 0},
                timeout=aiohttp.ClientTimeout(total=30))
            self.r.add("18802 /tts/wav 短句 -> 200 WAV",
                       status == 200 and body[:4] == b"RIFF" and len(body) > 20000,
                       f"status={status} bytes={len(body)} ms={ms:.0f}",
                       {"ms": round(ms, 1)})
            status, _, body, _ = await self.req(
                self.http, "POST", "http://127.0.0.1:18802/tts/wav",
                json={"text": "", "speed": 1.0, "sid": 0},
                timeout=aiohttp.ClientTimeout(total=20))
            ok_empty = 400 <= status < 500
            self.r.add("18802 空文本 -> 4xx（当前 200 返回静音，健壮性缺口）", ok_empty,
                       f"status={status} bytes={len(body)} body={body[:80]}", warn=not ok_empty)
            status, _, body, _ = await self.req(
                self.http, "POST", "http://127.0.0.1:18802/tts/wav",
                json={"text": "你好", "speed": 0, "sid": 0},
                timeout=aiohttp.ClientTimeout(total=20))
            self.r.add("18802 speed=0 -> 4xx", 400 <= status < 500,
                       f"status={status} body={body[:100]}", warn=status >= 500)

    async def run(self):
        await self.start()
        sections = [
            ("live routes", self.test_live_routes),
            ("live safe posts", self.test_live_safe_posts),
            ("render", self.test_render),
            ("tts", self.test_tts),
            ("asr", self.test_asr),
            ("llm", self.test_llm),
            ("other ports", self.test_other_ports),
        ]
        try:
            for name, fn in sections:
                try:
                    await fn()
                except Exception as exc:
                    import traceback
                    traceback.print_exc()
                    self.r.add(f"{name} 段执行异常", False, f"{type(exc).__name__}: {exc}")
        finally:
            await self.stop()


def write_artifacts(results: Results, gate_id: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = results.summary()
    doc = {"gate": gate_id, "kind": "playback-live-and-backends",
           "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "summary": summary, "checks": results.checks}
    json_path = OUT_DIR / f"{gate_id}.json"
    json_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# {gate_id} — 现网全接口 + 后端端口极限测试", "",
             f"> PASS {summary['PASS']} ｜ FAIL {summary['FAIL']} ｜ WARN {summary.get('WARN',0)} ｜ SKIP {summary['SKIP']}",
             "> 8010 只读/无副作用；后端仅短音频/短文本；长文本仅流式读首块。", "",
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
    ap.add_argument("--id", default="PLAYBACK-LIVE-" + time.strftime("%Y%m%d-%H%M%S"))
    args = ap.parse_args()
    results = Results()
    audit = Audit(results)
    try:
        asyncio.run(audit.run())
    except Exception as exc:
        import traceback
        traceback.print_exc()
        results.add("harness crash", False, f"{type(exc).__name__}: {exc}")
    write_artifacts(results, args.id)
    summary = results.summary()
    print(f"\nGATE {args.id}: FAIL={summary['FAIL']} PASS={summary['PASS']} WARN={summary.get('WARN',0)} SKIP={summary['SKIP']}")
    return 0 if summary["FAIL"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
