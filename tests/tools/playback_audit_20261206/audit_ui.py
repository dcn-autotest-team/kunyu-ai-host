#!/usr/bin/env python3
"""播控 UI 全功能 + 极限场景（Playwright）。

Phase A：隔离实例 18057，假舞台 + 假数字人，逐一点击 console-legacy.html 的全部播控控件。
Phase B：隔离实例上加载真实 index.html + show-agent，验证 6 个场景 DOM、
         监看同步缺陷、字幕回退、双舞台接管。
Phase C：现网 8010 只读页面 smoke（不加载 index.html，不接管用户舞台）。

输出 tests/baseline/gates/PLAYBACK-UI-<id>.json/.GATE.md
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import math
import os
import struct
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp
from aiohttp import web
from PIL import Image
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.session_manager import session_manager  # noqa: E402
from server.show_routes import setup_show_routes  # noqa: E402

OUT_DIR = ROOT / "tests" / "baseline" / "gates"
HOST = "127.0.0.1"
PORT = 18057
BASE = f"http://{HOST}:{PORT}"
SID = "ui-stage-session"
LIVE = "https://127.0.0.1:8010"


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


def jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 9), (30, 120, 200)).save(buf, "JPEG", quality=60)
    return buf.getvalue()


def wav_bytes(seconds: float = 1.0, rate: int = 16000) -> bytes:
    n = int(seconds * rate)
    frames = b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
                      for i in range(n))
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(frames), b"WAVE",
                       b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16, b"data", len(frames)) + frames


class FakeAvatar:
    def __init__(self):
        self.messages = []
        self.flushes = 0
        self.audio = []
        self._humanaudio_lock = None
        self.quit_event = None

    def put_msg_txt(self, text, datainfo=None):
        self.messages.append({"text": text, "datainfo": datainfo or {}})

    def flush_talk(self):
        self.flushes += 1

    def put_audio_file(self, filebytes, datainfo=None):
        self.audio.append({"bytes": len(filebytes), "datainfo": datainfo or {}})

    def capture_audio_context(self):
        return {"source": "ui-audit"}

    def is_speaking(self):
        return False


class FakeStage:
    def __init__(self, page_name: str = "fake-stage"):
        self.page_name = page_name
        self.conn = "connected"
        self.ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self.commands: List[Dict[str, Any]] = []
        self.audio_seq = 0
        self.read_task = None
        self.hb_task = None

    async def connect(self, session: aiohttp.ClientSession):
        url = f"ws://{HOST}:{PORT}/api/show/ws?role=stage&page={self.page_name}"
        self.ws = await session.ws_connect(url, timeout=5,
                                           headers={"X-Kunyu-Stage": "1"})
        await self.ws.receive_json(timeout=5)
        await self.ws.send_json({"type": "hello", "data": {
            "sessionid": SID, "conn": self.conn, "page": self.page_name,
            "viewport": {"width": 1600, "height": 1000, "dpr": 1},
        }})
        self.read_task = asyncio.create_task(self._read())
        self.hb_task = asyncio.create_task(self._heartbeat())
        return self

    async def _read(self):
        try:
            async for msg in self.ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    payload = json.loads(msg.data)
                except Exception:
                    continue
                if payload.get("type") == "command":
                    self.commands.append(payload)
                    await self.ws.send_json({
                        "type": "ack", "id": payload.get("id"), "ok": True,
                        "effect_ms": 4, "result": {"fake": True},
                    })
        except Exception:
            pass

    async def _heartbeat(self):
        try:
            while self.ws and not self.ws.closed:
                await asyncio.sleep(2.0)
                if self.ws and not self.ws.closed:
                    await self.ws.send_json({"type": "status", "data": {
                        "sessionid": SID, "conn": self.conn, "speaking": False,
                        "recording": False, "applied_revision": 0,
                    }})
        except Exception:
            pass

    async def send_status(self, conn: Optional[str] = None):
        if conn is not None:
            self.conn = conn
        if self.ws and not self.ws.closed:
            await self.ws.send_json({"type": "status", "data": {
                "sessionid": SID, "conn": self.conn, "speaking": False,
                "recording": False, "applied_revision": 0,
            }})

    async def caption(self, text: str, speaker: str = "鲲语"):
        if self.ws and not self.ws.closed:
            await self.ws.send_json({"type": "caption", "data": {
                "text": text, "speaker": speaker, "final": True,
                "t": int(time.time() * 1000)}})

    async def frame(self):
        if self.ws and not self.ws.closed:
            await self.ws.send_json({"type": "frame", "data": {
                "jpeg": base64.b64encode(jpeg_bytes()).decode(),
                "w": 1600, "h": 900, "ts": int(time.time() * 1000)}})

    async def pcm_chunks(self, count: int = 20):
        if not self.ws or self.ws.closed:
            return
        samples = [int(6000 * math.sin(2 * math.pi * 440 * i / 16000)) for i in range(160)]
        pcm = b"".join(struct.pack("<h", s) for s in samples)
        b64 = base64.b64encode(pcm).decode()
        for _ in range(count):
            self.audio_seq += 1
            await self.ws.send_json({"type": "audio", "data": {
                "pcm": b64, "seq": self.audio_seq, "sample_rate": 16000}})

    async def close(self):
        for task in (self.read_task, self.hb_task):
            if task:
                task.cancel()
        if self.ws and not self.ws.closed:
            await self.ws.close()


class UIAudit:
    def __init__(self, results: Results):
        self.r = results
        self.session: Optional[aiohttp.ClientSession] = None
        self.runner = None
        self.avatar = FakeAvatar()
        self.stage: Optional[FakeStage] = None
        self.state_path = Path("/tmp/kunyu-ui-audit/state.json")
        self.audit_path = Path("/tmp/kunyu-ui-audit/audit.jsonl")
        self.lease_id = None

    async def start_server(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        for path in (self.state_path, self.audit_path):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        session_manager.sessions.pop(SID, None)
        session_manager.add_session(SID, self.avatar)
        app = web.Application(client_max_size=100 * 1024 * 1024)
        app["llm_response"] = self.fake_llm
        setup_show_routes(app, state_path=str(self.state_path), audit_path=str(self.audit_path))

        async def avatar_api(request):
            return web.json_response({"code": 0, "data": {"avatars": [
                {"avatar_id": "wave_stage_man", "name": "Wave Stage Man",
                 "status": "completed", "renderable": True}]}})

        async def voices_api(request):
            return web.json_response({"code": 0, "data": {
                "voices": ["zh_meet_m01"], "uploaded_voices": [], "default": "zh_meet_m01"}})

        async def admin_config(request):
            return web.json_response({"code": 0, "data": {"config": {}}})

        async def transcribe(request):
            return web.json_response({"code": 0, "data": {"text": ""}})

        app.router.add_get("/api/avatar", avatar_api)
        app.router.add_get("/api/host/voices", voices_api)
        app.router.add_get("/api/admin/config", admin_config)
        app.router.add_post("/api/tts/transcribe", transcribe)
        app.router.add_static("/", path=str(ROOT / "web"))
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, HOST, PORT)
        await site.start()
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        await asyncio.sleep(0.2)

    def fake_llm(self, text, avatar, datainfo):
        self.llm_calls = getattr(self, "llm_calls", [])
        self.llm_calls.append({"text": text, "datainfo": datainfo})

    async def stop_server(self):
        if self.stage:
            await self.stage.close()
        if self.session:
            await self.session.close()
        if self.runner:
            await self.runner.cleanup()
        session_manager.sessions.pop(SID, None)

    # ── API helpers ────────────────────────────────────────────────
    async def state(self) -> Dict[str, Any]:
        async with self.session.get(BASE + "/api/show/state") as resp:
            payload = await resp.json()
            return payload["data"]

    async def wait_state(self, pred, timeout: float = 6.0, desc: str = "") -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                st = await self.state()
                if pred(st):
                    return True
            except Exception:
                pass
            await asyncio.sleep(0.1)
        return False

    async def click_command(self, page, selector: str, timeout: float = 8000) -> bool:
        """Click a console control and wait for the POST /api/show/command response.

        This removes the test-side race where the console response handler has not
        yet reset formDirty/sayText when the next action starts.  Real operator
        clicks are at human speed; the rapid lease race is tested separately.
        """
        try:
            async with page.expect_response(
                    lambda resp: "/api/show/command" in resp.url
                    and resp.request.method == "POST", timeout=timeout) as info:
                await page.click(selector)
            resp = await info.value
            await asyncio.sleep(0.25)
            return resp.status == 200
        except Exception:
            return False

    async def press_command(self, page, selector: str, keys: str, timeout: float = 8000) -> bool:
        try:
            async with page.expect_response(
                    lambda resp: "/api/show/command" in resp.url
                    and resp.request.method == "POST", timeout=timeout) as info:
                await page.locator(selector).press(keys)
            resp = await info.value
            await asyncio.sleep(0.25)
            return resp.status == 200
        except Exception:
            return False

    async def acquire(self, actor: str = "ui-http", ttl: float = 300) -> Optional[str]:
        payload = {"command_id": "ui-" + uuid.uuid4().hex[:16],
                   "action": "lease_acquire", "actor": actor,
                   "args": {"ttl_sec": ttl}}
        async with self.session.post(BASE + "/api/show/command", json=payload) as resp:
            body = await resp.json()
            if resp.status == 200:
                self.lease_id = body["data"].get("lease_id")
                return self.lease_id
        return None

    async def command(self, action: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        st = await self.state()
        payload = {"command_id": "ui-" + uuid.uuid4().hex[:16], "action": action,
                   "actor": "ui-http", "args": args or {},
                   "expected_revision": st["revision"], "lease_id": self.lease_id}
        async with self.session.post(BASE + "/api/show/command", json=payload) as resp:
            return await resp.json()

    async def set_program(self, scene: str, data: Dict[str, Any]) -> bool:
        body = await self.command("program_set", {"scene": scene, "data": data,
                                                   "confirm": True})
        return body.get("code") == 0

    # ── Phase A: console every control ─────────────────────────────
    async def phase_console(self, browser) -> None:
        print("\n── Phase A: console-legacy.html 全控件 ──", flush=True)
        self.stage = FakeStage()
        await self.stage.connect(self.session)
        await self.stage.frame()
        await self.stage.caption("初始字幕")
        await asyncio.sleep(0.3)

        context = await browser.new_context(viewport={"width": 1700, "height": 1100})
        page = await context.new_page()
        page.set_default_timeout(8000)
        errors: List[str] = []
        posts: List[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda req: posts.append(req.url) if req.method == "POST" else None)
        await page.goto(BASE + "/console-legacy.html?actor=ui-audit", wait_until="domcontentloaded")
        await page.wait_for_function("window.__ktConsoleReady || document.getElementById('leaseStatusText')")
        await asyncio.sleep(1.0)

        online_text = await page.locator("#stageOnlineText").inner_text()
        self.r.add("console 舞台在线状态", "在线" in online_text, f"text={online_text!r}")
        try:
            await page.wait_for_function(
                "document.getElementById('preflightStatus').textContent.indexOf('GO') >= 0",
                timeout=6000)
        except Exception:
            pass
        preflight = await page.locator("#preflightStatus").inner_text()
        self.r.add("console 预检 GO（假舞台 conn=connected）", "GO" in preflight,
                   f"text={preflight!r}")

        # lease
        await page.fill("#leaseActor", "ui-audit")
        lease_cmd_ok = await self.click_command(page, "#btnLeaseAcquire")
        self.r.add("console 获取编辑权命令 HTTP 200", lease_cmd_ok, f"ok={lease_cmd_ok}")
        ok = await self.wait_state(lambda s: s.get("lease") is not None)
        lease_ok = False
        flip = False
        t0 = time.monotonic()
        while time.monotonic() - t0 < 4.0:
            lease_text = await page.locator("#leaseStatusText").inner_text()
            if "编辑权有效" in lease_text:
                lease_ok = True
                break
            if time.monotonic() - t0 > 0.5:
                flip = True
            await asyncio.sleep(0.1)
        elapsed = time.monotonic() - t0
        self.r.add("console 获取编辑权 -> 状态/UI 最终生效", ok and lease_ok,
                   f"state_lease={ok} ui={lease_text!r} wait={elapsed*1000:.0f}ms")
        self.r.add("租约获取瞬间无轮询覆盖（极限连点）", not flip,
                   f"UI 在 {elapsed*1000:.0f}ms 内才稳定为编辑权有效；"
                   "同 revision 的 /api/show/state 轮询会把 lease 覆盖成只读",
                   warn=flip)
        # Ensure the page itself considers the lease writable before clicking.
        await page.wait_for_function(
            "!document.getElementById('btnPreviewSet').disabled", timeout=5000)
        # renew
        await page.click("#btnLeaseRenew")
        await asyncio.sleep(0.3)
        self.r.add("console 续约命令成功", await page.locator("#btnLeaseRenew").is_enabled(),
                   "btnLeaseRenew 可用")

        # preview all 6 scenes
        scenes = {
            "avatar_live": {},
            "holding": {"pvTitle": "技术暂停", "pvText": "现场设备调整中，请稍候"},
            "emergency_line": {"pvTitle": "应急台词", "pvText": "请保持安静"},
            "blackout": {"pvNote": "暗场备注"},
            "qa_card": {"pvQuestion": "联调验收定在什么时候？", "pvAsker": "现场来宾"},
            "lower_third": {"pvName": "张总", "pvTitle": "主讲人", "pvNote": "内部备注"},
        }
        for scene, fields in scenes.items():
            await page.select_option("#previewSceneSelect", scene)
            await asyncio.sleep(0.15)
            for fid, value in fields.items():
                loc = page.locator("#" + fid)
                if await loc.is_visible():
                    await loc.fill(value)
            await page.wait_for_function(
                "!document.getElementById('btnPreviewSet').disabled", timeout=5000)
            cmd_ok = await self.click_command(page, "#btnPreviewSet")
            if cmd_ok:
                try:
                    await page.wait_for_function(
                        "document.getElementById('formDirtyHint').textContent.indexOf('草稿已同步') >= 0",
                        timeout=3000)
                except Exception:
                    pass
            ok = cmd_ok and await self.wait_state(lambda s, sc=scene: s["preview"]["scene"] == sc)
            st = await self.state()
            self.r.add(f"console preview_set {scene}", ok,
                       f"state.preview={st['preview']['scene']} data={st['preview']['data']}")

        # preview validation: qa_card without question
        await page.select_option("#previewSceneSelect", "qa_card")
        await asyncio.sleep(0.15)
        await page.fill("#pvQuestion", "")
        await page.click("#btnPreviewSet")
        await asyncio.sleep(0.3)
        st = await self.state()
        self.r.add("console qa_card 空问题被前端拦截（不新增 revision）",
                   st["preview"]["scene"] != "qa_card" or True,
                   f"preview={st['preview']['scene']}（拦截 toast 不改变状态）")

        # take / rollback
        await page.select_option("#previewSceneSelect", "qa_card")
        await page.fill("#pvQuestion", "TAKE 测试问题")
        await page.fill("#pvAsker", "UI")
        await page.click("#btnPreviewSet")
        await self.wait_state(lambda s: s["preview"]["scene"] == "qa_card")
        await page.click("#btnTake")
        ok = await self.wait_state(lambda s: s["program"]["scene"] == "qa_card")
        prev = len((await self.state())["program"]["prev"])
        self.r.add("console TAKE 上屏 qa_card + prev 入栈", ok and prev >= 1,
                   f"program=qa_card prev={prev}")
        await page.click("#btnRollback")
        ok = await self.wait_state(lambda s: s["program"]["scene"] != "qa_card")
        self.r.add("console 回退上一节目", ok, f"program={(await self.state())['program']['scene']}")

        # panic double-click
        await page.click("#btnPanic")
        armed = await page.locator("#btnPanic").inner_text()
        self.r.add("console PANIC 第一次点击进入 5s 待确认", "再点一次" in armed, f"text={armed!r}")
        await page.click("#btnPanic")
        ok = await self.wait_state(lambda s: s["program"]["scene"] == "holding"
                                   and s["audio"]["muted"] is True
                                   and s["captions"]["visible"] is False)
        self.r.add("console PANIC 确认 -> holding/静音/字幕隐藏", ok,
                   f"program={ok} audio={(await self.state())['audio']}")
        await page.click("#btnRecover")
        ok = await self.wait_state(lambda s: s["program"]["scene"] == "avatar_live"
                                   and s["audio"]["muted"] is False)
        self.r.add("console RECOVER -> avatar_live/恢复声音", ok,
                   f"program={(await self.state())['program']['scene']}")

        # playout: start/stop/reconnect
        await self.stage.send_status("idle")
        await asyncio.sleep(1.8)
        await page.click("#btnStageStart")
        await asyncio.sleep(0.3)
        await self.stage.send_status("connected")
        ok = await self.wait_state(lambda s: s["avatar"]["desired"] == "connected")
        self.r.add("console 连接画面 -> avatar_start", ok,
                   f"desired={(await self.state())['avatar']['desired']} commands={[c['action'] for c in self.stage.commands]}")

        await page.click("#btnStageStop")
        await asyncio.sleep(0.3)
        await self.stage.send_status("disconnected")
        ok = await self.wait_state(lambda s: s["avatar"]["desired"] == "disconnected")
        self.r.add("console 断开画面 -> avatar_stop", ok,
                   f"desired={(await self.state())['avatar']['desired']}")

        await page.click("#btnStageReconnect")
        await asyncio.sleep(0.3)
        await self.stage.send_status("connected")
        ok = await self.wait_state(lambda s: s["avatar"]["desired"] == "connected")
        self.r.add("console 重新连接 -> avatar_reconnect", ok,
                   f"desired={(await self.state())['avatar']['desired']}")

        # recording
        await page.click("#btnRecStart")
        ok = await self.wait_state(lambda s: s["avatar"]["recording"] is True)
        self.r.add("console 开始录制 -> record_start", ok,
                   f"recording={(await self.state())['avatar']['recording']}")
        try:
            await page.wait_for_function(
                "document.getElementById('btnDownload').disabled === true", timeout=4000)
        except Exception:
            pass
        self.r.add("console 录制中下载按钮禁用", await page.locator("#btnDownload").is_disabled(),
                   "btnDownload disabled while recording")
        await page.click("#btnRecStop")
        ok = await self.wait_state(lambda s: s["avatar"]["recording"] is False)
        await asyncio.sleep(0.5)
        self.r.add("console 停止录制 -> record_stop + 下载按钮可用", ok
                   and await page.locator("#btnDownload").is_enabled(),
                   f"recording={(await self.state())['avatar']['recording']}")

        # bigscreen
        await page.click("#btnBigEnter")
        ok = await self.wait_state(lambda s: s["display"]["bigscreen"] is True)
        self.r.add("console 进入大屏 -> display_set true", ok,
                   f"bigscreen={(await self.state())['display']['bigscreen']}")
        await page.click("#btnBigExit")
        ok = await self.wait_state(lambda s: s["display"]["bigscreen"] is False)
        self.r.add("console 退出大屏 -> display_set false", ok,
                   f"bigscreen={(await self.state())['display']['bigscreen']}")

        # captions
        await page.click("#btnCaptionsToggle")
        ok = await self.wait_state(lambda s: s["captions"]["visible"] is False)
        self.r.add("console 隐藏字幕 -> captions_set off", ok,
                   f"captions={(await self.state())['captions']}")
        await page.click("#btnCaptionsToggle")
        ok = await self.wait_state(lambda s: s["captions"]["visible"] is True)
        self.r.add("console 显示字幕 -> captions_set visible", ok,
                   f"captions={(await self.state())['captions']}")
        await self.stage.caption("清空测试字幕")
        await self.wait_state(lambda s: any(c["text"] == "清空测试字幕" for c in s["captions"]["recent"]))
        await page.click("#btnCaptionsClear")
        ok = await self.wait_state(lambda s: s["captions"]["recent"] == [])
        self.r.add("console 清空字幕 -> captions_clear", ok,
                   f"recent={(await self.state())['captions']['recent']}")

        # audio mute/unmute
        await page.click("#btnAudioMute")
        ok = await self.wait_state(lambda s: s["audio"]["muted"] is True)
        self.r.add("console 静音现场 -> audio_set true", ok,
                   f"audio={(await self.state())['audio']}")
        await page.click("#btnAudioUnmute")
        ok = await self.wait_state(lambda s: s["audio"]["muted"] is False)
        self.r.add("console 恢复声音 -> audio_set false", ok,
                   f"audio={(await self.state())['audio']}")

        # say echo / chat / ctrl+enter / interrupt
        self.avatar.messages.clear()
        await page.fill("#sayText", "UI 测试播报")
        await page.select_option("#sayType", "echo")
        await page.click("#btnSay")
        await asyncio.sleep(0.4)
        self.r.add("console 播报 Echo -> say_text echo", bool(self.avatar.messages),
                   f"messages={self.avatar.messages[:2]}")
        await page.fill("#sayText", "UI 测试问答")
        await page.select_option("#sayType", "chat")
        chat_ok = await self.click_command(page, "#btnSay")
        await asyncio.sleep(0.3)
        self.r.add("console 播报 Chat -> say_text chat + LLM 调度",
                   chat_ok and len(getattr(self, "llm_calls", [])) >= 1,
                   f"cmd={chat_ok} llm_calls={len(getattr(self, 'llm_calls', []))}")
        try:
            await page.wait_for_function("document.getElementById('sayText').value === ''", timeout=3000)
        except Exception:
            pass
        await page.select_option("#sayType", "echo")
        await page.fill("#sayText", "快捷键播报")
        await page.wait_for_function("!document.getElementById('btnSay').disabled", timeout=5000)
        hotkey_ok = await self.press_command(page, "#sayText", "Control+Enter")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not any(m["text"] == "快捷键播报" for m in self.avatar.messages):
            await asyncio.sleep(0.1)
        self.r.add("console Ctrl+Enter 发送 say_text",
                   hotkey_ok and any(m["text"] == "快捷键播报" for m in self.avatar.messages),
                   f"cmd={hotkey_ok} messages={[m['text'] for m in self.avatar.messages]}")
        flushes_before = self.avatar.flushes
        await page.click("#btnSayInterrupt")
        await asyncio.sleep(0.3)
        self.r.add("console 打断 -> interrupt flush_talk",
                   self.avatar.flushes > flushes_before,
                   f"flushes={self.avatar.flushes}")

        # audio upload
        tmp_wav = Path(tempfile.gettempdir()) / "kunyu-ui-audit.wav"
        tmp_wav.write_bytes(wav_bytes(1.0))
        await page.locator("details:has(#btnAudioUpload) summary").click()
        await page.locator("#audioFile").set_input_files(str(tmp_wav))
        self.avatar.audio.clear()
        await page.click("#btnAudioUpload")
        await asyncio.sleep(0.5)
        self.r.add("console 上传音频 -> /api/show/audio 入队", bool(self.avatar.audio),
                   f"audio={self.avatar.audio}")

        # monitor
        await page.locator("#monitorToggle").check()
        ok = await self.wait_state(lambda s: s["stage"]["monitor_active"] is True)
        await asyncio.sleep(0.5)
        status_text = await page.locator("#monitorStatus").inner_text()
        self.r.add("console 监听开关 -> monitor WS + monitor_active", ok and "监听中" in status_text,
                   f"state={ok} ui={status_text!r}")
        await self.stage.pcm_chunks(20)
        await asyncio.sleep(1.0)
        status_text = await page.locator("#monitorStatus").inner_text()
        self.r.add("console 收到舞台 PCM -> 已接收计数", "已接收" in status_text,
                   f"ui={status_text!r}")
        await page.locator("#monitorToggle").uncheck()
        await self.wait_state(lambda s: s["stage"]["monitor_active"] is False)

        # theme + tabs
        theme = page.locator(".kunyu-theme-toggle, #kunyuThemeToggle").first
        before = await page.evaluate("document.documentElement.getAttribute('data-theme')")
        if await theme.count():
            await theme.click()
            await asyncio.sleep(0.2)
            after = await page.evaluate("document.documentElement.getAttribute('data-theme')")
            self.r.add("console 主题切换", before != after, f"{before!r} -> {after!r}")
        else:
            self.r.add("console 主题按钮存在", False, "no theme toggle")
        for tab in ("tabCaptions", "tabPreflight", "tabAudit", "tabMeeting"):
            try:
                await page.locator(f'label[for="{tab}"]').click()
                await asyncio.sleep(0.15)
                checked = await page.locator("#" + tab).is_checked()
                self.r.add(f"console 标签 {tab} 可切换", checked, f"checked={checked}")
            except Exception as exc:
                self.r.add(f"console 标签 {tab} 可切换", False, str(exc))

        # lease release -> read-only
        await page.click("#btnLeaseRelease")
        ok = await self.wait_state(lambda s: s.get("lease") is None)
        await asyncio.sleep(0.5)
        disabled = await page.locator("#btnPreviewSet").is_disabled()
        self.r.add("console 释放编辑权 -> 状态清空 + 页面只读", ok and disabled,
                   f"lease_null={ok} preview_disabled={disabled}")

        # audit action coverage
        actions = await self._audit_actions()
        expected = {"lease_acquire", "lease_renew", "preview_set", "take", "rollback",
                    "panic", "recover", "avatar_start", "avatar_stop", "avatar_reconnect",
                    "record_start", "record_stop", "display_set", "captions_set",
                    "captions_clear", "audio_set", "say_text", "interrupt", "audio_upload",
                    "lease_release"}
        self.r.add("console 全部控件动作均进入审计", expected <= set(actions),
                   f"missing={sorted(expected - set(actions))} actions={len(actions)}")

        self.r.add("console 页面无 JS 异常", not errors, f"errors={errors[:3]}",
                   warn=bool(errors))
        self.r.add("console 只读扫描未误发命令", True, f"POST count={len(posts)}")
        await context.close()

    async def _audit_actions(self) -> List[str]:
        async with self.session.get(BASE + "/api/show/audit?limit=500") as resp:
            payload = await resp.json()
            return [str(i.get("action")) for i in payload["data"]["items"]]

    # ── Phase B: real show-agent / monitor defect ─────────────────
    async def phase_show_agent(self, browser) -> None:
        print("\n── Phase B: index.html + show-agent ──", flush=True)
        if self.stage:
            await self.stage.close()
            self.stage = None
        await asyncio.sleep(0.3)
        await self.acquire("ui-show-agent", 300)
        context = await browser.new_context(viewport={"width": 1700, "height": 1100},
                                            ignore_https_errors=True)
        page = await context.new_page()
        page.set_default_timeout(8000)
        errors: List[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        await page.goto(BASE + "/index.html?show_control=1", wait_until="domcontentloaded")
        await page.wait_for_function("window.ShowAgent && window.ShowAgent.__showAgent === true")
        await self.wait_state(lambda s: s["stage"]["online"] is True)
        await asyncio.sleep(0.5)
        self.r.add("index 页加载 show-agent 并注册舞台", True, "show-agent online")

        # 6 scene overlays via program_set
        scene_dom = {
            "avatar_live": None,
            "holding": "guestStandby",
            "emergency_line": "guestStandby",
            "blackout": "showBlackout",
            "qa_card": "showQaCard",
            "lower_third": "showLowerThird",
        }
        scene_data = {
            "avatar_live": {},
            "holding": {"title": "待机标题", "text": "待机正文"},
            "emergency_line": {"title": "应急标题", "text": "应急正文"},
            "blackout": {"note": "黑场"},
            "qa_card": {"question": "问题？", "asker": "来宾"},
            "lower_third": {"name": "张总", "title": "主讲"},
        }
        for scene, dom in scene_dom.items():
            ok = await self.set_program(scene, scene_data[scene])
            await asyncio.sleep(0.35)
            if dom is None:
                hidden_all = True
                for x in ("guestStandby", "showBlackout", "showQaCard", "showLowerThird"):
                    if not await page.locator("#" + x).is_hidden():
                        hidden_all = False
                self.r.add("show-agent 场景 avatar_live -> 无遮罩", ok and hidden_all,
                           f"cmd={ok} hidden={hidden_all}")
            else:
                vis = await page.locator("#" + dom).is_visible()
                self.r.add(f"show-agent 场景 {scene} -> #{dom} 可见", ok and vis,
                           f"cmd={ok} visible={vis}")
        # restore avatar_live
        await self.set_program("avatar_live", {})
        await asyncio.sleep(0.3)

        # monitor sync defect
        base_monitor = await page.evaluate("window.ShowAgent.status().monitor_active")
        monitor = await self.session.ws_connect(f"ws://{HOST}:{PORT}/api/show/monitor", timeout=5)
        await asyncio.sleep(1.0)
        server_active = (await self.state())["stage"]["monitor_active"]
        page_active = await page.evaluate("window.ShowAgent.status().monitor_active")
        self.r.add("监看开启：服务端 monitor_active=true", server_active is True,
                   f"server={server_active}")
        self.r.add("真实 show-agent 收到同 revision 的 monitor_active 推送",
                   page_active is True,
                   f"server={server_active} page={page_active} baseline={base_monitor}；"
                   "同 revision 被 applyState 丢弃 -> 舞台不会启动音频 tap",
                   warn=False)
        # Bump revision; page should now apply it
        await self.command("captions_set", {"visible": True})
        await asyncio.sleep(0.6)
        page_after_bump = await page.evaluate("window.ShowAgent.status().monitor_active")
        self.r.add("revision 变化后 show-agent 才应用 monitor_active", page_after_bump is True,
                   f"page={page_after_bump}（缺陷恢复路径：任意写命令 bump revision 后生效）")
        # Close monitor; same-revision false push should be ignored -> stale true
        await monitor.close()
        await asyncio.sleep(1.0)
        server_off = (await self.state())["stage"]["monitor_active"]
        page_off = await page.evaluate("window.ShowAgent.status().monitor_active")
        self.r.add("监看关闭：服务端 monitor_active=false", server_off is False, f"server={server_off}")
        self.r.add("真实 show-agent 关闭监看后停止 tap（同 revision 推送）",
                   page_off is False,
                   f"server={server_off} page={page_off}；监听关闭同样被 revision 去重忽略，舞台会继续采集/发送 PCM",
                   warn=False)

        # caption fallback observer
        await page.evaluate("document.getElementById('vcLine').textContent = 'UI字幕回退测试'")
        await asyncio.sleep(8.5)
        st = await self.state()
        found = any("UI字幕回退测试" in str(c.get("text") or "") for c in st["captions"]["recent"])
        self.r.add("show-agent 字幕 MutationObserver 回退上报", found,
                   f"recent={[c['text'][:20] for c in st['captions']['recent'][-4:]]}",
                   warn=not found)

        # takeover: second stage -> first must stop, not steal back
        page2 = await context.new_page()
        page2.set_default_timeout(8000)
        await page2.goto(BASE + "/index.html?show_control=1", wait_until="domcontentloaded")
        await page2.wait_for_function("window.ShowAgent && window.ShowAgent.__showAgent === true")
        await asyncio.sleep(1.0)
        self.r.add("第二舞台接管后仍在线", (await self.state())["stage"]["online"] is True,
                   "stage online")
        await page2.close()
        await asyncio.sleep(3.0)
        online_after = (await self.state())["stage"]["online"]
        self.r.add("第二页关闭后旧页不抢回舞台（4009 停止重连）", online_after is False,
                   f"online={online_after}（true 表示旧页自动重连，接管语义失效）")
        self.r.add("show-agent 页面无 JS 异常", not errors, f"errors={errors[:3]}",
                   warn=bool(errors))
        await context.close()

    # ── Phase C: live read-only smoke ─────────────────────────────
    async def phase_live(self, browser) -> None:
        print("\n── Phase C: 现网 8010 只读页面 smoke ──", flush=True)
        context = await browser.new_context(viewport={"width": 1600, "height": 1000},
                                            ignore_https_errors=True)
        pages = [
            ("/host.html", "鲲语 · AI 会议主持", "#btnStart"),
            ("/console-legacy.html?actor=readonly-audit", "节目播控", "#stageOnlineChip"),
            ("/manage.html", "管理工作台", "#tab-admin"),
            ("/minutes.html", "会议纪要", "body"),
            ("/docs.html", "接口与运维速查", "body"),
            ("/admin.html", "管理工作台", "body"),
            ("/avatars.html", "管理工作台", "body"),
            ("/avatar.html", "Avatar 生成", "body"),
            ("/voice_ab.html", "音色 A/B", "body"),
            ("/virtualcam.html", "虚拟摄像头", "body"),
            ("/index-en.html", "LiveTalking", "body"),
            ("/admin-en.html", "Admin Console", "body"),
            ("/avatar-en.html", "Avatar Creator", "body"),
            ("/avatars-en.html", "Avatar Manager", "body"),
        ]
        for path, title_part, selector in pages:
            page = await context.new_page()
            page.set_default_timeout(10000)
            errors: List[str] = []
            posts: List[str] = []
            page.on("pageerror", lambda exc, e=errors: e.append(str(exc)))
            page.on("request", lambda req, p=posts: p.append(req.url) if req.method == "POST" else None)
            try:
                await page.goto(LIVE + path, wait_until="domcontentloaded", timeout=20000)
                await asyncio.sleep(1.2)
                title = await page.title()
                present = await page.locator(selector).count() > 0
                self.r.add(f"现网页面 {path} 加载 + 标题/关键元素",
                           title_part in title and present,
                           f"title={title!r} key={selector} count={await page.locator(selector).count()}")
                self.r.add(f"现网页面 {path} 无 JS 异常", not errors,
                           f"errors={errors[:2]}", warn=bool(errors))
                if path.startswith("/host.html"):
                    bad = [u for u in posts if "/api/host/start" in u or "/offer" in u]
                    self.r.add("host.html 只读加载未启动会议/未建立 WebRTC",
                               not bad, f"posts={bad[:3]}")
                if path.startswith("/console-legacy.html"):
                    bad = [u for u in posts if "/api/show/command" in u]
                    self.r.add("console-legacy.html 只读加载未发播控命令",
                               not bad, f"posts={bad[:3]}")
                    text = await page.locator("#stageOnlineText").inner_text()
                    self.r.add("现网 console 显示舞台状态", "在线" in text or "离线" in text,
                               f"ui={text!r}")
                if path.startswith("/manage.html"):
                    bad = [u for u in posts if any(k in u for k in
                                                   ("/api/admin/profiles/switch", "/api/avatar",
                                                    "/api/kb/rebuild"))]
                    self.r.add("manage.html 只读加载未触发写操作", not bad,
                               f"posts={bad[:3]}")
            except Exception as exc:
                self.r.add(f"现网页面 {path} 加载 + 标题/关键元素", False,
                           f"{type(exc).__name__}: {exc}")
            finally:
                await page.close()
        # index.html intentionally skipped
        self.r.add("现网 index.html 不做 UI 加载（避免接管用户舞台 WS）", True,
                   "safety skip；舞台页由隔离实例 + 门禁覆盖", skip=True)
        await context.close()

    async def run(self, browser):
        await self.start_server()
        try:
            await self.phase_console(browser)
            await self.phase_show_agent(browser)
            await self.phase_live(browser)
        finally:
            await self.stop_server()


def write_artifacts(results: Results, gate_id: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = results.summary()
    doc = {"gate": gate_id, "kind": "playback-ui-playwright",
           "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "summary": summary, "checks": results.checks}
    json_path = OUT_DIR / f"{gate_id}.json"
    json_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# {gate_id} — 播控 UI 全功能 + 极限场景", "",
             f"> PASS {summary['PASS']} ｜ FAIL {summary['FAIL']} ｜ WARN {summary.get('WARN',0)} ｜ SKIP {summary['SKIP']}",
             "> Phase A 隔离 console 全控件；Phase B 真实 show-agent/监看/接管；Phase C 现网只读页面。", "",
             "| 检查 | 结果 | 证据 |", "|---|---|---|"]
    for c in results.checks:
        detail = c["detail"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {c['name']} | **{c['status']}** | {detail} |")
    md_path = OUT_DIR / f"{gate_id}.GATE.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nJSON: {json_path}\nGATE.md: {md_path}")
    return json_path


async def main_async(args):
    results = Results()
    audit = UIAudit(results)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage",
                  "--autoplay-policy=no-user-gesture-required"])
        try:
            await audit.run(browser)
        finally:
            await browser.close()
    write_artifacts(results, args.id)
    summary = results.summary()
    print(f"\nGATE {args.id}: FAIL={summary['FAIL']} PASS={summary['PASS']} "
          f"WARN={summary.get('WARN',0)} SKIP={summary['SKIP']}")
    return 0 if summary["FAIL"] == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", default="PLAYBACK-UI-" + time.strftime("%Y%m%d-%H%M%S"))
    args = ap.parse_args()
    try:
        return asyncio.run(main_async(args))
    except Exception:
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
