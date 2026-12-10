#!/usr/bin/env python3
"""Real-browser monitor sync regression (isolated app, no live 8010).

A real index.html/show-agent page is the stage. Two real console-legacy.html pages
enable the program-audio monitor.  The stage's #audio element plays a known
tone, so the assertions cover actual PCM delivery, first/last subscriber
transitions, stage reconnect and "tap stops after the last monitor leaves".

Output: tests/baseline/gates/PLAYBACK-DEEP-MONITOR-<id>.json/.GATE.md
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import math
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

PORT = 18058
BASE = f"http://127.0.0.1:{PORT}"
OUT_DIR = ROOT / "tests" / "baseline" / "gates"


def tone_wav(seconds: float = 4.0, rate: int = 16000) -> bytes:
    frames = b"".join(
        struct.pack("<h", int(9000 * math.sin(2 * math.pi * 440 * i / rate)))
        for i in range(int(seconds * rate))
    )
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return buf.getvalue()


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


class MonitorBrowserAudit:
    def __init__(self, results: Results):
        self.r = results
        self.session: Optional[aiohttp.ClientSession] = None
        self.runner = None
        self.bridge = None
        self.audio_calls = 0
        self.lease_id = None
        self.state_path = Path("/tmp/kunyu-deep-monitor/state.json")
        self.audit_path = Path("/tmp/kunyu-deep-monitor/audit.jsonl")

    async def _build_app(self):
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
        await asyncio.sleep(0.2)

    async def start(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        for p in (self.state_path, self.audit_path):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        await self._build_app()
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))

    async def restart_app(self):
        """Simulate a server process restart while both browser pages stay open."""
        if self.runner:
            await self.runner.cleanup()
        self.runner = None
        self.audio_calls = 0
        await asyncio.sleep(1.0)
        await self._build_app()

    async def stop(self):
        if self.session:
            await self.session.close()
        if self.runner:
            await self.runner.cleanup()

    async def state(self) -> Dict[str, Any]:
        async with self.session.get(BASE + "/api/show/state") as resp:
            return (await resp.json())["data"]

    async def wait_state(self, pred, timeout: float = 6.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if pred(await self.state()):
                    return True
            except Exception:
                pass
            await asyncio.sleep(0.1)
        return False

    async def acquire(self):
        st = await self.state()
        payload = {"command_id": "deep-lease", "action": "lease_acquire",
                   "actor": "deep-monitor", "args": {"ttl_sec": 300}}
        async with self.session.post(BASE + "/api/show/command", json=payload) as resp:
            body = await resp.json()
            self.lease_id = body["data"]["lease_id"]
        return self.lease_id

    async def command(self, action, args=None):
        st = await self.state()
        payload = {"command_id": "deep-" + str(time.time_ns()),
                   "action": action, "actor": "deep-monitor", "args": args or {},
                   "expected_revision": st["revision"], "lease_id": self.lease_id}
        async with self.session.post(BASE + "/api/show/command", json=payload) as resp:
            return await resp.json()

    async def open_stage(self, browser):
        page = await browser.new_page()
        page.set_default_timeout(10000)
        errors: List[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        await page.goto(BASE + "/index.html?show_control=1", wait_until="domcontentloaded")
        await page.wait_for_function("window.ShowAgent && window.ShowAgent.__showAgent === true")
        await self.wait_state(lambda s: s["stage"]["online"] is True)
        # Play a same-origin tone through the real #audio element.  The
        # show-agent tap is a MediaElementAudioSourceNode on this element.
        await page.evaluate("""() => {
            const a = document.getElementById('audio');
            a.src = '/tone.wav';
            a.loop = true;
            a.muted = false;
            return a.play().catch(e => { throw new Error('audio play failed: ' + e); });
        }""")
        await asyncio.sleep(0.3)
        return page, errors

    async def open_console(self, browser, actor: str):
        page = await browser.new_page()
        page.set_default_timeout(10000)
        errors: List[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        await page.goto(BASE + f"/console-legacy.html?actor={actor}", wait_until="domcontentloaded")
        await page.wait_for_function("document.getElementById('leaseStatusText')")
        await asyncio.sleep(0.8)
        return page, errors

    async def monitor_on(self, page, timeout=8.0) -> bool:
        await page.locator("#monitorToggle").check()
        try:
            await page.wait_for_function(
                "document.getElementById('monitorStatus').textContent.indexOf('已接收') >= 0",
                timeout=int(timeout * 1000))
            return True
        except Exception:
            return False

    async def test(self, browser):
        stage, stage_errors = await self.open_stage(browser)
        c1, err1 = await self.open_console(browser, "mon-a")
        c2, err2 = await self.open_console(browser, "mon-b")
        await self.acquire()

        # PANIC/RECOVER actual media mute state
        await self.command("panic", {"title": "deep-panic", "text": "test"})
        await asyncio.sleep(0.4)
        muted = await stage.evaluate("document.getElementById('audio').muted")
        self.r.add("PANIC -> 舞台 #audio 实际静音", muted is True, f"muted={muted}")
        await self.command("recover")
        await asyncio.sleep(0.3)
        muted = await stage.evaluate("document.getElementById('audio').muted")
        self.r.add("RECOVER -> 舞台 #audio 实际恢复", muted is False, f"muted={muted}")
        # resume the tap context after user-gesture-like activity
        await stage.keyboard.press("a")
        rev0 = (await self.state())["revision"]

        ok1 = await self.monitor_on(c1)
        await asyncio.sleep(0.5)
        st = await self.state()
        self.r.add("第一个编导台开监听 -> monitor_active=true",
                   st["stage"]["monitor_active"] is True and ok1,
                   f"state={st['stage']['monitor_active']} console={ok1} seq={st['stage']['monitor_seq']}")
        stage_status = await stage.evaluate("window.ShowAgent.status().monitor_active")
        self.r.add("同 revision 推送被真实 show-agent 应用（开）",
                   stage_status is True,
                   f"stage={stage_status} revision={st['revision']} seq={st['stage']['monitor_seq']}")
        self.r.add("监听开关不改变节目 revision", st["revision"] == rev0,
                   f"rev={rev0}->{st['revision']}")

        ok2 = await self.monitor_on(c2)
        await asyncio.sleep(0.5)
        st = await self.state()
        self.r.add("第二个编导台开监听 -> 仍 active，seq 不重复",
                   st["stage"]["monitor_active"] is True and st["stage"]["monitor_seq"] == 1 and ok2,
                   f"active={st['stage']['monitor_active']} seq={st['stage']['monitor_seq']} console2={ok2}")

        # Close one console: the other must keep receiving, seq stays.
        await c1.close()
        await asyncio.sleep(0.8)
        st = await self.state()
        self.r.add("关闭一个编导台 -> 仍 active，seq 不变",
                   st["stage"]["monitor_active"] is True and st["stage"]["monitor_seq"] == 1,
                   f"active={st['stage']['monitor_active']} seq={st['stage']['monitor_seq']}")
        # Reopen the stage page while console2 stays subscribed.
        await stage.close()
        await asyncio.sleep(0.6)
        st = await self.state()
        self.r.add("舞台页断开 -> 编导监听仍 active（订阅独立于舞台）",
                   st["stage"]["monitor_active"] is True,
                   f"online={st['stage']['online']} active={st['stage']['monitor_active']}")
        stage2, stage2_errors = await self.open_stage(browser)
        await asyncio.sleep(0.8)
        st = await self.state()
        status2 = await stage2.evaluate("window.ShowAgent.status().monitor_active")
        try:
            await c2.wait_for_function(
                "document.getElementById('monitorStatus').textContent.indexOf('已接收') >= 0",
                timeout=8000)
            c2_ok = True
        except Exception:
            c2_ok = False
        self.r.add("舞台重连后仍应用监听状态（hello 全量）",
                   status2 is True and st["stage"]["monitor_active"] is True,
                   f"stage={status2} server={st['stage']['monitor_active']} seq={st['stage']['monitor_seq']}")
        self.r.add("舞台重连后编导台继续收到 PCM", c2_ok,
                   "console2 monitor status 已接收")

        # Last console off: stage must stop sending PCM.
        await c2.locator("#monitorToggle").uncheck()
        await self.wait_state(lambda s: s["stage"]["monitor_active"] is False)
        await asyncio.sleep(0.5)
        st = await self.state()
        status3 = await stage2.evaluate("window.ShowAgent.status().monitor_active")
        self.r.add("最后一个编导台关闭 -> active=false + seq+1",
                   st["stage"]["monitor_active"] is False and st["stage"]["monitor_seq"] == 2,
                   f"active={st['stage']['monitor_active']} seq={st['stage']['monitor_seq']}")
        self.r.add("同 revision 关闭被真实 show-agent 应用（停 tap）",
                   status3 is False,
                   f"stage={status3} revision={st['revision']} seq={st['stage']['monitor_seq']}")
        count0 = self.audio_calls
        await asyncio.sleep(1.5)
        count1 = self.audio_calls
        self.r.add("最后监看关闭后舞台停止上行 PCM（tone 仍在播）",
                   count1 == count0,
                   f"audio_calls={count0}->{count1}；舞台 WS 在线={st['stage']['online']}")

        # quick off/on must return to active without a stale socket
        await c2.locator("#monitorToggle").check()
        ok_quick = await self.monitor_on(c2)
        await asyncio.sleep(0.4)
        st = await self.state()
        status4 = await stage2.evaluate("window.ShowAgent.status().monitor_active")
        self.r.add("快速重新开监听 -> active/seq+1 且舞台恢复 tap",
                   st["stage"]["monitor_active"] is True and st["stage"]["monitor_seq"] == 3
                   and status4 is True and ok_quick,
                   f"active={st['stage']['monitor_active']} seq={st['stage']['monitor_seq']} stage={status4} console={ok_quick}")

        # Server process restart while the monitor stays checked: the new
        # ShowState starts at monitor_seq 0/1, so show-agent must re-baseline
        # on the new hello instead of comparing with the old process's seq.
        await self.restart_app()
        ok_restart = await self.wait_state(
            lambda s: s["stage"]["monitor_active"] is True
            and s["stage"]["monitor_seq"] == 1
            and s["stage"]["online"] is True, timeout=15.0)
        await asyncio.sleep(1.0)
        stage_restart = await stage2.evaluate("window.ShowAgent.status().monitor_active")
        try:
            await c2.wait_for_function(
                "document.getElementById('monitorStatus').textContent.indexOf('已接收') >= 0",
                timeout=10000)
            console_restart = True
        except Exception:
            console_restart = False
        self.r.add("服务端重启后 show-agent 重新基线 monitor_seq",
                   ok_restart and stage_restart is True,
                   f"server_active={ok_restart} stage={stage_restart} "
                   f"seq={(await self.state())['stage']['monitor_seq']}")
        self.r.add("服务端重启后编导监听自动恢复并收到 PCM", console_restart,
                   "console monitor 已接收")

        await c2.locator("#monitorToggle").uncheck()
        await self.wait_state(lambda s: s["stage"]["monitor_active"] is False)

        self.r.add("舞台页无 JS 异常", not stage_errors, str(stage_errors[:2]), warn=bool(stage_errors))
        self.r.add("编导台页无 JS 异常", not err1 and not err2,
                   f"c1={err1[:2]} c2={err2[:2]}", warn=bool(err1 or err2))
        await stage2.close()
        await c2.close()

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


def write_artifacts(results: Results, gate_id: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = results.summary()
    doc = {"gate": gate_id, "kind": "monitor-browser-sync",
           "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "summary": summary, "checks": results.checks}
    json_path = OUT_DIR / f"{gate_id}.json"
    json_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# {gate_id} — 真实舞台 + 双编导监看同步", "",
             f"> PASS {summary['PASS']} ｜ FAIL {summary['FAIL']} ｜ WARN {summary.get('WARN',0)} ｜ SKIP {summary['SKIP']}",
             "> 隔离 18058；真实 index.html/show-agent + 两个 console-legacy.html；已知 tone 由 WebAudio tap 上行。", "",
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
    ap.add_argument("--id", default="PLAYBACK-DEEP-MONITOR-" + time.strftime("%Y%m%d-%H%M%S"))
    args = ap.parse_args()
    results = Results()
    audit = MonitorBrowserAudit(results)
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
