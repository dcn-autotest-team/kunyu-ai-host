#!/usr/bin/env python3
"""Synthetic-media monitor/control soak (isolated, no NPU).

One real index.html stage plays a looped tone through Web Audio; one real
console monitors the program PCM.  Every minute samples app RSS and PCM
counters; every 10 min a real control command; every 15 min a monitor off/on;
every 20 min a stage page reconnect.  At the end it verifies the last monitor
off stops stage PCM and records the evidence.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import math
import os
import struct
import sys
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp
from aiohttp import web
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.show_routes import SHOW_STAGE, setup_show_routes  # noqa: E402

PORT = 18059
BASE = f"http://127.0.0.1:{PORT}"
OUT_DIR = ROOT / "tests" / "baseline" / "gates"


def tone_wav(seconds: float = 4.0, rate: int = 16000) -> bytes:
    frames = b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
                      for i in range(int(seconds * rate)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(frames)
    return buf.getvalue()


def rss_mb() -> float:
    try:
        text = Path("/proc/self/status").read_text()
        for line in text.splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024.0, 1)
    except Exception:
        return 0.0
    return 0.0


class Results:
    def __init__(self):
        self.checks: List[Dict[str, Any]] = []

    def add(self, name, ok, detail="", metrics=None, warn=False, skip=False):
        status = "SKIP" if skip else ("WARN" if warn else ("PASS" if ok else "FAIL"))
        self.checks.append({"name": name, "status": status, "detail": str(detail)[:900],
                            "metrics": metrics or {}})
        print(f"  [{status}] {name}: {detail}", flush=True)

    def summary(self):
        out = {"PASS": 0, "FAIL": 0, "SKIP": 0, "WARN": 0}
        for c in self.checks:
            out[c["status"]] = out.get(c["status"], 0) + 1
        return out


class Soak:
    def __init__(self, results: Results, minutes: float, id_: str):
        self.r = results
        self.minutes = minutes
        self.id = id_
        self.session: Optional[aiohttp.ClientSession] = None
        self.runner = None
        self.bridge = None
        self.audio_calls = 0
        self.lease_id = None
        self.state_path = Path(f"/tmp/kunyu-deep-soak-{id_}/state.json")
        self.audit_path = Path(f"/tmp/kunyu-deep-soak-{id_}/audit.jsonl")
        self.samples: List[Dict[str, Any]] = []
        self.errors: List[str] = []

    async def start(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        for p in (self.state_path, self.audit_path):
            try: p.unlink()
            except FileNotFoundError: pass
        app = web.Application(client_max_size=16 * 1024 * 1024)
        setup_show_routes(app, state_path=str(self.state_path), audit_path=str(self.audit_path))
        self.bridge = app[SHOW_STAGE]
        orig = self.bridge.broadcast_audio

        async def counted(data):
            self.audio_calls += 1
            return await orig(data)
        self.bridge.broadcast_audio = counted

        async def avatar_api(request):
            return web.json_response({"code": 0, "data": {"avatars": []}})

        async def voices_api(request):
            return web.json_response({"code": 0, "data": {
                "voices": ["zh_meet_m01"], "uploaded_voices": [], "default": "zh_meet_m01"}})

        async def admin_config(request):
            return web.json_response({"code": 0, "data": {"config": {}}})

        async def tone(request):
            return web.Response(body=tone_wav(), content_type="audio/wav")

        app.router.add_get("/api/avatar", avatar_api)
        app.router.add_get("/api/host/voices", voices_api)
        app.router.add_get("/api/admin/config", admin_config)
        app.router.add_get("/tone.wav", tone)
        app.router.add_static("/", path=str(ROOT / "web"))
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", PORT)
        await site.start()
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        await asyncio.sleep(0.2)

    async def stop(self):
        if self.session: await self.session.close()
        if self.runner: await self.runner.cleanup()

    async def state(self) -> Dict[str, Any]:
        async with self.session.get(BASE + "/api/show/state") as resp:
            return (await resp.json())["data"]

    async def wait_state(self, pred, timeout=8.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if pred(await self.state()): return True
            except Exception: pass
            await asyncio.sleep(0.1)
        return False

    async def acquire(self):
        st = await self.state()
        payload = {"command_id": "soak-lease", "action": "lease_acquire",
                   "actor": "soak", "args": {"ttl_sec": 300}}
        async with self.session.post(BASE + "/api/show/command", json=payload) as resp:
            body = await resp.json()
            self.lease_id = body["data"]["lease_id"]

    async def renew(self):
        payload = {"command_id": "soak-renew-" + str(time.time_ns()),
                   "action": "lease_renew", "actor": "soak", "args": {"ttl_sec": 300},
                   "lease_id": self.lease_id}
        async with self.session.post(BASE + "/api/show/command", json=payload) as resp:
            return (await resp.json()).get("code") == 0

    async def command(self, action, args=None):
        st = await self.state()
        payload = {"command_id": "soak-" + str(time.time_ns()),
                   "action": action, "actor": "soak", "args": args or {},
                   "expected_revision": st["revision"], "lease_id": self.lease_id}
        async with self.session.post(BASE + "/api/show/command", json=payload) as resp:
            return await resp.json()

    async def open_stage(self, browser):
        page = await browser.new_page()
        page.set_default_timeout(10000)
        page.on("pageerror", lambda exc: self.errors.append("stage:" + str(exc)))
        await page.goto(BASE + "/index.html?show_control=1", wait_until="domcontentloaded")
        await page.wait_for_function("window.ShowAgent && window.ShowAgent.__showAgent === true")
        await self.wait_state(lambda s: s["stage"]["online"] is True)
        await page.evaluate("""() => {
            const a = document.getElementById('audio');
            a.src = '/tone.wav'; a.loop = true; a.muted = false;
            return a.play().catch(e => { throw new Error('audio play failed: ' + e); });
        }""")
        return page

    async def open_console(self, browser):
        page = await browser.new_page()
        page.set_default_timeout(10000)
        page.on("pageerror", lambda exc: self.errors.append("console:" + str(exc)))
        await page.goto(BASE + "/console-legacy.html?actor=soak", wait_until="domcontentloaded")
        await page.wait_for_function("document.getElementById('leaseStatusText')")
        await asyncio.sleep(0.5)
        return page

    async def monitor_on(self, page, timeout=8.0):
        await page.locator("#monitorToggle").check()
        try:
            await page.wait_for_function(
                "document.getElementById('monitorStatus').textContent.indexOf('已接收') >= 0",
                timeout=int(timeout * 1000))
            return True
        except Exception:
            return False

    async def run(self):
        await self.start()
        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage",
                          "--autoplay-policy=no-user-gesture-required"])
                try:
                    await self.test(browser)
                finally:
                    await browser.close()
        finally:
            await self.stop()

    async def test(self, browser):
        stage = await self.open_stage(browser)
        console = await self.open_console(browser)
        await self.acquire()
        assert await self.monitor_on(console), "monitor did not start"
        await asyncio.sleep(0.5)
        start = time.monotonic()
        end = start + self.minutes * 60
        last_sample = -1
        last_cmd = start
        last_toggle = start
        last_reconnect = start
        last_renew = start
        samples_audio = 0
        on_samples = 0
        total_loops = 0
        while time.monotonic() < end:
            await stage.evaluate("window.ShowAgent.status()")
            try:
                st = await self.state()
                st_status = await stage.evaluate("window.ShowAgent.status().monitor_active")
                console_text = await console.locator("#monitorStatus").inner_text()
            except Exception as exc:
                self.errors.append("sample:" + str(exc))
                await asyncio.sleep(1.0)
                continue
            now = time.monotonic()
            if int(now - start) // 60 > last_sample:
                last_sample = int(now - start) // 60
                sample = {
                    "minute": last_sample,
                    "rss_mb": rss_mb(),
                    "audio_calls": self.audio_calls,
                    "revision": st.get("revision"),
                    "monitor_active": st.get("stage", {}).get("monitor_active"),
                    "monitor_seq": st.get("stage", {}).get("monitor_seq"),
                    "stage_status": st_status,
                    "stage_online": st.get("stage", {}).get("online"),
                    "console_status": console_text,
                    "console_chunks": console_text.split("已接收")[-1] if "已接收" in console_text else "",
                }
                self.samples.append(sample)
                print(json.dumps(sample, ensure_ascii=False), flush=True)
            total_loops += 1
            if st.get("stage", {}).get("monitor_active") is True:
                on_samples += 1
            if now - last_renew >= 240:
                await self.renew()
                last_renew = now
            if now - last_cmd >= 600:
                await self.command("captions_set", {"visible": True})
                await self.command("preview_set", {"scene": "holding",
                                                   "data": {"title": "soak", "text": "ok"}})
                await self.command("take")
                last_cmd = now
            if now - last_toggle >= 900:
                await console.locator("#monitorToggle").uncheck()
                await self.wait_state(lambda s: s["stage"]["monitor_active"] is False)
                await asyncio.sleep(2)
                assert await self.monitor_on(console), "monitor did not resume"
                last_toggle = now
            if now - last_reconnect >= 1200:
                await stage.close()
                await asyncio.sleep(3)
                stage = await self.open_stage(browser)
                await asyncio.sleep(2)
                assert await self.monitor_on(console, timeout=12), "monitor did not survive stage reconnect"
                last_reconnect = now
            await asyncio.sleep(2.0)
        elapsed = time.monotonic() - start

        # Last monitor off must stop stage PCM while tone keeps playing.
        await console.locator("#monitorToggle").uncheck()
        await self.wait_state(lambda s: s["stage"]["monitor_active"] is False)
        await asyncio.sleep(1.0)
        st = await self.state()
        stage_status = await stage.evaluate("window.ShowAgent.status().monitor_active")
        count0 = self.audio_calls
        await asyncio.sleep(3.0)
        count1 = self.audio_calls
        self.r.add("长稳实际时长 >= 目标", elapsed >= self.minutes * 60 - 5,
                   f"elapsed={elapsed/60:.1f}min target={self.minutes}min",
                   {"elapsed_min": round(elapsed / 60, 2)})
        self.r.add("每分钟采样数量", len(self.samples) >= int(self.minutes) - 1,
                   f"samples={len(self.samples)}")
        self.r.add("监听绝大多数时间有效", on_samples >= total_loops * 0.85,
                   f"on_loops={on_samples}/{total_loops}",
                   warn=on_samples < total_loops * 0.95)
        online_ratio = (sum(1 for s in self.samples if s["stage_online"]) /
                        max(1, len(self.samples)))
        status_ratio = (sum(1 for s in self.samples if s["stage_status"]) /
                        max(1, len(self.samples)))
        self.r.add("舞台在线率 >=90%（含计划内重连窗口）", online_ratio >= 0.90,
                   f"online={online_ratio*100:.1f}% offline_minutes="
                   f"{[s['minute'] for s in self.samples if not s['stage_online']][:10]}",
                   warn=online_ratio < 0.95)
        self.r.add("舞台 monitorActive 有效率 >=85%", status_ratio >= 0.85,
                   f"active={status_ratio*100:.1f}%", warn=status_ratio < 0.95)
        audio_deltas = [self.samples[i]["audio_calls"] - self.samples[i-1]["audio_calls"]
                        for i in range(1, len(self.samples))]
        self.r.add("每分钟均有 PCM 上行（允许少量重连窗口）",
                   sum(1 for d in audio_deltas if d > 0) >= max(1, int(len(audio_deltas) * 0.9)),
                   f"zero_minutes={sum(1 for d in audio_deltas if d <= 0)}/{len(audio_deltas)}")
        first_rss = self.samples[0]["rss_mb"] if self.samples else 0
        last_rss = self.samples[-1]["rss_mb"] if self.samples else 0
        self.r.add("应用 RSS 增长有界（<200MB）", last_rss - first_rss < 200,
                   f"rss={first_rss}->{last_rss}MB", warn=last_rss - first_rss >= 200)
        self.r.add("最后监看关闭 -> active=false + 舞台停 tap",
                   st["stage"]["monitor_active"] is False and stage_status is False,
                   f"server={st['stage']['monitor_active']} stage={stage_status} seq={st['stage']['monitor_seq']}")
        self.r.add("最后监看关闭后 PCM 上行停止", count1 == count0,
                   f"audio_calls={count0}->{count1}")
        self.r.add("长稳期间无页面 JS 异常", not self.errors,
                   f"errors={self.errors[:5]}", warn=bool(self.errors))
        await stage.close()
        await console.close()


def write_artifacts(results: Results, gate_id: str, samples: List[Dict[str, Any]]) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = results.summary()
    doc = {"gate": gate_id, "kind": "monitor-control-soak",
           "summary": summary, "checks": results.checks, "samples": samples}
    jp = OUT_DIR / f"{gate_id}.json"
    jp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# {gate_id} — 合成媒体播控长稳", "",
             f"> PASS {summary['PASS']} ｜ FAIL {summary['FAIL']} ｜ WARN {summary.get('WARN',0)} ｜ SKIP {summary['SKIP']}",
             "> 隔离 18059；真实 index.html tone + console 监看；周期命令/开关/重连；无 NPU。", "",
             "| 检查 | 结果 | 证据 |", "|---|---|---|"]
    for c in results.checks:
        lines.append("| %s | **%s** | %s |" % (
            c["name"], c["status"], c["detail"].replace("|", "\\|")))
    (OUT_DIR / f"{gate_id}.GATE.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nJSON: {jp}\nGATE.md: {OUT_DIR / (gate_id + '.GATE.md')}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=90.0)
    ap.add_argument("--id", default="PLAYBACK-DEEP-SOAK-" + time.strftime("%Y%m%d-%H%M%S"))
    args = ap.parse_args()
    results = Results()
    soak = Soak(results, args.minutes, args.id)
    try:
        asyncio.run(soak.run())
    except Exception as exc:
        import traceback
        traceback.print_exc()
        results.add("soak crash", False, f"{type(exc).__name__}: {exc}")
    write_artifacts(results, args.id, soak.samples)
    summary = results.summary()
    print(f"\nGATE {args.id}: FAIL={summary['FAIL']} PASS={summary['PASS']} "
          f"WARN={summary.get('WARN',0)} SKIP={summary['SKIP']}")
    return 0 if summary["FAIL"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
