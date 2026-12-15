#!/usr/bin/env python3
"""播控（Show Control Plane）极限测试：隔离实例、全动作、全边界、并发/接管/持久化。

不触碰 8010 现网、8002/18800/18830/18010 后端；只在本进程内监听 127.0.0.1:18052。
舞台与数字人均为测试桩，用于验证控制面语义与 HTTP/WS 契约。

输出：tests/baseline/gates/PLAYBACK-STATE-<id>.json / .GATE.md
退出码：0 = 无 FAIL；1 = 有 FAIL。
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import statistics
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp
from aiohttp import web
from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.session_manager import session_manager  # noqa: E402
from server.show_routes import setup_show_routes  # noqa: E402
from server.show_state import ShowState  # noqa: E402

BASE_HOST = "127.0.0.1"
PORT = 18052
BASE = f"http://{BASE_HOST}:{PORT}"
SID = "fake-show-audit"

OUT_DIR = ROOT / "tests" / "baseline" / "gates"


def jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (20, 120, 200)).save(buf, "JPEG", quality=70)
    return buf.getvalue()


def wav_bytes(seconds: float = 0.2, rate: int = 16000) -> bytes:
    import math
    import struct
    n = int(seconds * rate)
    frames = b"".join(
        struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / rate)))
        for i in range(n)
    )
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + len(frames), b"WAVE", b"fmt ", 16, 1, 1,
        rate, rate * 2, 2, 16, b"data", len(frames),
    )
    return header + frames


class Results:
    def __init__(self):
        self.checks: List[Dict[str, Any]] = []
        self.started = time.time()

    def add(self, name: str, ok: bool, detail: str = "", metrics: Optional[Dict[str, Any]] = None,
            skip: bool = False) -> bool:
        status = "SKIP" if skip else ("PASS" if ok else "FAIL")
        self.checks.append({"name": name, "status": status, "detail": str(detail)[:800],
                            "metrics": metrics or {}})
        print(f"  [{status}] {name}: {detail}", flush=True)
        return ok

    def reject(self, name: str, detail: str) -> bool:
        return self.add(name, False, detail)

    def summary(self) -> Dict[str, int]:
        out = {"PASS": 0, "FAIL": 0, "SKIP": 0}
        for c in self.checks:
            out[c["status"]] = out.get(c["status"], 0) + 1
        return out


class FakeAvatar:
    def __init__(self):
        self.messages: List[Dict[str, Any]] = []
        self.flushes = 0
        self.audio: List[Dict[str, Any]] = []
        self.quit_event = None
        self.recording = False
        self.speaking = False
        self._humanaudio_lock = None

    def put_msg_txt(self, text, datainfo=None):
        self.messages.append({"text": text, "datainfo": datainfo or {}})

    def flush_talk(self):
        self.flushes += 1

    def put_audio_file(self, filebytes, datainfo=None):
        self.audio.append({"bytes": len(filebytes), "datainfo": datainfo or {}})

    def capture_audio_context(self):
        return {"source": "audit"}

    def is_speaking(self):
        return self.speaking


class FakeDeliverStage:
    """One stage WS client that answers commands and sends heartbeats."""

    def __init__(self, sid: str = SID, ack: str = "ok", page: str = "audit-stage"):
        self.sid = sid
        self.ack = ack
        self.page = page
        self.ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self.commands: List[Dict[str, Any]] = []
        self.read_task: Optional[asyncio.Task] = None
        self.hb_task: Optional[asyncio.Task] = None
        self.closed_code: Optional[int] = None
        self.error_messages: List[str] = []

    async def connect(self, session: aiohttp.ClientSession, token: Optional[str] = None):
        url = f"ws://{BASE_HOST}:{PORT}/api/show/ws?role=stage&page={self.page}"
        if token:
            url += "&token=" + token
        self.ws = await session.ws_connect(
            url, timeout=5, heartbeat=15, headers={"X-Kunyu-Stage": "1"})
        hello = await self.ws.receive_json(timeout=5)
        assert hello.get("type") == "hello", hello
        await self.ws.send_json({"type": "hello", "data": {
            "sessionid": self.sid, "conn": "connected", "page": self.page,
            "viewport": {"width": 1920, "height": 1080, "dpr": 1},
        }})
        self.read_task = asyncio.create_task(self._read_loop())
        self.hb_task = asyncio.create_task(self._heartbeat())
        return self

    async def _heartbeat(self):
        try:
            while self.ws and not self.ws.closed:
                await asyncio.sleep(2.0)
                if self.ws and not self.ws.closed:
                    await self.ws.send_json({"type": "status", "data": {
                        "sessionid": self.sid, "conn": "connected", "speaking": False,
                        "recording": False, "applied_revision": 0,
                    }})
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _read_loop(self):
        try:
            async for msg in self.ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        payload = json.loads(msg.data)
                    except Exception:
                        continue
                    if payload.get("type") == "command":
                        self.commands.append(payload)
                        if self.ack == "ok":
                            await self.ws.send_json({
                                "type": "ack", "id": payload.get("id"), "ok": True,
                                "effect_ms": 3, "result": {"fake": True},
                            })
                        elif self.ack == "error":
                            await self.ws.send_json({
                                "type": "ack", "id": payload.get("id"), "ok": False,
                                "effect_ms": 999, "error": "fake stage failure",
                            })
                        elif self.ack == "weird":
                            await self.ws.send_json({
                                "type": "ack", "id": payload.get("id"), "ok": True,
                                "effect_ms": "abc", "result": ["not", "dict"],
                            })
                        # ack == "none": stay silent to exercise the 2s timeout
                    elif payload.get("type") == "error":
                        self.error_messages.append(str(payload.get("message")))
                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE,
                                  aiohttp.WSMsgType.ERROR):
                    # ClientWebSocketResponse.close_code reports 1006 even when
                    # the server sent an application close code; msg.data is
                    # the actual wire code (4009 here).
                    self.closed_code = msg.data if isinstance(msg.data, int) else self.ws.close_code
                    break
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.error_messages.append(f"read: {exc}")

    async def close(self):
        for task in (self.read_task, self.hb_task):
            if task:
                task.cancel()
        if self.ws and not self.ws.closed:
            await self.ws.close()


class Harness:
    def __init__(self, results: Results):
        self.r = results
        self.session: Optional[aiohttp.ClientSession] = None
        self.stage: Optional[FakeDeliverStage] = None
        self.avatar = FakeAvatar()
        self.lease_id: Optional[str] = None
        self.audit_dir = Path("/tmp/kunyu-playback-state-audit")
        self.state_path = self.audit_dir / "state.json"
        self.audit_path = self.audit_dir / "audit.jsonl"

    def new_cid(self) -> str:
        return "audit-" + uuid.uuid4().hex[:20]

    async def start(self):
        self.audit_dir.mkdir(parents=True, exist_ok=True)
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
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, BASE_HOST, PORT)
        await self.site.start()
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        await asyncio.sleep(0.2)

    def fake_llm(self, text, avatar, datainfo):
        self.llm_calls = getattr(self, "llm_calls", [])
        self.llm_calls.append({"text": text, "avatar": avatar, "datainfo": datainfo})

    async def stop(self):
        if self.stage:
            await self.stage.close()
        if self.session:
            await self.session.close()
        await self.runner.cleanup()
        session_manager.sessions.pop(SID, None)

    # ── HTTP helpers ──────────────────────────────────────────────
    async def get(self, path: str):
        assert self.session
        async with self.session.get(BASE + path) as resp:
            body = await resp.read()
            try:
                parsed = json.loads(body)
            except Exception:
                parsed = None
            return resp.status, parsed, dict(resp.headers), body

    async def post(self, path: str, payload: Any, headers: Optional[Dict[str, str]] = None,
                   raw: Optional[str] = None):
        assert self.session
        kw: Dict[str, Any] = {"headers": headers or {}}
        if raw is not None:
            kw["data"] = raw
            kw["headers"] = {**kw["headers"], "Content-Type": "application/json"}
        else:
            kw["json"] = payload
        async with self.session.post(BASE + path, **kw) as resp:
            body = await resp.read()
            try:
                parsed = json.loads(body)
            except Exception:
                parsed = None
            return resp.status, parsed, dict(resp.headers), body

    async def state(self) -> Dict[str, Any]:
        status, payload, _, _ = await self.get("/api/show/state")
        if status != 200 or not isinstance(payload, dict):
            raise AssertionError(f"/api/show/state failed status={status}")
        return payload["data"]

    async def revision(self) -> int:
        return int((await self.state())["revision"])

    async def command(self, action: str, args: Optional[Dict[str, Any]] = None,
                      expected: Any = "auto", lease: Any = "auto", cid: Optional[str] = None,
                      actor: str = "audit-actor", extra: Optional[Dict[str, Any]] = None):
        payload: Dict[str, Any] = {"command_id": cid or self.new_cid(),
                                   "action": action, "actor": actor,
                                   "args": args if args is not None else {}}
        if expected == "auto":
            expected = await self.revision()
        if expected is not None:
            payload["expected_revision"] = expected
        if lease == "auto":
            lease = self.lease_id
        if lease is not None:
            payload["lease_id"] = lease
        if extra:
            payload.update(extra)
        return await self.post("/api/show/command", payload)

    async def acquire(self, actor: str = "audit-actor", ttl: float = 300) -> Optional[str]:
        status, payload, _, _ = await self.command(
            "lease_acquire", {"ttl_sec": ttl}, expected=None, lease=None, actor=actor)
        if status != 200:
            return None
        self.lease_id = payload["data"].get("lease_id")
        return self.lease_id

    async def release(self):
        await self.command("lease_release", {}, lease="auto")
        self.lease_id = None

    async def mutate(self, action: str, args: Optional[Dict[str, Any]] = None,
                     confirm: Optional[bool] = None):
        expected = await self.revision()
        if confirm is not None:
            args = dict(args or {})
            args["confirm"] = confirm
        return await self.command(action, args, expected=expected)

    async def stage_connect(self, ack: str = "ok", sid: str = SID,
                            page: str = "audit-stage") -> FakeDeliverStage:
        stage = FakeDeliverStage(sid=sid, ack=ack, page=page)
        await stage.connect(self.session)
        self.stage = stage
        return stage

    # ── test groups ────────────────────────────────────────────────
    async def test_http_basics(self):
        print("\n── HTTP 基础契约 ──", flush=True)
        status, payload, headers, _ = await self.get("/api/show/state")
        ok = status == 200 and isinstance(payload, dict) and payload.get("code") == 0
        data = payload.get("data", {}) if ok else {}
        required = {"revision", "updated_at", "mode", "program", "preview", "captions",
                    "audio", "display", "avatar", "meeting", "stage", "lease", "preflight"}
        self.r.add("GET /api/show/state 200 + 全字段", ok and required <= set(data),
                   f"status={status} missing={sorted(required - set(data))}")
        self.r.add("state Cache-Control: no-store", headers.get("Cache-Control") == "no-store",
                   str(headers.get("Cache-Control")))

        for path in ("/api/show/preflight", "/api/show/audit?limit=1"):
            status, payload, headers, _ = await self.get(path)
            self.r.add(f"GET {path} 200 JSON/no-store",
                       status == 200 and isinstance(payload, dict)
                       and headers.get("Cache-Control") == "no-store",
                       f"status={status}")

        status, payload, _, _ = await self.get("/api/show/audit?limit=0")
        self.r.add("audit limit=0 收敛为 1", status == 200 and len(payload["data"]["items"]) <= 1,
                   str(payload.get("data", {}).get("items")))
        status, payload, _, _ = await self.get("/api/show/audit?limit=9999")
        self.r.add("audit limit=9999 收敛为 500", status == 200 and len(payload["data"]["items"]) <= 500,
                   f"items={len(payload.get('data', {}).get('items', []))}")
        status, payload, _, _ = await self.get("/api/show/audit?limit=abc")
        self.r.add("audit limit=abc 回退 100", status == 200,
                   f"status={status}")

        status, _, _, _ = await self.get("/api/show/frame")
        self.r.add("frame 未收到缩略图 -> 404", status == 404, f"status={status}")

        for path, method in (("/api/show/state", "POST"), ("/api/show/command", "GET"),
                             ("/api/show/preflight", "POST")):
            async with self.session.request(method, BASE + path) as resp:
                self.r.add(f"{method} {path} -> 405", resp.status == 405,
                           f"status={resp.status}")

        status, payload, _, _ = await self.post("/api/show/command", None, raw="not-json")
        self.r.add("命令非法 JSON -> 400 invalid", status == 400 and payload.get("code") == "invalid",
                   f"status={status} body={payload}")
        for bad in (["list"], "string", 7, None):
            status, payload, _, _ = await self.post("/api/show/command", bad)
            self.r.add(f"命令非对象 {type(bad).__name__} -> 400",
                       status == 400 and payload.get("code") == "invalid",
                       f"status={status} body={payload}")

    async def test_command_validation(self):
        print("\n── command_id / action / revision / args 边界 ──", flush=True)
        lease = await self.acquire()
        self.r.add("lease_acquire 成功并返回 lease_id", bool(lease), str(lease))

        cases = [
            ("缺 command_id", {"action": "captions_set", "args": {"visible": True},
                             "expected_revision": 0, "lease_id": lease}),
            ("空 command_id", {"command_id": "   ", "action": "captions_set",
                             "args": {"visible": True}, "expected_revision": 0,
                             "lease_id": lease}),
            ("command_id 非字符串", {"command_id": 123, "action": "captions_set",
                                 "args": {"visible": True}, "expected_revision": 0,
                                 "lease_id": lease}),
            ("command_id 65 字符", {"command_id": "x" * 65, "action": "captions_set",
                                "args": {"visible": True}, "expected_revision": 0,
                                "lease_id": lease}),
            ("缺 action", {"command_id": self.new_cid(), "expected_revision": 0,
                          "lease_id": lease, "args": {}}),
            ("未知 action", {"command_id": self.new_cid(), "action": "open_door",
                          "expected_revision": 0, "lease_id": lease, "args": {}}),
            ("大小写变体 Say_Text", {"command_id": self.new_cid(), "action": "Say_Text",
                                 "expected_revision": 0, "lease_id": lease,
                                 "args": {"text": "x"}}),
            ("public 调 internal audio_upload", {"command_id": self.new_cid(),
                                                "action": "audio_upload",
                                                "expected_revision": 0, "lease_id": lease,
                                                "args": {"bytes": 1}}),
            ("args 非对象", {"command_id": self.new_cid(), "action": "captions_set",
                          "expected_revision": 0, "lease_id": lease, "args": ["x"]}),
            ("缺 expected_revision", {"command_id": self.new_cid(), "action": "captions_set",
                                    "lease_id": lease, "args": {"visible": True}}),
            ("expected_revision=null", {"command_id": self.new_cid(), "action": "captions_set",
                                       "expected_revision": None, "lease_id": lease,
                                       "args": {"visible": True}}),
            ("expected_revision=true(bool)", {"command_id": self.new_cid(),
                                             "action": "captions_set",
                                             "expected_revision": True, "lease_id": lease,
                                             "args": {"visible": True}}),
            ("expected_revision='1'", {"command_id": self.new_cid(), "action": "captions_set",
                                      "expected_revision": "1", "lease_id": lease,
                                      "args": {"visible": True}}),
            ("expected_revision=1.0", {"command_id": self.new_cid(), "action": "captions_set",
                                      "expected_revision": 1.0, "lease_id": lease,
                                      "args": {"visible": True}}),
        ]
        for name, payload in cases:
            status, body, _, _ = await self.post("/api/show/command", payload)
            code = body.get("code") if isinstance(body, dict) else None
            self.r.add(name + " -> 400 invalid", status == 400 and code in ("invalid",),
                       f"status={status} code={code}")

        # 63/64 char command id accepted (lease action, no revision bump)
        for n in (63, 64):
            status, body, _, _ = await self.command(
                "lease_renew", {"ttl_sec": 300}, cid="y" * n, expected=None)
            self.r.add(f"command_id {n} 字符可接受", status == 200,
                       f"status={status} code={body.get('code') if body else None}")

        # whitespace trimmed
        status, body, _, _ = await self.command(
            "lease_renew", {"ttl_sec": 300}, cid="  trimmed-id  ", expected=None)
        self.r.add("command_id 首尾空白自动 trim", status == 200, f"status={status}")

        # Warm up revision so stale/future tests are meaningful.
        status, body, _, _ = await self.mutate("captions_set", {"visible": True})
        self.r.add("基线写命令成功（revision>0）", status == 200, f"status={status}")

        # stale revision
        current = await self.revision()
        status, body, _, _ = await self.command(
            "captions_set", {"visible": True}, expected=current - 1,
            cid=self.new_cid())
        self.r.add("过期 expected_revision -> 409 conflict",
                   status == 409 and body.get("code") == "conflict"
                   and body.get("data", {}).get("revision") == current,
                   f"status={status} body-code={body.get('code') if body else None} rev={current}")
        # future revision
        current = await self.revision()
        status, body, _, _ = await self.command(
            "captions_set", {"visible": True}, expected=current + 1, cid=self.new_cid())
        self.r.add("超前 expected_revision -> 409 conflict", status == 409,
                   f"status={status} rev={current}")

        # no lease / wrong lease
        current = await self.revision()
        status, body, _, _ = await self.command(
            "captions_set", {"visible": True}, expected=current, lease=None, cid=self.new_cid())
        self.r.add("无 lease 写命令 -> 403 lease_required",
                   status == 403 and body.get("code") == "lease_required",
                   f"status={status} code={body.get('code') if body else None}")
        status, body, _, _ = await self.command(
            "captions_set", {"visible": True}, expected=current, lease="lease-wrong",
            cid=self.new_cid())
        self.r.add("错误 lease_id 写命令 -> 403 lease_required", status == 403,
                   f"status={status}")

    async def test_lease_lifecycle(self):
        print("\n── 租约生命周期 / TTL 边界 ──", flush=True)
        await self.release()
        # no lease renew/release
        for action in ("lease_renew", "lease_release"):
            status, body, _, _ = await self.command(action, {}, expected=None, lease=None,
                                                    cid=self.new_cid())
            self.r.add(f"无租约 {action} -> 403", status == 403,
                       f"status={status} code={body.get('code') if body else None}")

        cases = [
            ("ttl_sec=0", 0, 400),
            ("ttl_sec=-1", -1, 400),
            ("ttl_sec=abc(回退默认15s)", "abc", 200),
            ("ttl_sec=true(bool,回退默认15s)", True, 200),
            ("ttl_sec=1e9(封顶300s)", 1e9, 200),
            ("ttl_sec=0.1s", 0.1, 200),
        ]
        for name, ttl, expect in cases:
            # Each case starts from no lease: release anything currently active.
            st = await self.state()
            active = st.get("lease")
            if active and int(active.get("expires_at") or 0) > int(time.time() * 1000):
                await self.command("lease_release", {}, expected=None,
                                   lease=active.get("id"), cid=self.new_cid())
            self.lease_id = None
            status, body, _, _ = await self.command(
                "lease_acquire", {"ttl_sec": ttl}, expected=None, lease=None, actor="ttl-" + name,
                cid=self.new_cid())
            ok = status == expect
            lease = body.get("data", {}).get("lease_id") if body else None
            if status == 200:
                ttl_out = None
                if lease:
                    st = await self.state()
                    ttl_out = st.get("lease") and int(st["lease"]["expires_at"])
                self.lease_id = lease
            else:
                self.lease_id = None
            self.r.add(name + f" -> {expect}", ok, f"status={status} code={body.get('code') if body else None}")
            # Clean up: an active lease would make the next case return lease_held.
            if status == 200 and self.lease_id:
                await self.command("lease_release", {}, expected=None,
                                   lease=self.lease_id, cid=self.new_cid())
            if name == "ttl_sec=0.1s":
                await asyncio.sleep(0.2)
            self.lease_id = None

        # expiry: ttl 0.1 -> sleep 0.25 -> renew must fail
        self.lease_id = None
        status, body, _, _ = await self.command(
            "lease_acquire", {"ttl_sec": 0.1}, expected=None, lease=None,
            actor="expiry-actor", cid=self.new_cid())
        self.r.add("ttl=0.1 获取成功", status == 200, f"status={status}")
        old = body.get("data", {}).get("lease_id") if body else None
        self.lease_id = old
        await asyncio.sleep(0.25)
        st = await self.state()
        self.r.add("过期租约仍在 snapshot.lease 但 active_lease 为空",
                   st.get("lease") is not None and st["lease"]["expires_at"] <= int(time.time() * 1000),
                   f"expires_at={st.get('lease', {}).get('expires_at') if st.get('lease') else None}")
        status, body, _, _ = await self.command("lease_renew", {"ttl_sec": 300},
                                                expected=None, cid=self.new_cid())
        self.r.add("过期后 lease_renew -> 403", status == 403, f"status={status}")
        status, body, _, _ = await self.command("lease_release", {}, expected=None,
                                                cid=self.new_cid())
        self.r.add("过期后 lease_release -> 403", status == 403, f"status={status}")
        # new actor can acquire after expiry
        self.lease_id = None
        status, body, _, _ = await self.command(
            "lease_acquire", {"ttl_sec": 300}, expected=None, lease=None,
            actor="post-expiry", cid=self.new_cid())
        self.r.add("过期后新 actor 可获取", status == 200, f"status={status}")
        self.lease_id = body.get("data", {}).get("lease_id") if body else None

        # lease held: second actor cannot acquire; same actor re-acquire extends
        holder = self.lease_id
        status, body, _, _ = await self.command(
            "lease_acquire", {"ttl_sec": 300}, expected=None, lease=None,
            actor="second-actor", cid=self.new_cid())
        self.r.add("租约被占 -> 第二 actor 409 lease_held",
                   status == 409 and body.get("code") == "lease_held"
                   and body.get("data", {}).get("lease", {}).get("id") == holder,
                   f"status={status} code={body.get('code') if body else None}")
        status, body, _, _ = await self.command(
            "lease_acquire", {"ttl_sec": 300}, expected=None, lease=holder,
            actor="audit-actor", cid=self.new_cid())
        self.r.add("持有者带 lease_id 重新 acquire 可续期", status == 200,
                   f"status={status}")
        # release then acquire by second actor works
        status, body, _, _ = await self.command("lease_release", {}, expected=None,
                                                lease=holder, cid=self.new_cid())
        self.r.add("持有者 release -> 200", status == 200, f"status={status}")
        self.lease_id = None
        status, body, _, _ = await self.command(
            "lease_acquire", {"ttl_sec": 300}, expected=None, lease=None,
            actor="second-actor", cid=self.new_cid())
        self.r.add("释放后第二 actor 可获取", status == 200, f"status={status}")
        self.lease_id = body.get("data", {}).get("lease_id") if body else None

    async def test_scene_commands(self):
        print("\n── preview / take / program / rollback ──", flush=True)
        scenes = {
            "avatar_live": {},
            "holding": {"title": "技术暂停", "text": "现场设备调整中"},
            "emergency_line": {"title": "应急", "text": "请稍候"},
            "blackout": {"note": "暗场"},
            "qa_card": {"question": "联调验收定在什么时候？", "asker": "观众"},
            "lower_third": {"name": "张三", "title": "主讲人", "note": "备注"},
        }
        for scene, data in scenes.items():
            before = await self.revision()
            status, body, _, _ = await self.mutate("preview_set", {"scene": scene, "data": data})
            after = await self.revision()
            st = await self.state()
            self.r.add(f"preview_set {scene} 200 + revision+1",
                       status == 200 and after == before + 1
                       and st["preview"]["scene"] == scene,
                       f"status={status} rev={before}->{after} preview={st['preview']['scene']}")

        # data normalization: extras dropped, oversize text capped, null -> ""
        long_text = "长" * 2500
        status, _, _, _ = await self.mutate(
            "preview_set", {"scene": "holding", "data": {
                "title": "x" * 500, "text": long_text, "extra": "drop", "nested": {"a": 1}}})
        st = await self.state()
        pdata = st["preview"]["data"]
        self.r.add("preview data 越界字段剔除/截断",
                   status == 200 and "extra" not in pdata and "nested" not in pdata
                   and len(pdata.get("text", "")) == 2000 and len(pdata.get("title", "")) == 400,
                   f"title={len(pdata.get('title', ''))} text={len(pdata.get('text', ''))} keys={list(pdata)}")
        status, _, _, _ = await self.mutate(
            "preview_set", {"scene": "holding", "data": {"title": None, "text": 123}})
        st = await self.state()
        self.r.add("preview data null/数字归一化",
                   status == 200 and st["preview"]["data"].get("title") == ""
                   and st["preview"]["data"].get("text") == "123",
                   str(st["preview"]["data"]))

        for bad in ({"scene": "unknown", "data": {}}, {"scene": "", "data": {}},
                    {"scene": "holding", "data": ["not-dict"]}, {"scene": None, "data": {}}):
            status, body, _, _ = await self.mutate("preview_set", bad)
            self.r.add(f"preview_set 非法 scene/data {bad.get('scene')!r} -> 400",
                       status == 400, f"status={status}")

        # take applies preview + prev stack
        before = await self.revision()
        status, _, _, _ = await self.mutate("preview_set", {"scene": "qa_card",
                                                           "data": {"question": "Q?", "asker": "A"}})
        status2, body, _, _ = await self.mutate("take")
        st = await self.state()
        self.r.add("take 应用 preview 到 program",
                   status2 == 200 and st["program"]["scene"] == "qa_card"
                   and st["program"]["data"]["question"] == "Q?"
                   and len(st["program"]["prev"]) >= 1,
                   f"status={status2} program={st['program']['scene']} prev={len(st['program']['prev'])}")
        # rollback
        status, body, _, _ = await self.mutate("rollback")
        st = await self.state()
        self.r.add("rollback 恢复上一节目", status == 200 and st["program"]["scene"] != "qa_card",
                   f"status={status} program={st['program']['scene']}")

        # rollback empty: drain until empty
        drained = 0
        while True:
            st = await self.state()
            if not st["program"]["prev"]:
                break
            status, body, _, _ = await self.mutate("rollback")
            if status != 200:
                break
            drained += 1
            if drained > 30:
                break
        status, body, _, _ = await self.mutate("rollback")
        self.r.add("prev 空时 rollback -> 400", status == 400 and body.get("code") == "invalid",
                   f"status={status} drained={drained}")

        # program_set confirm rules
        for scene in ("avatar_live", "holding", "emergency_line", "blackout"):
            status, _, _, _ = await self.mutate("program_set", {"scene": scene, "data": {}})
            self.r.add(f"program_set {scene} 无需 confirm -> 200", status == 200, f"status={status}")
        for scene in ("qa_card", "lower_third"):
            status, body, _, _ = await self.mutate("program_set", {"scene": scene, "data": {}})
            self.r.add(f"program_set {scene} 缺 confirm -> 400 confirm_required",
                       status == 400 and body.get("code") == "confirm_required",
                       f"status={status} code={body.get('code') if body else None}")
            for confirm, expect in ((True, 200), (1, 200), ("true", 400), (False, 400), (0, 400), (None, 400)):
                status, body, _, _ = await self.mutate(
                    "program_set", {"scene": scene, "data": {"question": "Q", "name": "N"}},
                    confirm=confirm)
                self.r.add(f"program_set {scene} confirm={confirm!r} -> {expect}",
                           status == expect, f"status={status} code={body.get('code') if body else None}")

    async def test_panic_and_toggles(self):
        print("\n── panic/recover + 字幕/音频/大屏/头像/录制 ──", flush=True)
        if self.stage is None or self.stage.ws is None or self.stage.ws.closed:
            await self.stage_connect(page="panic-stage")
            await asyncio.sleep(0.2)
            st = await self.state()
            self.r.add("舞台在线 + avatar connected -> preflight GO",
                       st["preflight"]["status"] == "GO",
                       f"status={st['preflight']['status']}")
        before = await self.revision()
        status, body, _, _ = await self.mutate("panic", {})
        st = await self.state()
        self.r.add("panic 默认文案 + holding + 静音 + 字幕隐藏",
                   status == 200 and st["program"]["scene"] == "holding"
                   and st["program"]["data"]["title"] == "直播暂停"
                   and st["audio"]["muted"] is True and st["captions"]["visible"] is False
                   and st["revision"] == before + 1,
                   f"scene={st['program']['scene']} audio={st['audio']} caps={st['captions']['visible']}")
        status, body, _, _ = await self.mutate(
            "panic", {"title": "T" * 500, "text": "X" * 3000})
        st = await self.state()
        self.r.add("panic 超长文案截断",
                   status == 200 and len(st["program"]["data"]["title"]) == 200
                   and len(st["program"]["data"]["text"]) == 2000,
                   f"title={len(st['program']['data']['title'])} text={len(st['program']['data']['text'])}")
        status, body, _, _ = await self.mutate("recover")
        st = await self.state()
        self.r.add("recover 恢复 avatar_live + 解除静音 + 字幕显示",
                   status == 200 and st["program"]["scene"] == "avatar_live"
                   and st["audio"]["muted"] is False and st["captions"]["visible"] is True,
                   f"scene={st['program']['scene']}")

        # captions_set matrix
        for value, expect in ((True, 200), (False, 200), (1, 200), (0, 200),
                              ("true", 400), (2, 400), (None, 400), ([], 400)):
            status, body, _, _ = await self.mutate("captions_set", {"visible": value})
            self.r.add(f"captions visible={value!r} -> {expect}", status == expect,
                       f"status={status}")
        for mode, expect in (("all", 200), ("host_only", 200), ("off", 200),
                             ("ALL", 400), ("", 400), (None, 400), ("bogus", 400)):
            status, body, _, _ = await self.mutate("captions_set", {"mode": mode})
            self.r.add(f"captions mode={mode!r} -> {expect}", status == expect,
                       f"status={status}")
        status, body, _, _ = await self.mutate("captions_set", {})
        self.r.add("captions_set 空 args -> 400", status == 400, f"status={status}")

        for action, field in (("audio_set", "muted"), ("display_set", "bigscreen")):
            for value, expect in ((True, 200), (False, 200), (1, 200), (0, 200),
                                  ("true", 400), (2, 400), (None, 400), ({}, 400)):
                status, body, _, _ = await self.mutate(action, {field: value})
                self.r.add(f"{action} {field}={value!r} -> {expect}", status == expect,
                           f"status={status}")

        for action in ("avatar_start", "avatar_stop", "avatar_reconnect",
                       "record_start", "record_stop"):
            before = await self.revision()
            status, body, _, _ = await self.mutate(action)
            st = await self.state()
            self.r.add(f"{action} 200 + revision+1", status == 200 and st["revision"] == before + 1,
                       f"status={status} desired={st['avatar']['desired']} recording={st['avatar']['recording']}")

        # captions_clear
        await self.stage.ws.send_json({"type": "caption", "data": {"text": "第一条", "speaker": "A"}})
        await asyncio.sleep(0.1)
        status, body, _, _ = await self.mutate("captions_clear")
        st = await self.state()
        self.r.add("captions_clear 清空 recent", status == 200 and st["captions"]["recent"] == [],
                   f"status={status} recent={len(st['captions']['recent'])}")

    async def test_effect_actions(self):
        print("\n── say_text / interrupt / audio_upload ──", flush=True)
        # no session declared
        old_sid = self.stage.sid
        await self.stage.ws.send_json({"type": "hello", "data": {"sessionid": "", "conn": "connected"}})
        await asyncio.sleep(0.1)
        status, body, _, _ = await self.command("say_text", {"text": "你好"}, cid=self.new_cid())
        self.r.add("无舞台会话 say_text -> 409 unavailable",
                   status == 409 and body.get("code") == "unavailable",
                   f"status={status} code={body.get('code') if body else None}")
        status, body, _, _ = await self.command("interrupt", {}, cid=self.new_cid())
        self.r.add("无舞台会话 interrupt -> 409 unavailable", status == 409, f"status={status}")

        await self.stage.ws.send_json({"type": "hello", "data": {"sessionid": SID, "conn": "connected"}})
        await asyncio.sleep(0.1)
        self.avatar.messages.clear()
        self.avatar.flushes = 0
        for text, expect in (("", 400), ("   ", 400), (None, 400), (123, 200),
                             ("你好，鲲语。", 200), ("字" * 6000, 200), ("字" * 6001, 400)):
            status, body, _, _ = await self.command("say_text", {"text": text}, cid=self.new_cid())
            self.r.add(f"say_text len={len(str(text)) if text is not None else None} -> {expect}",
                       status == expect, f"status={status} code={body.get('code') if body else None}")
        self.r.add("say_text echo 调用 put_msg_txt（含数字转字符串）",
                   len(self.avatar.messages) == 3
                   and self.avatar.messages[0]["text"] == "123",
                   f"messages={[m['text'][:12] for m in self.avatar.messages]}")

        for kind, expect in (("echo", 200), ("chat", 200), ("CHAT", 200), ("bad", 400), ("", 200), (None, 200)):
            status, body, _, _ = await self.command(
                "say_text", {"text": "类型测试", "type": kind}, cid=self.new_cid())
            self.r.add(f"say_text type={kind!r} -> {expect}", status == expect,
                       f"status={status} code={body.get('code') if body else None}")
        await asyncio.sleep(0.3)
        self.r.add("say_text chat 调度 llm_response", len(getattr(self, "llm_calls", [])) == 2,
                   f"llm_calls={len(getattr(self, 'llm_calls', []))}")

        for interrupt, expect in ((True, 200), (1, 200), ("true", 400), (2, 400), (None, 400)):
            self.avatar.flushes = 0
            status, body, _, _ = await self.command(
                "say_text", {"text": "打断", "interrupt": interrupt}, cid=self.new_cid())
            self.r.add(f"say_text interrupt={interrupt!r} -> {expect}",
                       status == expect and (expect != 200 or self.avatar.flushes == 1),
                       f"status={status} flushes={self.avatar.flushes}")

        self.avatar.flushes = 0
        status, body, _, _ = await self.command("interrupt", {}, cid=self.new_cid())
        self.r.add("interrupt 调用 flush_talk", status == 200 and self.avatar.flushes == 1,
                   f"status={status} flushes={self.avatar.flushes}")

        # audio upload: header / file / size / duplicate
        async def upload(headers: Dict[str, str], content: bytes = b"", filename: str = "a.wav"):
            form = aiohttp.FormData()
            form.add_field("file", content, filename=filename, content_type="audio/wav")
            async with self.session.post(BASE + "/api/show/audio", data=form,
                                         headers=headers) as resp:
                raw = await resp.read()
                try:
                    body = json.loads(raw)
                except Exception:
                    body = None
                return resp.status, body

        rev = await self.revision()
        base_headers = {"X-Show-Revision": str(rev), "X-Show-Lease": self.lease_id,
                        "X-Show-Actor": "audit"}
        status, body = await upload({})
        self.r.add("audio 缺 revision header -> 400", status == 400, f"status={status}")
        status, body = await upload({"X-Show-Revision": "abc", "X-Show-Lease": self.lease_id})
        self.r.add("audio revision 非整数 -> 400", status == 400, f"status={status}")
        status, body = await upload(base_headers)
        self.r.add("audio 空文件 -> 400", status == 400, f"status={status}")
        status, body = await upload({**base_headers, "X-Show-Command-Id": "z" * 65},
                                    wav_bytes(0.1))
        self.r.add("audio command_id 65 字符 -> 400", status == 400, f"status={status}")
        status, body = await upload({**base_headers, "X-Show-Revision": str(rev - 1)},
                                    wav_bytes(0.1))
        self.r.add("audio 过期 revision -> 409", status == 409, f"status={status}")
        status, body = await upload({**base_headers, "X-Show-Lease": "bad"}, wav_bytes(0.1))
        self.r.add("audio 错误 lease -> 403", status == 403, f"status={status}")
        self.avatar.audio.clear()
        cid64 = "audio-" + uuid.uuid4().hex[:16]
        status, body = await upload({**base_headers, "X-Show-Command-Id": cid64}, wav_bytes(0.1))
        self.r.add("audio 正常上传 -> 200 且入队",
                   status == 200 and len(self.avatar.audio) == 1
                   and body.get("data", {}).get("bytes", 0) > 0,
                   f"status={status} audio={self.avatar.audio}")
        status, body = await upload({**base_headers, "X-Show-Command-Id": cid64}, wav_bytes(0.1))
        self.r.add("audio 同 command_id 重放 -> duplicate=true 且不重复入队",
                   status == 200 and body.get("data", {}).get("duplicate") is True
                   and len(self.avatar.audio) == 1,
                   f"status={status} duplicate={body.get('data', {}).get('duplicate')} audio={len(self.avatar.audio)}")

        # 51MB > 50MB limit
        big = b"\0" * (50 * 1024 * 1024 + 1)
        status, body = await upload(base_headers, big, "big.wav")
        self.r.add("audio >50MB -> 400", status == 400, f"status={status} code={body.get('code') if body else None}")

        # restore stage hello
        await self.stage.ws.send_json({"type": "hello", "data": {"sessionid": old_sid, "conn": "connected"}})

    async def test_stage_ws(self):
        print("\n── 舞台 WS / 接管 / 断线 / 异常帧 ──", flush=True)
        # takeover: use raw clients so the close frame is observed deterministically.
        if self.stage:
            await self.stage.close()
            await asyncio.sleep(0.2)
        raw1 = await self.session.ws_connect(
            f"ws://{BASE_HOST}:{PORT}/api/show/ws?role=stage&page=audit-stage-1", timeout=5,
            headers={"X-Kunyu-Stage": "1"})
        await raw1.receive_json(timeout=5)
        await raw1.send_json({"type": "hello", "data": {"sessionid": SID, "conn": "connected"}})
        raw2 = await self.session.ws_connect(
            f"ws://{BASE_HOST}:{PORT}/api/show/ws?role=stage&page=audit-stage-2", timeout=5,
            headers={"X-Kunyu-Stage": "1"})
        await raw2.receive_json(timeout=5)
        await raw2.send_json({"type": "hello", "data": {"sessionid": SID, "conn": "connected"}})
        msg = await raw1.receive(timeout=5)
        code = msg.data if isinstance(msg.data, int) else raw1.close_code
        await asyncio.sleep(0.2)
        st = await self.state()
        self.r.add("第二舞台接管：state.page 更新为第二页",
                   st["stage"]["page"] == "audit-stage-2",
                   f"page={st['stage']['page']}")
        self.r.add("旧舞台收到 4009 关闭", code == 4009,
                   f"msg-type={msg.type} code={code} extra={getattr(msg, 'extra', None)}")
        await raw2.close()
        await raw1.close()

        # pending command during takeover: use a no-ack stage then take over
        slow = FakeDeliverStage(sid=SID, ack="none", page="slow-stage")
        await slow.connect(self.session)
        self.stage = slow
        task = asyncio.create_task(self.command("display_set", {"bigscreen": True},
                                                cid=self.new_cid()))
        await asyncio.sleep(0.3)
        fast = FakeDeliverStage(sid=SID, ack="ok", page="fast-stage")
        await fast.connect(self.session)
        self.stage = fast
        status, body, _, _ = await task
        self.r.add("接管时在途命令 ack 失败但控制面接受",
                   status == 200 and body["data"]["ack"]["acked"] is False
                   and body["data"]["degraded"] is True,
                   f"status={status} ack={body.get('data', {}).get('ack') if body else None}")

        # ack timeout
        slow = FakeDeliverStage(sid=SID, ack="none", page="none-ack")
        await slow.connect(self.session)
        self.stage = slow
        started = time.perf_counter()
        status, body, _, _ = await self.mutate("display_set", {"bigscreen": True})
        elapsed = time.perf_counter() - started
        self.r.add("舞台 2 秒不 ack：degraded + delivered + 超时错误",
                   status == 200 and body["data"]["ack"]["acked"] is False
                   and body["data"]["ack"]["delivered"] is True
                   and "2 秒" in str(body["data"]["ack"].get("error"))
                   and 1.7 <= elapsed <= 3.0,
                   f"status={status} elapsed={elapsed:.2f}s ack={body.get('data', {}).get('ack') if body else None}")

        # ack error
        err = FakeDeliverStage(sid=SID, ack="error", page="err-stage")
        await err.connect(self.session)
        self.stage = err
        status, body, _, _ = await self.mutate("display_set", {"bigscreen": False})
        self.r.add("舞台 ack ok=false -> acked/true + degraded + error",
                   status == 200 and body["data"]["ack"]["acked"] is True
                   and body["data"]["degraded"] is True
                   and "fake stage failure" in str(body["data"]["ack"].get("error")),
                   f"ack={body.get('data', {}).get('ack') if body else None}")

        # ack weird effect_ms/result
        weird = FakeDeliverStage(sid=SID, ack="weird", page="weird-stage")
        await weird.connect(self.session)
        self.stage = weird
        status, body, _, _ = await self.mutate("display_set", {"bigscreen": True})
        self.r.add("舞台 ack effect_ms 非数字 -> 本地耗时兜底、result 非 dict 忽略",
                   status == 200 and isinstance(body["data"]["ack"]["effect_ms"], int)
                   and "stage_result" not in body["data"],
                   f"ack={body.get('data', {}).get('ack') if body else None}")

        # malformed WS payloads ignored
        for raw in ("not-json", "[1,2]", '{"type": 123}', '{"type": "unknown", "data": {}}',
                    json.dumps({"type": "caption", "data": "string"})):
            await self.stage.ws.send_str(raw)
        await asyncio.sleep(0.2)
        st = await self.state()
        self.r.add("非法/未知 WS 消息被忽略且连接存活",
                   not self.stage.ws.closed and st["revision"] >= 1,
                   f"closed={self.stage.ws.closed} rev={st['revision']}")

        # status sanitization: NaN/huge/negative/sessionid invalid
        await self.stage.ws.send_str(json.dumps({"type": "status", "data": {
            "sessionid": "../bad session", "conn": "connected",
            "video": {"width": 99999, "height": -5, "frames": -1, "dropped": 99999999,
                      "last_frame_age_ms": 99999999, "stalled": True},
            "applied_revision": -3, "nested": {"a": {"b": {"c": 1}}},
        }}))
        await asyncio.sleep(0.1)
        st = await self.state()
        av = st["avatar"]
        self.r.add("status 数值越界钳制 + 非法 sessionid 丢弃",
                   av["video"]["width"] == 8192 and av["video"]["height"] == 0
                   and av["video"]["frames"] == 0 and av["video"]["last_frame_age_ms"] == 600000
                   and st["stage"]["applied_revision"] == 0,
                   f"video={av['video']} applied={st['stage']['applied_revision']}")

        # frame ingest
        good = base64.b64encode(jpeg_bytes()).decode()
        await self.stage.ws.send_str(json.dumps({"type": "frame", "data": {
            "jpeg": good, "w": 1920, "h": 1080, "ts": int(time.time() * 1000)}}))
        await asyncio.sleep(0.1)
        status, _, headers, body = await self.get("/api/show/frame")
        self.r.add("合法 JPEG 帧 -> /api/show/frame 200",
                   status == 200 and body.startswith(b"\xff\xd8")
                   and headers.get("X-Frame-Width") == "1920"
                   and headers.get("X-Frame-Height") == "1080",
                   f"status={status} bytes={len(body)} w={headers.get('X-Frame-Width')}")
        bad_frames = [
            {"jpeg": "not-base64!!", "w": 1, "h": 1},
            {"jpeg": base64.b64encode(b"not-a-jpeg").decode(), "w": 1, "h": 1},
            {"jpeg": base64.b64encode(b"\xff\xd8" + b"\0" * (512 * 1024 + 10)).decode(), "w": 1, "h": 1},
            {"jpeg": "", "w": 1, "h": 1},
        ]
        for idx, frame in enumerate(bad_frames):
            await self.stage.ws.send_str(json.dumps({"type": "frame", "data": frame}))
        await asyncio.sleep(0.1)
        status, _, headers, _ = await self.get("/api/show/frame")
        self.r.add("非法/超大/空帧被拒绝，旧帧保留",
                   status == 200 and headers.get("X-Frame-Width") == "1920",
                   f"status={status} w={headers.get('X-Frame-Width')}")
        # A valid JPEG with out-of-range dimensions is still accepted (blob is
        # valid) but w/h are sanitized to 0 rather than trusted.
        await self.stage.ws.send_str(json.dumps({"type": "frame", "data": {
            "jpeg": good, "w": -1, "h": 99999}}))
        await asyncio.sleep(0.1)
        status, _, headers, _ = await self.get("/api/show/frame")
        self.r.add("合法 JPEG + 越界尺寸 -> w/h 归零",
                   status == 200 and headers.get("X-Frame-Width") == "0"
                   and headers.get("X-Frame-Height") == "0",
                   f"status={status} w={headers.get('X-Frame-Width')} h={headers.get('X-Frame-Height')}")

        # caption flood -> bounded
        for i in range(200):
            await self.stage.ws.send_str(json.dumps({"type": "caption", "data": {
                "text": f"字幕-{i}", "speaker": "审计", "final": True}}))
        await asyncio.sleep(0.3)
        st = await self.state()
        self.r.add("200 条字幕洪峰 -> recent 上限 40",
                   len(st["captions"]["recent"]) == 40,
                   f"recent={len(st['captions']['recent'])}")

        # oversized WS message -> closed 1009-ish
        raw_ws = await self.session.ws_connect(
            f"ws://{BASE_HOST}:{PORT}/api/show/ws?role=stage&page=oversize", timeout=5,
            headers={"X-Kunyu-Stage": "1"})
        await raw_ws.receive_json(timeout=5)
        await raw_ws.send_str("x" * (1536 * 1024 + 10))
        msg = await raw_ws.receive(timeout=5)
        self.r.add("WS 超过 1.5MB 消息 -> 连接被关闭",
                   msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED,
                                aiohttp.WSMsgType.ERROR),
                   f"type={msg.type} close={raw_ws.close_code}")
        await raw_ws.close()

        # role wrong
        raw2 = await self.session.ws_connect(
            f"ws://{BASE_HOST}:{PORT}/api/show/ws?role=director", timeout=5)
        first_msg = await raw2.receive_json(timeout=5)
        msg = await raw2.receive(timeout=5)
        self.r.add("role!=stage -> 先发 error 再 4400",
                   first_msg.get("type") == "error" and msg.type == aiohttp.WSMsgType.CLOSE
                   and raw2.close_code == 4400,
                   f"first={first_msg} close={raw2.close_code}")
        await raw2.close()

        # reconnect + close -> offline; hello full state
        await self.stage.close()
        await asyncio.sleep(0.3)
        st = await self.state()
        self.r.add("舞台关闭 -> online=false", st["stage"]["online"] is False,
                   f"online={st['stage']['online']}")
        re = FakeDeliverStage(sid=SID, ack="ok", page="reconnected")
        await re.connect(self.session)
        self.stage = re
        await asyncio.sleep(0.3)
        st = await self.state()
        self.r.add("舞台重连 -> online=true + hello 携带全量 state",
                   st["stage"]["online"] is True and st["stage"]["page"] == "reconnected",
                   f"online={st['stage']['online']} page={st['stage']['page']}")

        # monitor audio
        monitors = []
        for i in range(2):
            m = await self.session.ws_connect(
                f"ws://{BASE_HOST}:{PORT}/api/show/monitor", timeout=5)
            monitors.append(m)
        await asyncio.sleep(0.2)
        st = await self.state()
        self.r.add("两个监看 WS -> monitor_active=true", st["stage"]["monitor_active"] is True,
                   f"monitor_active={st['stage']['monitor_active']}")
        await self.stage.ws.send_json({"type": "audio", "data": {"pcm": "AAAA", "seq": 1}})
        got = 0
        for m in monitors:
            try:
                msg = await m.receive_json(timeout=2)
                if msg.get("type") == "audio" and msg.get("data", {}).get("seq") == 1:
                    got += 1
            except Exception:
                pass
        self.r.add("舞台 PCM 广播到两个监看端", got == 2, f"got={got}")
        await monitors[0].close()
        await asyncio.sleep(0.2)
        st = await self.state()
        self.r.add("关闭一个监看仍 active", st["stage"]["monitor_active"] is True,
                   f"monitor_active={st['stage']['monitor_active']}")
        await monitors[1].close()
        await asyncio.sleep(0.3)
        st = await self.state()
        self.r.add("关闭全部监看 -> monitor_active=false", st["stage"]["monitor_active"] is False,
                   f"monitor_active={st['stage']['monitor_active']}")

    async def test_auth(self):
        print("\n── token 鉴权 ──", flush=True)
        os.environ["KUNYU_CONTROL_TOKEN"] = "audit-secret-token"
        try:
            status, body, _, _ = await self.post("/api/show/command", {
                "command_id": self.new_cid(), "action": "captions_set",
                "args": {"visible": True}, "expected_revision": await self.revision(),
                "lease_id": self.lease_id})
            self.r.add("有 token 时无 header 写命令 -> 401", status == 401, f"status={status}")
            status, body, _, _ = await self.post("/api/show/command", {
                "command_id": self.new_cid(), "action": "captions_set",
                "args": {"visible": True}, "expected_revision": await self.revision(),
                "lease_id": self.lease_id}, headers={"X-Control-Token": "wrong"})
            self.r.add("错误 token -> 401", status == 401, f"status={status}")
            status, body, _, _ = await self.post("/api/show/command", {
                "command_id": self.new_cid(), "action": "captions_set",
                "args": {"visible": True}, "expected_revision": await self.revision(),
                "lease_id": self.lease_id}, headers={"X-Control-Token": "audit-secret-token"})
            self.r.add("正确 token -> 200", status == 200, f"status={status}")
            # GET state remains open (by design)
            status, _, _, _ = await self.get("/api/show/state")
            self.r.add("GET state 不受 token 限制（只读）", status == 200, f"status={status}")
            # stage ws token
            ws = await self.session.ws_connect(
                f"ws://{BASE_HOST}:{PORT}/api/show/ws?role=stage&page=no-token", timeout=5,
                headers={"X-Kunyu-Stage": "1"})
            first = await ws.receive_json(timeout=5)
            msg = await ws.receive(timeout=5)
            self.r.add("舞台 WS 无 token -> error + 4401",
                       first.get("type") == "error" and ws.close_code == 4401,
                       f"first={first} close={ws.close_code}")
            await ws.close()
            ws2 = await self.session.ws_connect(
                f"ws://{BASE_HOST}:{PORT}/api/show/monitor", timeout=5)
            first = await ws2.receive_json(timeout=5)
            msg = await ws2.receive(timeout=5)
            code = msg.data if isinstance(msg.data, int) else ws2.close_code
            self.r.add("监看 WS 无 token -> error + 4401",
                       first.get("type") == "error" and code == 4401,
                       f"first={first} close={code}")
            await ws2.close()
        finally:
            os.environ.pop("KUNYU_CONTROL_TOKEN", None)

    async def test_concurrency(self):
        print("\n── 并发 / 幂等 / 延迟 ──", flush=True)
        # duplicate same command id, 10 parallel
        rev = await self.revision()
        cid = self.new_cid()
        async def one_dup():
            return await self.post("/api/show/command", {
                "command_id": cid, "action": "captions_set", "args": {"visible": True},
                "expected_revision": rev, "lease_id": self.lease_id, "actor": "dup"})
        results = await asyncio.gather(*[one_dup() for _ in range(10)])
        ok = all(r[0] == 200 for r in results)
        dup_true = sum(1 for r in results if r[1] and r[1]["data"].get("duplicate") is True)
        rev_after = await self.revision()
        self.r.add("10 并发同 command_id：全部 200、仅 1 次执行、revision+1",
                   ok and dup_true == 9 and rev_after == rev + 1,
                   f"statuses={[r[0] for r in results]} dup_true={dup_true} rev={rev}->{rev_after}")

        # 20 distinct parallel with same stale expected revision: exactly 1 success
        rev = await self.revision()
        async def one_race(i):
            return await self.post("/api/show/command", {
                "command_id": self.new_cid(), "action": "captions_set",
                "args": {"mode": "all" if i % 2 else "off"},
                "expected_revision": rev, "lease_id": self.lease_id, "actor": "race"})
        race = await asyncio.gather(*[one_race(i) for i in range(20)])
        successes = sum(1 for r in race if r[0] == 200)
        conflicts = sum(1 for r in race if r[0] == 409)
        rev_after = await self.revision()
        self.r.add("20 并发同 revision：1 成功 / 19 conflict / revision+1",
                   successes == 1 and conflicts == 19 and rev_after == rev + 1,
                   f"ok={successes} conflict={conflicts} rev={rev}->{rev_after}")

        # 10 parallel lease_acquire after release: exactly 1 success
        await self.release()
        async def one_lease(i):
            return await self.command("lease_acquire", {"ttl_sec": 300}, expected=None,
                                      lease=None, actor=f"lease-race-{i}", cid=self.new_cid())
        lr = await asyncio.gather(*[one_lease(i) for i in range(10)])
        okn = sum(1 for r in lr if r[0] == 200)
        heldn = sum(1 for r in lr if r[0] == 409 and (r[1] or {}).get("code") == "lease_held")
        for r in lr:
            if r[0] == 200:
                self.lease_id = r[1]["data"].get("lease_id")
        self.r.add("10 并发 lease_acquire：1 成功 / 9 lease_held",
                   okn == 1 and heldn == 9, f"ok={okn} held={heldn}")

        # 100 sequential commands latency
        lat = []
        for i in range(100):
            rev = await self.revision()
            t0 = time.perf_counter()
            status, body, _, _ = await self.command(
                "captions_set", {"visible": bool(i % 2)}, expected=rev, cid=self.new_cid())
            lat.append((time.perf_counter() - t0) * 1000)
            if status != 200:
                self.r.reject("100 命令延迟", f"第 {i} 条失败 status={status}")
                return
        lat_sorted = sorted(lat)
        p50 = statistics.median(lat)
        p95 = lat_sorted[int(round(0.95 * (len(lat) - 1)))]
        self.r.add("100 条顺序写命令 p95 < 250ms",
                   p95 < 250, f"p50={p50:.1f}ms p95={p95:.1f}ms max={max(lat):.1f}ms",
                   {"p50_ms": round(p50, 2), "p95_ms": round(p95, 2), "max_ms": round(max(lat), 2)})

    async def test_persistence_and_audit(self):
        print("\n── 持久化 / 审计 / 损坏恢复 ──", flush=True)
        # current state persisted
        st = await self.state()
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.r.add("state.json 已写入且 revision/program 一致",
                   raw.get("revision") == st["revision"]
                   and raw.get("program", {}).get("scene") == st["program"]["scene"],
                   f"file_rev={raw.get('revision')} api_rev={st['revision']} scene={raw.get('program', {}).get('scene')}")
        self.r.add("state.json 不含租约字段", "lease" not in raw, str(list(raw)))

        # restore via new ShowState
        restored = ShowState(state_path=str(self.state_path), audit_path="")
        rs = restored.snapshot()
        self.r.add("新 ShowState 恢复 revision/program/preview/captions",
                   rs["revision"] == st["revision"]
                   and rs["program"]["scene"] == st["program"]["scene"]
                   and rs["preview"]["scene"] == st["preview"]["scene"]
                   and rs["captions"]["mode"] == st["captions"]["mode"],
                   f"rev={rs['revision']} scene={rs['program']['scene']}")
        self.r.add("重启后 lease 清空、avatar.desired=disconnected",
                   rs["lease"] is None and rs["avatar"]["desired"] == "disconnected",
                   f"lease={rs['lease']} desired={rs['avatar']['desired']}")

        # corrupt state files
        corrupt_dir = Path("/tmp/kunyu-playback-corrupt")
        corrupt_dir.mkdir(parents=True, exist_ok=True)
        for name, content in (("truncated.json", '{"revision": 12, "program": {'),
                              ("array.json", "[1,2,3]"),
                              ("empty.json", ""),
                              ("badtypes.json", '{"revision": -5, "program": {"scene": "evil", "data": {"text": {"x": 1}}, "prev": [{"scene": "evil"}]}, "captions": {"visible": "yes", "mode": "bogus"}}')):
            path = corrupt_dir / name
            path.write_text(content, encoding="utf-8")
            obj = ShowState(state_path=str(path), audit_path="")
            snap = obj.snapshot()
            self.r.add(f"损坏 state {name} -> 默认值不崩溃",
                       snap["revision"] == 0 and snap["program"]["scene"] == "avatar_live",
                       f"rev={snap['revision']} scene={snap['program']['scene']}")

        # unwritable state path: commands still succeed
        bad = ShowState(state_path="/proc/kunyu-show-state.json", audit_path="")
        async def lease_only():
            return await bad.execute({"command_id": "persist-fail", "action": "lease_acquire",
                                      "actor": "x", "args": {"ttl_sec": 10}})
        out = await lease_only()
        self.r.add("state 写入失败时控制面仍工作（只告警）",
                   isinstance(out, dict) and out.get("lease_id"),
                   f"lease={out.get('lease_id') if isinstance(out, dict) else None}")

        # audit file sanity
        items = await asyncio.to_thread(lambda: [json.loads(line) for line in
                                                 self.audit_path.read_text(encoding="utf-8").splitlines()
                                                 if line.strip()])
        status, payload, _, _ = await self.get("/api/show/audit?limit=5")
        api_items = payload["data"]["items"] if status == 200 else []
        self.r.add("audit.jsonl 可解析且 API 返回最近记录",
                   len(items) > 10 and len(api_items) > 0
                   and api_items[0].get("command_id") is not None,
                   f"lines={len(items)} api={len(api_items)}")
        keys = {"ts", "revision", "command_id", "actor", "action", "args", "status"}
        self.r.add("审计记录字段完整", keys <= set(items[0]), str(sorted(set(items[0]))))
        dupes = [i for i in items if i.get("duplicate")]
        self.r.add("重复命令写入 duplicate=true 审计", len(dupes) >= 9, f"dupes={len(dupes)}")

    async def run(self):
        await self.start()
        try:
            await self.test_http_basics()
            await self.test_command_validation()
            await self.test_lease_lifecycle()
            await self.test_scene_commands()
            await self.test_panic_and_toggles()
            await self.test_effect_actions()
            await self.test_stage_ws()
            await self.test_auth()
            await self.test_concurrency()
            await self.test_persistence_and_audit()
        finally:
            await self.stop()


def write_artifacts(results: Results, gate_id: str, extra: Dict[str, Any]) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = results.summary()
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    doc = {
        "gate": gate_id,
        "kind": "playback-show-state-extreme",
        "started_at": stamp,
        "finished_at": stamp,
        "summary": summary,
        "checks": results.checks,
        "extra": extra,
    }
    json_path = OUT_DIR / f"{gate_id}.json"
    json_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"# {gate_id} — 播控状态机极限测试",
        "",
        f"> 时间：{stamp} ｜ PASS {summary['PASS']} ｜ FAIL {summary['FAIL']} ｜ SKIP {summary['SKIP']}",
        "> 隔离实例 127.0.0.1:18052；不触碰 8010 现网与 NPU 后端。",
        "",
        "| 检查 | 结果 | 证据 |",
        "|---|---|---|",
    ]
    for c in results.checks:
        detail = c["detail"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {c['name']} | **{c['status']}** | {detail} |")
    md_path = OUT_DIR / f"{gate_id}.GATE.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nJSON: {json_path}\nGATE.md: {md_path}")
    return json_path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", default="PLAYBACK-STATE-" + time.strftime("%Y%m%d-%H%M%S"))
    args = ap.parse_args()
    results = Results()
    harness = Harness(results)
    try:
        asyncio.run(harness.run())
    except Exception as exc:
        import traceback
        traceback.print_exc()
        results.reject("harness crash", f"{type(exc).__name__}: {exc}")
    write_artifacts(results, args.id, {"port": PORT})
    summary = results.summary()
    print(f"\nGATE {args.id}: FAIL={summary['FAIL']} PASS={summary['PASS']} SKIP={summary['SKIP']}")
    return 0 if summary["FAIL"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
