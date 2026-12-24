"""Issue #910: control WS race, slow-client broadcast blocks, bounded audio upload,
cancelled-ack audit/remember, audit scan cap/off-loop, safety_hold bypass and voice
cross-meeting leakage."""
import asyncio
import base64
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import control_routes as control_module
from server import show_routes as show_module
from server import show_state as show_state_module
from server.control_routes import CONTROL_HUB, StageHub, setup_control_routes
from server.session_manager import session_manager
from server.show_routes import SHOW_STAGE, SHOW_STATE, StageBridge, setup_show_routes
from server.show_state import ShowCommandError, ShowState

STAGE_WS_HEADERS = {"X-Kunyu-Stage": "1"}


class FakeAvatar:
    def __init__(self, avatar_id="a36"):
        self.opt = SimpleNamespace(avatar_id=avatar_id, REF_FILE="zh_meet_m01")
        self.audio = []
        self.messages = []
        self.flushed = 0
        self.recording = False

    def capture_audio_context(self):
        return {"kind": "manual"}

    def put_audio_file(self, raw, datainfo=None):
        self.audio.append((raw, datainfo or {}))

    def put_msg_txt(self, text, datainfo=None):
        self.messages.append((text, datainfo or {}))

    def flush_talk(self):
        self.flushed += 1

    def is_speaking(self):
        return False


def _multipart(payload, *, boundary="----kunyu910", field="file",
               filename="clip.wav"):
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
        "Content-Type: audio/wav\r\n\r\n"
    ).encode("ascii")
    tail = f"\r\n--{boundary}--\r\n".encode("ascii")
    return head + payload + tail, {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }


# ─── #1 control_ws / StageHub.dispatch ─────────────────────────────────
class ControlWsGuardTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = web.Application()
        setup_control_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.host_patch = patch(
            "server.control_routes._host_snapshot",
            return_value={"running": False, "state": "idle"},
        )
        self.host_patch.start()

    async def asyncTearDown(self):
        self.host_patch.stop()
        await self.client.close()

    async def _stage(self):
        ws = await self.client.ws_connect("/api/control/ws?role=stage",
                                          headers={"X-Kunyu-Stage": "1"})
        hello = await ws.receive_json()
        self.assertEqual(hello["type"], "hello")
        await ws.send_json({"type": "hello", "data": {
            "page": "index.html", "sessionid": "sid-live", "conn": "connected",
        }})
        registered = await ws.receive_json()
        self.assertEqual(registered["type"], "registered")
        return ws

    async def test_unregistered_socket_cannot_mutate_stage_or_resolve_ack(self):
        primary = await self._stage()
        hub: StageHub = self.app[CONTROL_HUB]
        standby = await self.client.ws_connect("/api/control/ws?role=stage",
                                               headers={"X-Kunyu-Stage": "1"})
        hello = await standby.receive_json()
        self.assertEqual(hello["type"], "hello")
        # No hello = not the registered stage, but the post-hello branches must
        # still reject its status/caption/frame/ack messages.
        jpeg = b"\xff\xd8" + b"spoof" * 20
        await standby.send_json({"type": "status", "data": {
            "conn": "idle", "sessionid": "sid-attacker", "recording": True,
        }})
        await standby.send_json({"type": "caption", "data": {
            "speaker": "伪造", "text": "伪造字幕", "t": 12345,
        }})
        await standby.send_json({"type": "frame", "data": {
            "jpeg": base64.b64encode(jpeg).decode("ascii"), "w": 64, "h": 64,
        }})
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        hub.pending["forged-cid"] = fut
        await standby.send_json({"type": "ack", "id": "forged-cid",
                                 "ok": True, "result": {"forged": True}})
        await asyncio.sleep(0.05)
        try:
            self.assertFalse(fut.done(), "foreign socket resolved a stage command ack")
            self.assertIn("forged-cid", hub.pending)
            self.assertEqual(hub.stage.get("sessionid"), "sid-live")
            self.assertEqual(hub.stage.get("conn"), "connected")
            self.assertEqual(hub.captions, [])
            self.assertIsNone(hub.frame_bytes)
        finally:
            hub.pending.pop("forged-cid", None)
            await standby.close()
            await primary.close()

    async def test_dispatch_waits_for_lock_and_uses_local_socket(self):
        hub = StageHub()

        class Sock:
            def __init__(self, name, ack):
                self.name = name
                self.ack = ack
                self.closed = False
                self.sent = []

            async def send_json(self, payload):
                self.sent.append(payload)
                if self.ack:
                    await hub.resolve_ack({
                        "type": "ack", "id": payload["id"], "ok": True,
                        "result": {"socket": self.name},
                    })

        old, new = Sock("old", ack=False), Sock("new", ack=True)
        hub.stage_ws = old
        hub.last_seen_mono = hub._now()
        handed_off = False
        with patch.object(control_module, "COMMAND_TIMEOUT_SEC", 0.2):
            await hub.lock.acquire()
            task = asyncio.create_task(hub.dispatch("ping", {}))
            try:
                await asyncio.sleep(0.05)
                self.assertEqual(old.sent, [],
                                 "dispatch bypassed StageHub.lock while stage changed")
                hub.stage_ws = new
                handed_off = True
            finally:
                hub.lock.release()
                if handed_off:
                    result = await asyncio.wait_for(task, 1)
                else:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
        self.assertEqual(result, {"socket": "new"})
        self.assertEqual(old.sent, [])


# ─── #2 slow monitor / viewer cannot block the primary ─────────────────
class SlowClientBridgeTest(unittest.IsolatedAsyncioTestCase):
    class SlowClient:
        def __init__(self):
            self.closed = False
            self.started = asyncio.Event()

        async def send_json(self, payload):
            self.started.set()
            await asyncio.Event().wait()

    class FastClient:
        def __init__(self):
            self.closed = False
            self.messages = []

        async def send_json(self, payload):
            self.messages.append(payload)

    async def test_slow_monitor_is_dropped_without_blocking_audio_forward(self):
        state = ShowState("", "")
        state.set_monitor_active(True)
        bridge = StageBridge(state)
        slow, fast = self.SlowClient(), self.FastClient()
        bridge.monitors.update({slow, fast})
        with patch.object(show_module, "BROADCAST_SEND_TIMEOUT_SEC", 0.05,
                          create=True):
            await asyncio.wait_for(
                bridge.broadcast_audio({"seq": 7, "pcm": "AAAA"}), 0.5)
        self.assertEqual([m["data"]["seq"] for m in fast.messages], [7])
        self.assertNotIn(slow, bridge.monitors)
        self.assertIn(fast, bridge.monitors)
        self.assertTrue(state.snapshot()["stage"]["monitor_active"])

    async def test_slow_viewer_cannot_block_panic_state_push(self):
        state = ShowState("", "")
        bridge = StageBridge(state)

        class Stage:
            closed = False

            def __init__(self):
                self.messages = []

            async def send_json(self, payload):
                self.messages.append(payload)

        stage, slow, fast = Stage(), self.SlowClient(), self.FastClient()
        bridge.stage_ws = stage
        bridge.viewers.update({slow, fast})
        bridge.viewer_visible[slow] = True
        bridge.viewer_visible[fast] = True
        with patch.object(show_module, "BROADCAST_SEND_TIMEOUT_SEC", 0.05,
                          create=True):
            await asyncio.wait_for(bridge.push_state(), 0.5)
        self.assertEqual(stage.messages[-1]["type"], "state")
        self.assertEqual(fast.messages[-1]["type"], "state")
        self.assertNotIn(slow, bridge.viewers)
        self.assertNotIn(slow, bridge.viewer_visible)


# ─── #3 bounded multipart upload + preflight ───────────────────────────
class ShowAudioUploadTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self._tmp.name)
        self.app = web.Application()
        self.state = setup_show_routes(
            self.app,
            state_path=str(self.tmpdir / "state.json"),
            audit_path=str(self.tmpdir / "audit.jsonl"),
        )
        self.bridge: StageBridge = self.app[SHOW_STAGE]
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.sessions = []
        self.avatar = self.add_avatar("sid-a")
        self.state.update_stage_hello({"sessionid": "sid-a", "conn": "connected"})
        lease = await self.state.execute({
            "command_id": "lease-910", "action": "lease_acquire",
            "actor": "director", "args": {"ttl_sec": 30},
        })
        self.lease = lease["lease_id"]

    async def asyncTearDown(self):
        for sid in self.sessions:
            session_manager.sessions.pop(sid, None)
        await self.client.close()
        self._tmp.cleanup()

    def add_avatar(self, sid):
        avatar = FakeAvatar()
        session_manager.sessions[sid] = avatar
        self.sessions.append(sid)
        return avatar

    def headers(self, *, revision=0, lease=None, cid=None):
        return {
            "X-Show-Lease": self.lease if lease is None else lease,
            "X-Show-Revision": str(revision),
            "X-Show-Actor": "director",
            "X-Show-Command-Id": cid or ("audio-" + uuid.uuid4().hex[:16]),
        }

    async def test_preflight_rejects_before_multipart_unpack(self):
        malformed, ctype = _multipart(b"ignored")
        bad_body = b"this is not multipart data"
        bad_headers = {**ctype, "Content-Length": str(len(bad_body))}
        # invalid lease
        resp = await self.client.post(
            "/api/show/audio", data=bad_body,
            headers={**self.headers(), **bad_headers, "X-Show-Lease": "wrong"})
        self.assertEqual(resp.status, 403, await resp.text())
        # stale revision
        resp = await self.client.post(
            "/api/show/audio", data=bad_body,
            headers={**self.headers(revision=1), **bad_headers})
        self.assertEqual(resp.status, 409, await resp.text())
        # no target session (lease/revision valid): must fail before unpacking
        self.state.update_stage_hello({"sessionid": None, "conn": "idle"})
        resp = await self.client.post(
            "/api/show/audio", data=bad_body,
            headers={**self.headers(), **bad_headers})
        self.assertEqual(resp.status, 409, await resp.text())
        body = await resp.json()
        self.assertEqual(body.get("code"), "unavailable")

    async def test_upload_limit_413_boundary_and_idempotent_once(self):
        raw = b"0123456789abc"  # 13 bytes
        body, ctype = _multipart(raw)
        with patch.object(show_module, "MAX_AUDIO_BYTES", 12):
            resp = await self.client.post(
                "/api/show/audio", data=body,
                headers={**self.headers(), **ctype})
            self.assertEqual(resp.status, 413, await resp.text())
            body12, ctype12 = _multipart(raw[:12])
            cid = "audio-dup-910"
            resp = await self.client.post(
                "/api/show/audio", data=body12,
                headers={**self.headers(cid=cid), **ctype12})
            payload = await resp.json()
            self.assertEqual(resp.status, 200, payload)
            self.assertEqual(payload["data"]["bytes"], 12)
            self.assertEqual(len(self.avatar.audio), 1)
            self.assertEqual(self.avatar.audio[0][0], raw[:12])
            resp = await self.client.post(
                "/api/show/audio", data=body12,
                headers={**self.headers(cid=cid), **ctype12})
            replay = await resp.json()
            self.assertEqual(resp.status, 200, replay)
            self.assertTrue(replay["data"]["duplicate"])
            self.assertEqual(len(self.avatar.audio), 1)

    async def test_target_switch_during_upload_does_not_misdeliver(self):
        other = self.add_avatar("sid-b")
        entered, release = asyncio.Event(), asyncio.Event()
        raw, ctype = _multipart(b"RIFF-mid-upload")
        # Split after the multipart headers so the server has started the upload.
        header, tail = raw.split(b"\r\n\r\n", 1)
        header += b"\r\n\r\n"
        split = len(header) + 4
        first, rest = raw[:split], raw[split:]

        async def stream():
            entered.set()
            yield first
            await release.wait()
            yield rest

        task = asyncio.create_task(self.client.post(
            "/api/show/audio", data=stream(),
            headers={**self.headers(), **ctype}))
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.sleep(0.1)
        # Switch the stage session mid-upload without changing revision/lease.
        self.state.update_stage_hello({"sessionid": "sid-b", "conn": "connected"})
        release.set()
        resp = await asyncio.wait_for(task, 2)
        payload = await resp.text()
        self.assertEqual(resp.status, 409, payload)
        self.assertEqual(self.avatar.audio, [])
        self.assertEqual(other.audio, [])

    async def test_lease_or_revision_change_during_upload_rejected(self):
        entered, release = asyncio.Event(), asyncio.Event()
        raw, ctype = _multipart(b"RIFF-mid-upload")
        header, tail = raw.split(b"\r\n\r\n", 1)
        header += b"\r\n\r\n"
        split = len(header) + 4
        first, rest = raw[:split], raw[split:]

        async def stream():
            entered.set()
            yield first
            await release.wait()
            yield rest

        task = asyncio.create_task(self.client.post(
            "/api/show/audio", data=stream(),
            headers={**self.headers(), **ctype}))
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.sleep(0.1)
        # Another command commits while the audio body is still arriving.
        await self.state.execute({
            "command_id": "bump-910", "action": "preview_set", "actor": "other",
            "args": {"scene": "qa_card", "data": {"question": "q"}},
            "expected_revision": 0, "lease_id": self.lease,
        })
        release.set()
        resp = await asyncio.wait_for(task, 2)
        self.assertEqual(resp.status, 409, await resp.text())
        self.assertEqual(self.avatar.audio, [])


class ControlAudioUploadTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = web.Application()
        setup_control_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.host_patch = patch(
            "server.control_routes._host_snapshot",
            return_value={"running": False, "state": "idle"},
        )
        self.host_patch.start()
        self.hub: StageHub = self.app[CONTROL_HUB]
        self.hub.stage = {"page": "index.html", "sessionid": "sid-a", "conn": "connected"}
        self.avatar = FakeAvatar()
        session_manager.sessions["sid-a"] = self.avatar
        self.sessions = ["sid-a"]

    async def asyncTearDown(self):
        self.host_patch.stop()
        for sid in self.sessions:
            session_manager.sessions.pop(sid, None)
        await self.client.close()

    async def test_invalid_target_rejects_before_multipart_unpack(self):
        self.hub.stage["sessionid"] = None
        ctype = {"Content-Type": "multipart/form-data; boundary=bogus"}
        bad = b"not multipart data"
        resp = await self.client.post(
            "/api/control/audio", data=bad,
            headers={**ctype, "Content-Length": str(len(bad))})
        self.assertEqual(resp.status, 409, await resp.text())

    async def test_upload_limit_413_and_boundary_ok(self):
        raw = b"0123456789abc"
        body, ctype = _multipart(raw)
        with patch.object(control_module, "MAX_AUDIO_BYTES", 12, create=True):
            resp = await self.client.post(
                "/api/control/audio", data=body, headers=ctype)
            self.assertEqual(resp.status, 413, await resp.text())
            self.assertEqual(self.avatar.audio, [])
            body12, ctype12 = _multipart(raw[:12])
            resp = await self.client.post(
                "/api/control/audio", data=body12, headers=ctype12)
            self.assertEqual(resp.status, 200, await resp.text())
            self.assertEqual(len(self.avatar.audio), 1)
            self.assertEqual(self.avatar.audio[0][0], raw[:12])

    async def test_target_switch_during_upload_does_not_misdeliver(self):
        other = FakeAvatar()
        session_manager.sessions["sid-b"] = other
        self.sessions.append("sid-b")
        entered, release = asyncio.Event(), asyncio.Event()
        raw, ctype = _multipart(b"RIFF-mid-upload")
        header, _ = raw.split(b"\r\n\r\n", 1)
        header += b"\r\n\r\n"
        split = len(header) + 4
        first, rest = raw[:split], raw[split:]

        async def stream():
            entered.set()
            yield first
            await release.wait()
            yield rest

        task = asyncio.create_task(self.client.post(
            "/api/control/audio", data=stream(), headers=ctype))
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.sleep(0.1)
        self.hub.stage["sessionid"] = "sid-b"
        release.set()
        resp = await asyncio.wait_for(task, 2)
        self.assertEqual(resp.status, 409, await resp.text())
        self.assertEqual(self.avatar.audio, [])
        self.assertEqual(other.audio, [])


# ─── #4 CancelledError during ack still audits and remembers ───────────
class CancelledAckAuditTest(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_during_ack_audits_and_caches_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = Path(tmp) / "audit.jsonl"
            state = ShowState(state_path="", audit_path=str(audit))
            lease = (await state.execute({
                "command_id": "lease-1", "action": "lease_acquire",
                "actor": "director", "args": {"ttl_sec": 30},
            }))["lease_id"]
            entered, release = asyncio.Event(), asyncio.Event()

            class HangingAckDeliver:
                def online(self):
                    return True

                async def push_state(self, snapshot):
                    return True

                async def send_command(self, action, args, revision):
                    entered.set()
                    await release.wait()
                    return {"stage_online": True, "delivered": True,
                            "acked": True, "effect_ms": 1, "error": None}

            deliver = HangingAckDeliver()
            payload = {
                "command_id": "cancel-910", "action": "audio_set", "actor": "director",
                "args": {"muted": True}, "lease_id": lease,
                "expected_revision": 0,
            }
            task = asyncio.create_task(state.execute(payload, deliver=deliver))
            await asyncio.wait_for(entered.wait(), 1)
            self.assertEqual(state.snapshot()["revision"], 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            records = [r for r in state.audit_items(limit=50)
                       if r.get("action") == "audio_set"
                       and r.get("command_id") == "cancel-910"]
            self.assertEqual(len(records), 1, state.audit_items())
            self.assertTrue(records[0].get("cancelled_during_ack"), records[0])
            # Same command id retried: must replay the committed result, not run twice.
            replay = await state.execute(payload, deliver=deliver)
            self.assertTrue(replay["duplicate"])
            self.assertEqual(state.snapshot()["revision"], 1)


# ─── #5 audit scan cap and off-loop query ──────────────────────────────
class AuditScanCapTest(unittest.TestCase):
    def test_reverse_scan_stops_at_byte_cap_with_degraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = Path(tmp) / "audit.jsonl"
            rows = [{"ts": 1000 + i, "revision": i, "action": "lease_renew",
                     "actor": "tester", "command_id": "cmd-%04d" % i,
                     "status": "ok", "duplicate": False} for i in range(1000)]
            audit.write_text("\n".join(json.dumps(row) for row in rows) + "\n",
                             encoding="utf-8")
            state = ShowState(state_path="", audit_path=str(audit))
            with patch.object(show_state_module, "MAX_AUDIT_SCAN_BYTES", 512,
                              create=True):
                page = state.audit_page(limit=10, before=1001)
            self.assertEqual(page["items"], [])
            self.assertTrue(page.get("degraded"), page)
            self.assertIn("scan", page.get("degraded_reason", ""), page)


class ShowAuditRouteTest(unittest.IsolatedAsyncioTestCase):
    async def test_audit_get_runs_off_event_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = web.Application()
            state = setup_show_routes(
                app, state_path="", audit_path=str(Path(tmp) / "audit.jsonl"))
            client = TestClient(TestServer(app))
            await client.start_server()
            loop_ident = threading.get_ident()

            def audit_page(limit=100, before=None):
                return {"items": [], "worker": threading.get_ident(),
                        "limit": limit, "before": before}

            try:
                with patch.object(state, "audit_page", side_effect=audit_page):
                    resp = await client.get("/api/show/audit?limit=2&before=5")
                data = (await resp.json())["data"]
                self.assertEqual(data["limit"], 2)
                self.assertEqual(data["before"], 5)
                self.assertNotEqual(data["worker"], loop_ident,
                                    "audit_page still blocks the event loop thread")
            finally:
                await client.close()


# ─── #6 safety_hold bypass ─────────────────────────────────────────────
class SafetyHoldTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = ShowState(state_path="", audit_path="")
        self.lease = (await self.state.execute({
            "command_id": "lease-1", "action": "lease_acquire",
            "actor": "director", "args": {"ttl_sec": 30},
        }))["lease_id"]

    async def cmd(self, action, args=None, revision=None, expect_error=None):
        payload = {
            "command_id": uuid.uuid4().hex, "action": action, "actor": "director",
            "args": args or {}, "lease_id": self.lease,
            "expected_revision": (self.state.snapshot()["revision"]
                                  if revision is None else revision),
        }
        if expect_error is not None:
            with self.assertRaises(ShowCommandError) as caught:
                await self.state.execute(payload)
            self.assertEqual(caught.exception.status, expect_error[0])
            self.assertEqual(caught.exception.code, expect_error[1])
            return caught.exception
        return await self.state.execute(payload)

    async def test_audio_set_unmute_cannot_bypass_panic_hold(self):
        await self.cmd("panic", {"title": "直播暂停", "text": "请稍候"})
        snap = self.state.snapshot()
        self.assertTrue(snap["audio"]["muted"])
        # Omitting restore_stage_output must not bypass the safety hold.
        await self.cmd("audio_set", {"muted": False}, revision=snap["revision"],
                       expect_error=(409, "safety_hold"))
        await self.cmd("audio_set", {"muted": False, "restore_stage_output": True},
                       revision=snap["revision"], expect_error=(409, "safety_hold"))
        self.assertTrue(self.state.snapshot()["audio"]["muted"])
        await self.cmd("recover")
        result = await self.cmd("audio_set", {"muted": False})
        self.assertFalse(result["state"]["audio"]["muted"])

    async def test_graphic_take_rejected_during_panic_for_non_deck(self):
        await self.cmd("graphic_preview", {"text": "| a | b |\n| --- | --- |\n| 1 | 2 |"})
        await self.cmd("graphic_take")
        await self.cmd("panic", {"title": "直播暂停", "text": "请稍候"})
        await self.cmd("graphic_preview", {"text": "| 项目 | 状态 |\n| --- | --- |\n| x | y |"})
        snap = self.state.snapshot()
        self.assertEqual(snap["program"]["scene"], "holding")
        await self.cmd("graphic_take", revision=snap["revision"],
                       expect_error=(409, "unsafe_scene"))
        self.assertIsNone(self.state.snapshot()["graphic"]["program"])


# ─── #7 voice reset between meetings / restarts ────────────────────────
class VoiceResetTest(unittest.IsolatedAsyncioTestCase):
    async def test_reset_after_meeting_clears_voice_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            state = ShowState(state_path=str(path), audit_path="")
            state.set_host_voice("zh_xt_m_yunyang", "male")
            snap = state.snapshot()
            self.assertEqual(snap["display"]["voice"], "zh_xt_m_yunyang")
            self.assertEqual(snap["display"]["voice_theme"], "male")
            state._control_boundary_seen = True  # delayed watcher path
            before = snap["revision"]
            self.assertTrue(state.reset_after_meeting())
            after = state.snapshot()
            self.assertNotIn("voice", after["display"])
            self.assertNotIn("voice_theme", after["display"])
            self.assertEqual(after["voice"], "")
            self.assertEqual(after["voice_theme"], "female")
            self.assertGreater(after["revision"], before)
            # Idempotent once cleared.
            self.assertFalse(state.reset_after_meeting())
            restored = ShowState(state_path=str(path), audit_path="")
            self.assertNotIn("voice", restored.snapshot()["display"])
            self.assertEqual(restored.snapshot()["display"].get("voice"), None)


if __name__ == "__main__":
    unittest.main()
