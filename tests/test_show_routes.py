"""Show Control 路由集成测试：aiohttp TestServer + fake stage/avatar，不连外网。"""
import asyncio
import base64
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import warnings
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.session_manager import session_manager
from server.show_routes import (
    MeetingEndWatcher,
    SHOW_STAGE,
    SHOW_STATE,
    StageBridge,
    get_show_state,
    setup_show_routes,
)
from server.show_state import ShowState

# #428/#900：WS 非浏览器客户端必须显式声明身份；测试客户端不带 Origin。
STAGE_WS_HEADERS = {"X-Kunyu-Stage": "1"}


class MeetingEndWatcherTest(unittest.TestCase):
    """会议结束一次清理：进行中不动，收盘/换会才复位。"""

    def _brain(self, state):
        return SimpleNamespace(state=state)

    def test_live_to_closed_triggers_once(self):
        watcher = MeetingEndWatcher(("discussing", "closing"))
        brain = self._brain("discussing")
        self.assertFalse(watcher.observe(brain))
        brain.state = "closing"       # 收尾语还在播，不能清
        self.assertFalse(watcher.observe(brain))
        brain.state = "closed"
        self.assertTrue(watcher.observe(brain))
        self.assertFalse(watcher.observe(brain))  # 同一场只清一次

    def test_first_brain_is_not_an_end(self):
        watcher = MeetingEndWatcher(("discussing", "closing"))
        # 服务刚起来时 runner 里可能残留上一场已结束的 brain：没有观察到它
        # 播过，就不能把操作者刚推上屏的资料当成残留清掉。
        self.assertFalse(watcher.observe(self._brain("closed")))
        self.assertFalse(watcher.observe(None))

    def test_replacing_live_brain_counts_as_end(self):
        watcher = MeetingEndWatcher(("discussing", "closing"))
        self.assertFalse(watcher.observe(self._brain("discussing")))
        # 新会议直接换了 brain（没经过一次 closed 观察）：新会议不能继承
        # 上一场还在屏上的名牌/资料。
        next_brain = self._brain("discussing")
        self.assertTrue(watcher.observe(next_brain))
        self.assertFalse(watcher.observe(next_brain))


class FakeAvatar:
    def __init__(self, avatar_id="a36"):
        self.opt = SimpleNamespace(avatar_id=avatar_id, REF_FILE="zh_meet_f03")
        self.recording = False
        self.spoken = []
        self.flushed = 0
        self.audio = []

    def put_msg_txt(self, text, datainfo=None):
        self.spoken.append((text, datainfo or {}))

    def flush_talk(self):
        self.flushed += 1

    def is_speaking(self):
        return False

    def put_audio_file(self, raw, datainfo=None):
        self.audio.append((raw, datainfo or {}))

    def capture_audio_context(self):
        return {"kind": "manual"}


class _RecentPeer:
    """媒体接收端替身：证明“节目还在出画”，并可被接管逻辑关闭。"""

    def __init__(self):
        self.closed = False

    def recent_video_for(self, sid):
        return True

    async def close(self):
        self.closed = True


class ShowRoutesTest(unittest.IsolatedAsyncioTestCase):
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
        self.llm_calls = []
        with warnings.catch_warnings():
            # app["llm_response"] 是既有集成接口（字符串键），这里只抑制 aiohttp 提示
            warnings.simplefilter("ignore", web.NotAppKeyWarning)
            self.app["llm_response"] = (
                lambda text, avatar, datainfo: self.llm_calls.append(
                    (text, avatar, datainfo))
            )
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()
        self._sessions = []
        self._websockets = []

    async def asyncTearDown(self):
        for ws in self._websockets:
            try:
                if not ws.closed:
                    await ws.close()
            except Exception:  # noqa: BLE001
                pass
        for sid in self._sessions:
            session_manager.sessions.pop(sid, None)
        await self.client.close()
        self._tmp.cleanup()

    # ─── helpers ───────────────────────────────────────────────────
    def add_avatar(self, sid, avatar=None):
        avatar = avatar or FakeAvatar()
        session_manager.sessions[sid] = avatar
        self._sessions.append(sid)
        return avatar

    async def _stage(self, sessionid="sid-stage", conn="connected",
                     page="index.html", client=None, owner=None):
        client = client or self.client
        url = "/api/show/ws?role=stage&page=index"
        if owner:
            url += "&owner=" + owner
        ws = await client.ws_connect(url, headers=STAGE_WS_HEADERS)
        self._websockets.append(ws)
        hello = await ws.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        self.assertIn("state", hello["data"])
        await ws.send_json({"type": "hello", "data": {
            "page": page, "sessionid": sessionid, "conn": conn,
            "viewport": {"width": 1920, "height": 1080},
        }})
        return ws

    async def _monitor(self, client=None):
        client = client or self.client
        ws = await client.ws_connect("/api/show/monitor", headers=STAGE_WS_HEADERS)
        self._websockets.append(ws)
        return ws

    async def _post(self, action, args=None, lease=None, revision=None,
                    cid=None, actor="director", client=None):
        client = client or self.client
        payload = {
            "command_id": cid if cid is not None else ("t-" + os.urandom(8).hex()),
            "action": action,
            "actor": actor,
            "args": args or {},
        }
        if lease is not None:
            payload["lease_id"] = lease
        if revision is not None:
            payload["expected_revision"] = revision
        resp = await client.post("/api/show/command", json=payload)
        return resp, await resp.json()

    async def _acquire(self, ttl=15, client=None):
        resp, body = await self._post("lease_acquire", {"ttl_sec": ttl},
                                      client=client)
        self.assertEqual(resp.status, 200, body)
        return body["data"]["lease_id"]

    async def _state(self, client=None):
        client = client or self.client
        resp = await client.get("/api/show/state")
        self.assertEqual(resp.status, 200)
        return await resp.json()

    # ─── 基础 HTTP ─────────────────────────────────────────────────
    async def test_mirror_revalidates_same_revision_without_history_or_preflight(self):
        url = "/api/show/state?view=mirror"
        now = 1800000000000
        self.state.update_stage_hello({"viewport": {"visible": True}}, now_ms=now)
        with patch.object(self.state, "_clock", return_value=now) as clock:
            first = await self.client.get(url)
            data = (await first.json())["data"]
            self.assertNotIn("recent", data["captions"])
            self.assertNotIn("preflight", data)
            self.assertNotIn("lease", data)
            self.assertTrue(data["stage"]["viewport"]["visible"])
            headers = {"If-None-Match": first.headers["ETag"]}
            clock.return_value += 1000
            self.state.update_stage_status({"video": {"frames": 80}})
            same = await self.client.get(url, headers=headers)
            self.assertEqual(same.status, 304)
            self.assertEqual(await same.read(), b"")
            self.state.set_caption_live({"active": True, "text": "字幕"})
            caption = await self.client.get(url, headers=headers)
            shown = (await caption.json())["data"]
            self.assertEqual(shown["revision"], data["revision"])
            self.assertEqual(shown["captions"]["current"]["text"], "字幕")
            self.state.set_caption_live({"active": False})
            cleared = await self.client.get(url, headers={"If-None-Match": caption.headers["ETag"]})
            self.assertIsNone((await cleared.json())["data"]["captions"]["current"])
            clock.return_value += 13000
            stale = await self.client.get(url, headers=headers)
            self.assertTrue((await stale.json())["data"]["stage"]["stale"])
            full = await self.client.get("/api/show/state", headers=headers)
            self.assertIn("preflight", (await full.json())["data"])

    async def test_state_preflight_audit_frame_defaults(self):
        resp = await self.client.get("/api/show/state")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        state = (await resp.json())["data"]
        self.assertEqual(state["revision"], 0)
        self.assertEqual(state["program"]["scene"], "avatar_live")
        self.assertEqual(state["avatar"]["desired"], "disconnected")
        self.assertFalse(state["audio"]["muted"])
        self.assertTrue(state["captions"]["visible"])
        self.assertFalse(state["display"]["bigscreen"])
        self.assertIsNone(state["lease"])

        resp = await self.client.get("/api/show/preflight")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        checks = (await resp.json())["data"]["checks"]
        self.assertIn("stage", {item["id"] for item in checks})
        self.assertEqual((await self.client.get("/api/show/preflight")).status, 200)

        resp = await self.client.get("/api/show/audit?limit=5")
        self.assertEqual(resp.status, 200)
        self.assertEqual((await resp.json())["data"]["items"], [])

        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.status, 404)
        self.assertEqual(resp.headers["Cache-Control"], "no-store")

        # 两个 AppKey 与 helper 都可供集成方使用
        self.assertIs(get_show_state(self.app), self.state)
        self.assertIsInstance(self.app[SHOW_STATE], type(self.state))
        self.assertIsInstance(self.bridge, StageBridge)

    @contextmanager
    def _token(self, value="s3cret"):
        with patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": value}, clear=False):
            yield

    async def test_token_auth_post_and_ws(self):
        with self._token():
            # GET 快照按契约保持只读开放
            resp = await self.client.get("/api/show/state")
            self.assertEqual(resp.status, 200)
            resp = await self.client.post("/api/show/command", json={
                "command_id": "tok-1", "action": "lease_acquire", "actor": "a",
            })
            self.assertEqual(resp.status, 401)
            resp = await self.client.post("/api/show/command", json={
                "command_id": "tok-2", "action": "lease_acquire", "actor": "a",
            }, headers={"X-Control-Token": "s3cret"})
            self.assertEqual(resp.status, 200)

            # 舞台 WS 不带 token：错误帧 + 4401
            ws = await self.client.ws_connect("/api/show/ws?role=stage")
            msg = await ws.receive_json(timeout=2)
            self.assertEqual(msg["type"], "error")
            close = await ws.receive()
            self.assertEqual(close.type, web.WSMsgType.CLOSE)
            self.assertEqual(close.data, 4401)
            await ws.close()

            ws = await self.client.ws_connect(
                "/api/show/ws?role=stage&token=s3cret")
            self._websockets.append(ws)
            hello = await ws.receive_json(timeout=2)
            self.assertEqual(hello["type"], "hello")

            # 监看 WS 同样要 token
            ws_bad = await self.client.ws_connect("/api/show/monitor")
            msg = await ws_bad.receive_json(timeout=2)
            self.assertEqual(msg["type"], "error")
            close = await ws_bad.receive()
            self.assertEqual(close.data, 4401)
            await ws_bad.close()


    async def test_ws_role_required_and_stage_origin(self):
        """#285：缺省 role 不再被当成 stage；无令牌时跨源浏览器不能点亮舞台。"""
        with patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": ""}, clear=False):
            ws = await self.client.ws_connect("/api/show/ws")
            msg = await ws.receive_json(timeout=2)
            self.assertEqual(msg["type"], "error")
            self.assertIn("role is required", msg["message"])
            close = await ws.receive()
            self.assertEqual(close.type, web.WSMsgType.CLOSE)
            self.assertEqual(close.data, 4400)
            await ws.close()

            ws = await self.client.ws_connect(
                "/api/show/ws?role=stage", headers={"Origin": "https://evil.example"})
            msg = await ws.receive_json(timeout=2)
            self.assertEqual(msg["type"], "error")
            self.assertIn("same-origin", msg["message"])
            close = await ws.receive()
            self.assertEqual(close.data, 4403)
            await ws.close()

    async def test_command_validation_and_lease_required(self):
        resp, body = await self._post("preview_set",
                                      {"scene": "qa_card", "data": {}},
                                      revision=0)
        self.assertEqual(resp.status, 403)
        self.assertEqual(body["code"], "lease_required")
        self.assertIn("state", body["data"])

        resp, body = await self._post("lease_acquire", actor="director")
        self.assertEqual(resp.status, 200)
        self.assertEqual(body["data"]["ack"]["stage_online"], False)
        lease = body["data"]["lease_id"]
        self.assertTrue(lease)

        resp, body = await self._post("take", lease=lease, revision=None)
        self.assertEqual(resp.status, 400)
        self.assertEqual(body["code"], "invalid")

        resp, body = await self._post("take", lease="wrong", revision=0)
        self.assertEqual(resp.status, 403)
        self.assertEqual(body["code"], "lease_required")

        resp, body = await self._post("reboot", lease=lease, revision=0)
        self.assertEqual(resp.status, 400)
        self.assertEqual(body["code"], "invalid")

        resp, body = await self._post("take", lease=lease, revision=0, cid="")
        self.assertEqual(resp.status, 400)
        resp, body = await self._post("take", lease=lease, revision=0,
                                      cid="x" * 80)
        self.assertEqual(resp.status, 400)

    async def test_idempotency_and_stale_revision_over_http(self):
        lease = await self._acquire()
        resp, first = await self._post(
            "preview_set", {"scene": "qa_card", "data": {"question": "Q"}},
            lease=lease, revision=0, cid="dup-1")
        self.assertEqual(resp.status, 200, first)
        self.assertEqual(first["data"]["revision"], 1)
        self.assertFalse(first["data"]["duplicate"])

        # 正常重试（同参数、租约有效、结果仍为当前 revision）返回 duplicate。
        resp, replay = await self._post(
            "preview_set", {"scene": "qa_card", "data": {"question": "Q"}},
            lease=lease, revision=0, cid="dup-1")
        self.assertEqual(resp.status, 200, replay)
        self.assertTrue(replay["data"]["duplicate"])
        self.assertEqual(replay["data"]["revision"], 1)
        self.assertEqual(self.state.snapshot()["revision"], 1)

        # #933: 同 command_id 改参数不能返回 200 duplicate。
        resp, reused = await self._post(
            "preview_set", {"scene": "qa_card", "data": {"question": "OTHER"}},
            lease=lease, revision=0, cid="dup-1")
        self.assertEqual(resp.status, 409, reused)
        self.assertEqual(reused["code"], "command_id_reused")

        # 租约释放后旧 command_id 重放 -> 403 lease_required（不得假成功）。
        await self._post("lease_release", lease=lease, revision=None)
        resp, stale = await self._post(
            "preview_set", {"scene": "qa_card", "data": {"question": "Q"}},
            lease=lease, revision=0, cid="dup-1")
        self.assertEqual(resp.status, 403, stale)
        self.assertEqual(stale["code"], "lease_required")
        self.assertEqual(stale["data"]["revision"], 1)
        self.assertEqual(self.state.snapshot()["revision"], 1)

        lease2 = await self._acquire()
        resp, conflict = await self._post("take", lease=lease2, revision=0)
        self.assertEqual(resp.status, 409)
        self.assertEqual(conflict["code"], "conflict")
        self.assertEqual(conflict["data"]["state"]["revision"], 1)
        self.assertEqual(conflict["data"]["revision"], 1)

    async def test_superseded_panic_and_expired_lease_replays_rejected_over_http(self):
        lease = await self._acquire()
        resp, panic = await self._post("panic", {"title": "技术调整"},
                                       lease=lease, revision=0, cid="panic-http")
        self.assertEqual(resp.status, 200, panic)
        self.assertEqual(panic["data"]["revision"], 1)
        self.assertTrue(panic["data"]["state"]["audio"]["muted"])
        resp, recover = await self._post("recover", lease=lease, revision=1)
        self.assertEqual(resp.status, 200, recover)
        self.assertEqual(recover["data"]["revision"], 2)
        # recover 后原样重放旧 panic：拒绝且现场仍为恢复后的正常直播。
        resp, replay = await self._post("panic", {"title": "技术调整"},
                                        lease=lease, revision=0, cid="panic-http")
        self.assertEqual(resp.status, 409, replay)
        self.assertEqual(replay["code"], "conflict")
        self.assertEqual(replay["data"]["revision"], 2)
        snap = self.state.snapshot()
        self.assertEqual(snap["revision"], 2)
        self.assertEqual(snap["program"]["scene"], "avatar_live")
        self.assertFalse(snap["audio"]["muted"])
        self.assertTrue(snap["captions"]["visible"])
        audit = self.state.audit_items(limit=1)[0]
        self.assertEqual((audit["action"], audit["status"], audit["code"],
                          audit["duplicate"]),
                         ("panic", "error", "conflict", False))

        # 短租约过期后，旧 command_id 改参数与原样重放都被拒绝。
        resp, _ = await self._post("lease_release", lease=lease, revision=None)
        self.assertEqual(resp.status, 200)
        resp, acquired = await self._post("lease_acquire", {"ttl_sec": 0.2},
                                          actor="qa-short")
        self.assertEqual(resp.status, 200, acquired)
        short = acquired["data"]["lease_id"]
        rev = acquired["data"]["revision"]
        resp, captions = await self._post(
            "captions_set", {"visible": False, "mode": "all"},
            lease=short, revision=rev, cid="cap-http", actor="qa-short")
        self.assertEqual(resp.status, 200, captions)
        rev = captions["data"]["revision"]
        await asyncio.sleep(0.4)
        resp, fresh = await self._post(
            "captions_set", {"visible": True, "mode": "all"},
            lease=short, revision=rev, cid="cap-http-fresh", actor="qa-short")
        self.assertEqual(resp.status, 403, fresh)
        self.assertEqual(fresh["code"], "lease_required")
        resp, changed = await self._post(
            "captions_set", {"visible": True, "mode": "all"},
            lease=short, revision=rev - 1, cid="cap-http", actor="qa-short")
        self.assertEqual(resp.status, 409, changed)
        self.assertEqual(changed["code"], "command_id_reused")
        resp, same = await self._post(
            "captions_set", {"visible": False, "mode": "all"},
            lease=short, revision=rev - 1, cid="cap-http", actor="qa-short")
        self.assertEqual(resp.status, 403, same)
        self.assertEqual(same["code"], "lease_required")
        snap = self.state.snapshot()
        self.assertFalse(snap["captions"]["visible"])
        self.assertEqual(snap["revision"], rev)

    async def test_take_rollback_panic_recover_over_http(self):
        lease = await self._acquire()
        resp, _ = await self._post("preview_set",
                                   {"scene": "qa_card",
                                    "data": {"question": "第一个问题"}},
                                   lease=lease, revision=0)
        self.assertEqual(resp.status, 200)
        resp, take = await self._post("take", lease=lease, revision=1)
        self.assertEqual(take["data"]["state"]["program"]["scene"], "qa_card")
        resp, panic = await self._post("panic", {"title": "技术调整"},
                                       lease=lease, revision=2)
        self.assertEqual(panic["data"]["state"]["program"]["scene"], "holding")
        self.assertTrue(panic["data"]["state"]["audio"]["muted"])
        self.assertFalse(panic["data"]["state"]["captions"]["visible"])
        resp, recover = await self._post("recover", lease=lease, revision=3)
        self.assertEqual(recover["data"]["state"]["program"]["scene"], "avatar_live")
        self.assertFalse(recover["data"]["state"]["audio"]["muted"])
        resp, rollback = await self._post("rollback", lease=lease, revision=4)
        # recover 不把 panic 的 holding 压进普通回切栈，rollback 回到安全前的问答卡。
        self.assertEqual(rollback["data"]["state"]["program"]["scene"], "qa_card")
        self.assertEqual(rollback["data"]["state"]["program"]["data"]["question"], "第一个问题")
        self.assertFalse(rollback["data"]["state"]["audio"]["muted"])
        self.assertTrue(rollback["data"]["state"]["captions"]["visible"])

    async def test_graphic_preview_take_clear_over_http(self):
        lease = await self._acquire()
        resp, preview = await self._post("graphic_preview", {
            "text": "| 项目 | 状态 |\n| --- | --- |\n| 联调 | 完成 |",
            "title": "联调验收", "layout": "side", "pages": 1,
        }, lease=lease, revision=0)
        self.assertEqual(resp.status, 200)
        self.assertEqual(preview["data"]["state"]["graphic"]["preview"]["title"],
                         "联调验收")
        self.assertIsNone(preview["data"]["state"]["graphic"]["program"])
        resp, take = await self._post("graphic_take", lease=lease, revision=1)
        self.assertEqual(resp.status, 200)
        self.assertEqual(take["data"]["state"]["graphic"]["program"]["title"],
                         "联调验收")
        resp, clear = await self._post("graphic_clear", {"target": "all"},
                                       lease=lease, revision=2)
        self.assertEqual(resp.status, 200)
        self.assertIsNone(clear["data"]["state"]["graphic"]["program"])

    async def test_stage_offline_program_action_degrades(self):
        lease = await self._acquire()
        resp, body = await self._post(
            "program_set", {"scene": "holding", "data": {"title": "待机"}},
            lease=lease, revision=0)
        self.assertEqual(resp.status, 200)
        self.assertEqual(body["data"]["revision"], 1)
        self.assertTrue(body["data"]["degraded"])
        self.assertFalse(body["data"]["ack"]["stage_online"])
        self.assertFalse(body["data"]["ack"]["delivered"])

    async def test_program_confirm_and_audit_endpoint(self):
        lease = await self._acquire()
        resp, body = await self._post("program_set",
                                      {"scene": "lower_third", "data": {"name": "A"}},
                                      lease=lease, revision=0)
        self.assertEqual(resp.status, 400)
        self.assertEqual(body["code"], "confirm_required")
        resp, body = await self._post("program_set",
                                      {"scene": "lower_third", "data": {"name": "A"},
                                       "confirm": True},
                                      lease=lease, revision=0)
        self.assertEqual(resp.status, 200)
        self.assertEqual(body["data"]["state"]["program"]["scene"], "lower_third")

        resp = await self.client.get("/api/show/audit?limit=2")
        self.assertEqual(resp.status, 200)
        items = (await resp.json())["data"]["items"]
        self.assertEqual(len(items), 2)
        self.assertIn(items[0]["action"], ("program_set", "lease_acquire"))
        audit_file = self.tmpdir / "audit.jsonl"
        self.assertTrue(audit_file.exists())

    # ─── 舞台 WS / state 推送 / ack ────────────────────────────────
    async def test_blackout_expiry_resync_is_primary_only_and_edge_triggered(self):
        now = int(time.time() * 1000)
        self.state._clock = lambda: now
        lease = await self._acquire(ttl=300)
        resp, body = await self._post("program_set", {"scene": "blackout"}, lease=lease, revision=0)
        self.assertEqual(resp.status, 200, body)
        primary = await self._stage(sessionid=None, conn="idle", owner="active")
        viewer = await self.client.ws_connect("/api/show/ws?role=viewer&page=index",
                                              headers=STAGE_WS_HEADERS)
        self._websockets.append(viewer)
        self.assertTrue((await viewer.receive_json(timeout=2))["data"]["viewer"])
        revision = self.state.snapshot()["revision"]
        heartbeat = {"type": "status", "data": {"page": "index.html", "conn": "idle"}}

        # Neither a countdown nor repeated healthy heartbeats are new programme events.
        self.state.update_meeting({"remaining_sec": 90})
        await primary.send_json(heartbeat)
        with self.assertRaises(asyncio.TimeoutError):
            await primary.receive_json(timeout=0.15)

        now += 300_001
        self.assertIsNone(self.state.active_lease())
        await primary.send_json(heartbeat)
        sync = await primary.receive_json(timeout=2)
        self.assertEqual(set(sync), {"type", "data"})
        self.assertEqual(sync["type"], "state")
        self.assertEqual(sync["data"]["revision"], revision)
        self.assertEqual(sync["data"]["lease"]["id"], lease)
        checks = {c["id"]: c["ok"] for c in sync["data"]["preflight"]["checks"]}
        self.assertFalse(checks["lease"])
        for _ in range(3):
            await primary.send_json(heartbeat)
        with self.assertRaises(asyncio.TimeoutError):
            await primary.receive_json(timeout=0.15)

        self.state.update_meeting({"running": False, "state": "starting", "phase": "starting"})
        await primary.send_json(heartbeat)
        prepared = await primary.receive_json(timeout=2)
        self.assertEqual(prepared["data"]["meeting"]["state"], "starting")
        self.assertNotIn("confirm_output", prepared)
        self.assertEqual(self.state.snapshot()["revision"], revision)
        self.assertEqual(self.bridge.stage_owner, "active")
        with self.assertRaises(asyncio.TimeoutError):
            await viewer.receive_json(timeout=0.15)

    async def test_blackout_resync_does_not_compete_with_output_receipts(self):
        now = int(time.time() * 1000)
        self.state._clock = lambda: now
        primary = await self._stage(sessionid=None, conn="idle", owner="active")
        lease = await self._acquire(ttl=300)
        # Acquiring the lease publishes the new lease id to the connected stage.
        sync = await primary.receive_json(timeout=2)
        self.assertEqual(sync["type"], "state")
        self.assertEqual(sync["data"]["revision"], 0)
        resp, body = await self._post("program_set", {"scene": "blackout"}, lease=lease, revision=0)
        self.assertEqual(resp.status, 200, body)
        pushed = await primary.receive_json(timeout=2)
        self.assertEqual(pushed["data"]["program"]["scene"], "blackout")
        revision = pushed["data"]["revision"]
        confirmation = asyncio.create_task(self.bridge.push_confirmed_output(self.state.snapshot()))
        self.assertTrue((await primary.receive_json(timeout=2))["confirm_output"])

        now += 300_001
        heartbeat = {"type": "status", "data": {"page": "index.html", "conn": "idle"}}
        await primary.send_json(heartbeat)
        with self.assertRaises(asyncio.TimeoutError):
            await primary.receive_json(timeout=0.15)
        self.assertFalse(confirmation.done())
        await primary.send_json({"type": "output_applied", "revision": revision})
        self.assertTrue((await confirmation)["acked"])
        await primary.send_json(heartbeat)
        correction = await primary.receive_json(timeout=2)
        self.assertNotIn("confirm_output", correction)
        self.assertEqual(correction["data"]["revision"], revision)

    async def test_stage_command_ack_and_full_state_push(self):
        ws = await self._stage(sessionid="sid-stage")
        lease = await self._acquire()
        pushed = []

        async def acker():
            while True:
                msg = await ws.receive_json(timeout=2)
                if msg.get("type") == "state":
                    pushed.append(msg["data"])
                    continue
                if msg.get("type") == "command":
                    await ws.send_json({"type": "ack", "id": msg["id"], "ok": True,
                                        "effect_ms": 12, "result": {"pong": 1},
                                        "error": None})
                    return msg

        task = asyncio.create_task(acker())
        resp, body = await self._post("avatar_start", lease=lease, revision=0)
        self.assertEqual(resp.status, 200, body)
        command = await task
        self.assertEqual(command["action"], "avatar_start")
        self.assertEqual(command["revision"], 1)
        self.assertTrue(body["data"]["ack"]["stage_online"])
        self.assertTrue(body["data"]["ack"]["delivered"])
        self.assertTrue(body["data"]["ack"]["acked"])
        self.assertEqual(body["data"]["ack"]["effect_ms"], 12)
        self.assertFalse(body["data"]["degraded"])
        self.assertEqual(body["data"]["state"]["avatar"]["desired"], "connected")
        self.assertEqual(self.state.snapshot()["avatar"]["desired"], "connected")
        # 舞台在 command 之前收到全量 state（先有租约同步，再有本次 revision）。
        rev1 = [item for item in pushed if item["revision"] == 1]
        self.assertTrue(rev1)
        self.assertEqual(rev1[0]["program"]["scene"], "avatar_live")
        await ws.send_json({"type": "status", "data": {
            "sessionid": "sid-stage", "conn": "connected", "recording": False,
        }})
        await asyncio.sleep(0.02)
        snap = (await self._state())["data"]
        self.assertEqual(snap["avatar"]["conn"], "connected")

    async def test_stage_ack_timeout_degrades(self):
        ws = await self._stage(sessionid="sid-stage")
        lease = await self._acquire()
        with patch("server.show_routes.ACK_TIMEOUT_SEC", 0.15):
            resp, body = await self._post("record_start", lease=lease, revision=0)
        self.assertEqual(resp.status, 200, body)
        self.assertTrue(body["data"]["degraded"])
        self.assertTrue(body["data"]["ack"]["delivered"])
        self.assertFalse(body["data"]["ack"]["acked"])
        self.assertEqual(body["data"]["revision"], 1)
        # 超时不回滚控制面，但也不能把“期望开录”写成实际录制状态。
        self.assertFalse(self.state.snapshot()["avatar"]["recording"])
        await ws.close()

    async def test_stage_command_delivered_when_heartbeat_is_stale(self):
        # 页面被遮挡/冻结时心跳会停，但 WS 仍连着；命中“降级但可下发”，
        # 不能像离线一样直接丢弃命令（否则编导台什么都按不动）。
        ws = await self._stage(sessionid="sid-stage")
        lease = await self._acquire()
        self.state.set_stage_online(True, now_ms=int(time.time() * 1000) - 60000)
        self.assertFalse(self.state.stage_online())
        snap = self.state.snapshot()
        self.assertTrue(snap["stage"]["online"])
        self.assertTrue(snap["stage"]["stale"])

        async def acker():
            while True:
                msg = await ws.receive_json(timeout=2)
                if msg.get("type") != "command":
                    continue
                await ws.send_json({"type": "ack", "id": msg["id"], "ok": True,
                                    "effect_ms": 5, "result": {}, "error": None})
                return msg

        task = asyncio.create_task(acker())
        resp, body = await self._post("record_start", lease=lease, revision=0)
        command = await task
        self.assertEqual(resp.status, 200, body)
        self.assertEqual(command["action"], "record_start")
        self.assertTrue(body["data"]["ack"]["delivered"])
        self.assertTrue(body["data"]["ack"]["acked"])

    async def test_stage_reconnect_full_state_sync_and_no_replay(self):
        ws = await self._stage(sessionid="sid-stage")
        lease = await self._acquire()
        await self._post("preview_set", {"scene": "qa_card",
                                         "data": {"question": "重连后的问题"}},
                         lease=lease, revision=0)
        await self._post("take", lease=lease, revision=1)
        await self._post("audio_set", {"muted": True}, lease=lease, revision=2)
        self.assertEqual(self.state.snapshot()["revision"], 3)
        await ws.close()
        await asyncio.sleep(0.05)
        snap = self.state.snapshot()
        self.assertFalse(snap["stage"]["online"])

        # 重连：服务端 hello 直接带全量 state，且不重放旧 command
        ws2 = await self.client.ws_connect("/api/show/ws?role=stage", headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        hello = await ws2.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        restored = hello["data"]["state"]
        self.assertEqual(restored["revision"], 3)
        self.assertEqual(restored["program"]["scene"], "qa_card")
        self.assertEqual(restored["program"]["data"]["question"], "重连后的问题")
        self.assertTrue(restored["audio"]["muted"])
        self.assertTrue(restored["stage"]["online"])
        with self.assertRaises(asyncio.TimeoutError):
            await ws2.receive_json(timeout=0.15)

    async def test_no_auto_media_and_status_cannot_override_program(self):
        ws = await self._stage(sessionid="sid-stage")
        snap = (await self._state())["data"]
        # 舞台页连上控制面不应自动拉起 WebRTC
        self.assertEqual(snap["avatar"]["desired"], "disconnected")
        state_before = self.state.snapshot()
        await ws.send_json({"type": "status", "data": {
            "sessionid": "sid-stage", "conn": "connected", "recording": False,
            "program_scene": "blackout", "applied_revision": 0,
        }})
        await asyncio.sleep(0.02)
        snap = (await self._state())["data"]
        # 舞台上报的 program_scene 不能覆盖服务端权威 program
        self.assertEqual(snap["program"]["scene"], state_before["program"]["scene"])
        self.assertEqual(snap["avatar"]["desired"], "disconnected")

    async def test_second_stage_takes_over(self):
        ws1 = await self._stage(sessionid="sid-1")
        ws2 = await self.client.ws_connect("/api/show/ws?role=stage", headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        hello = await ws2.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        close = await ws1.receive()
        self.assertEqual(close.type, web.WSMsgType.CLOSE)
        self.assertEqual(close.data, 4009)
        self.assertTrue(self.state.stage_online())

    async def test_other_stage_owner_is_rejected_while_incumbent_online(self):
        # 会场大屏（owner=pg-a）在线时，另一个标签页（pg-b）只能待命，
        # 绝不能把大屏踢成离线。
        ws1 = await self._stage(owner="pg-a")
        ws2 = await self.client.ws_connect("/api/show/ws?role=stage&page=index&owner=pg-b", headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        error = await ws2.receive_json(timeout=2)
        self.assertEqual(error["type"], "error")
        close = await ws2.receive()
        self.assertEqual(close.type, web.WSMsgType.CLOSE)
        self.assertEqual(close.data, 4008)
        # 大屏仍在控制，且仍能收到命令
        self.assertFalse(ws1.closed)
        self.assertEqual(self.bridge.stage_owner, "pg-a")
        self.assertTrue(self.bridge.online())
        self.assertTrue(self.state.snapshot()["stage"]["online"])

    async def test_stale_incumbent_is_taken_over(self):
        # 大屏机器掉线后 WS 可能半开不关，但心跳早停了：新页面必须能接管，
        # 否则整个会场永远只能待命。
        ws1 = await self._stage(owner="pg-a")
        await asyncio.sleep(0.05)   # 等 ws1 的 hello 被服务端消费完，再伪造旧心跳
        stale_ms = int(time.time() * 1000) - 60_000
        self.state.update_stage_status({"page": "index.html"}, now_ms=stale_ms)
        self.assertTrue(self.state.stage_heartbeat_stale())
        ws2 = await self.client.ws_connect("/api/show/ws?role=stage&page=index&owner=pg-b", headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        hello = await ws2.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        close = await ws1.receive()
        self.assertEqual(close.type, web.WSMsgType.CLOSE)
        self.assertEqual(close.data, 4009)
        self.assertEqual(self.bridge.stage_owner, "pg-b")
        self.assertTrue(self.state.snapshot()["stage"]["online"])
        self.assertFalse(self.state.stage_heartbeat_stale())

    async def test_invisible_incumbent_is_taken_over(self):
        # 无头/零尺寸页面（viewport width=0）心跳、帧回传都正常，却上不了
        # 任何屏幕；它占住唯一舞台位时，会场大屏只能一直待命。
        ws1 = await self._stage(owner="pg-a")
        await asyncio.sleep(0.05)   # 等 ws1 的 hello 被服务端消费完
        self.state.update_stage_hello({"page": "index.html",
                                       "viewport": {"width": 0, "height": 0}})
        self.assertTrue(self.state.stage_viewport_zero())
        self.assertFalse(self.state.stage_heartbeat_stale())
        ws2 = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index&owner=pg-b&visible=1",
            headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        hello = await ws2.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        close = await ws1.receive()
        self.assertEqual(close.type, web.WSMsgType.CLOSE)
        self.assertEqual(close.data, 4009)
        self.assertEqual(self.bridge.stage_owner, "pg-b")
        self.assertTrue(self.state.snapshot()["stage"]["online"])

    async def _prime_live_presented(self, sid, viewport):
        """让节目“仍在出画”，复现 current programme active 的拒门。"""
        lease = (await self.state.execute({
            "command_id": "p-lease", "action": "lease_acquire",
            "actor": "director", "args": {},
        }))["lease_id"]
        await self.state.execute({
            "command_id": "p-start", "action": "avatar_start",
            "actor": "director", "lease_id": lease,
            "expected_revision": self.state.snapshot()["revision"], "args": {},
        })
        self.state.update_stage_hello({
            "page": "index.html", "sessionid": sid, "conn": "connected",
            "viewport": viewport})
        self.state.update_stage_status({
            "sessionid": sid, "conn": "connected",
            "video": {"presented": True, "width": 160, "height": 160,
                      "last_frame_age_ms": 100}})
        self.assertIsNotNone(self.state.presented_stage_sid())
        self.bridge.media_viewer = _RecentPeer()

    async def test_invisible_incumbent_with_live_media_still_yields(self):
        # 零尺寸页仍在出画时，旧规则会用“current programme active”拒绝新页；
        # 但它不在任何屏幕上，真正的大屏必须能接管（2026-12-11 生产实测）。
        ws1 = await self._stage(owner="pg-a")
        await asyncio.sleep(0.05)
        await self._prime_live_presented("sid-a", {"width": 0, "height": 0})
        ws2 = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index&owner=pg-b&visible=1",
            headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        hello = await ws2.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        close = await ws1.receive()
        self.assertEqual(close.type, web.WSMsgType.CLOSE)
        self.assertEqual(close.data, 4009)
        self.assertEqual(self.bridge.stage_owner, "pg-b")

    async def test_hidden_page_cannot_bump_invisible_incumbent(self):
        # 两个后台/零尺寸页不能互相顶：接管必须来自明确可见的新页，
        # 否则两个后台页会在 10s 看护周期里乒乓（2026-12-11 生产实测）。
        ws1 = await self._stage(owner="pg-a")
        await asyncio.sleep(0.05)
        await self._prime_live_presented("sid-a", {"width": 0, "height": 0})
        ws2 = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index&owner=pg-b&visible=0",
            headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        error = await ws2.receive_json(timeout=2)
        self.assertEqual(error["type"], "error")
        self.assertEqual(self.bridge.stage_owner, "pg-a")
        self.assertFalse(ws1.closed)

    async def test_stage_plan_bound_to_director_lease(self):
        # Lease begins without plan, then renews with the console's rundown id.
        lease = await self._acquire()
        ws_old = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index&owner=pg-old&visible=1&plan=mtg-other",
            headers=STAGE_WS_HEADERS)
        self._websockets.append(ws_old)
        self.assertEqual((await ws_old.receive_json(timeout=2))["type"], "hello")
        self.assertEqual(self.bridge.stage_owner, "pg-old")
        rev = self.state.snapshot()["revision"]
        resp, body = await self._post("lease_renew", {"ttl_sec": 15, "rundown_id": "mtg-current"},
                                      lease=lease, revision=rev)
        self.assertEqual(resp.status, 200, body)
        self.assertEqual(body["data"]["state"]["lease"].get("rundown_id"), "mtg-current")
        close = await ws_old.receive()
        self.assertEqual(close.type, web.WSMsgType.CLOSE)
        self.assertEqual(close.data, 4009)
        await asyncio.sleep(0.05)
        # The stale plan cannot reconnect while the director is bound to current.
        stale = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index&owner=pg-old&visible=1&plan=mtg-other",
            headers=STAGE_WS_HEADERS)
        self._websockets.append(stale)
        self.assertEqual((await stale.receive_json(timeout=2))["type"], "error")
        # Current plan takes the stage.
        ws_new = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index&owner=pg-new&visible=1&plan=mtg-current",
            headers=STAGE_WS_HEADERS)
        self._websockets.append(ws_new)
        self.assertEqual((await ws_new.receive_json(timeout=2))["type"], "hello")
        self.assertEqual(self.bridge.stage_owner, "pg-new")
        self.assertEqual(self.bridge.stage_plan, "mtg-current")
        # Taking over for a new session evicts the old-plan screen immediately.
        resp, body = await self._post("lease_takeover", {
            "expected_lease_id": lease, "ttl_sec": 15, "rundown_id": "mtg-next"},
            actor="director-next")
        self.assertEqual(resp.status, 200, body)
        close = await ws_new.receive()
        self.assertEqual(close.type, web.WSMsgType.CLOSE)
        self.assertEqual(close.data, 4009)
        self.assertEqual(self.bridge.stage_plan, None)

    async def test_hidden_incumbent_with_live_media_yields_to_visible_page(self):
        ws1 = await self._stage(owner="pg-a")
        await asyncio.sleep(0.05)
        await self._prime_live_presented(
            "sid-a", {"width": 1920, "height": 1080, "visible": False})
        self.assertTrue(self.state.stage_viewport_hidden())
        ws2 = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index&owner=pg-b&visible=1",
            headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        hello = await ws2.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        close = await ws1.receive()
        self.assertEqual(close.type, web.WSMsgType.CLOSE)
        self.assertEqual(close.data, 4009)

    async def test_visible_incumbent_with_live_media_keeps_owner(self):
        # 正常可见、正在出画的现役大屏仍受保护：不能被第二个页面顶掉。
        ws1 = await self._stage(owner="pg-a")
        await asyncio.sleep(0.05)
        await self._prime_live_presented(
            "sid-a", {"width": 1920, "height": 1080, "visible": True})
        ws2 = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index&owner=pg-b&visible=1",
            headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        error = await ws2.receive_json(timeout=2)
        self.assertEqual(error["type"], "error")
        self.assertEqual(self.bridge.stage_owner, "pg-a")
        self.assertFalse(ws1.closed)

    async def test_visible_incumbent_keeps_owner(self):
        # 视口正常的现役大屏页不能被新页面挤掉：width>0 不算“不可见”。
        ws1 = await self._stage(owner="pg-a")
        self.assertFalse(self.state.stage_viewport_zero())
        self.assertFalse(self.state.stage_viewport_hidden())
        ws2 = await self.client.ws_connect("/api/show/ws?role=stage&page=index&owner=pg-b", headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        error = await ws2.receive_json(timeout=2)
        self.assertEqual(error["type"], "error")
        self.assertEqual(self.bridge.stage_owner, "pg-a")
        self.assertFalse(ws1.closed)

    async def test_hidden_incumbent_yields_to_visible_page(self):
        # 现役页切到后台/最小化后仍占着唯一舞台位：新的可见大屏页必须能接管，
        # 否则操作员打开 index.html 只会拿到 4008 待命，上屏/大屏都看不到。
        ws1 = await self._stage(owner="pg-a")
        await asyncio.sleep(0.05)
        self.state.update_stage_hello({"page": "index.html",
                                       "viewport": {"width": 1595, "height": 736,
                                                    "visible": False}})
        self.assertTrue(self.state.stage_viewport_hidden())
        ws2 = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index&owner=pg-b&visible=1",
            headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        hello = await ws2.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        close = await ws1.receive()
        self.assertEqual(close.type, web.WSMsgType.CLOSE)
        self.assertEqual(close.data, 4009)
        self.assertEqual(self.bridge.stage_owner, "pg-b")

    async def test_hidden_incumbent_not_bumped_by_hidden_page(self):
        # 两个后台页不互相顶：新页没声明可见时保持待命，避免 4009/4008 抖动。
        ws1 = await self._stage(owner="pg-a")
        await asyncio.sleep(0.05)
        self.state.update_stage_hello({"page": "index.html",
                                       "viewport": {"width": 1595, "height": 736,
                                                    "visible": False}})
        ws2 = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index&owner=pg-b&visible=0",
            headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        error = await ws2.receive_json(timeout=2)
        self.assertEqual(error["type"], "error")
        self.assertEqual(self.bridge.stage_owner, "pg-a")
        self.assertFalse(ws1.closed)

    async def test_visible_page_cannot_bump_visible_incumbent(self):
        # 现役页明确可见时，新页即使声明 visible=1 也不能抢会场大屏。
        ws1 = await self._stage(owner="pg-a")
        await asyncio.sleep(0.05)
        self.state.update_stage_hello({"page": "index.html",
                                       "viewport": {"width": 1595, "height": 736,
                                                    "visible": True}})
        self.assertFalse(self.state.stage_viewport_hidden())
        ws2 = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index&owner=pg-b&visible=1",
            headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        error = await ws2.receive_json(timeout=2)
        self.assertEqual(error["type"], "error")
        self.assertEqual(self.bridge.stage_owner, "pg-a")

    # ─── 只读观众屏广播 ────────────────────────────────────────────
    async def test_viewer_gets_state_and_never_becomes_stage(self):
        # 观众屏收到同一份 ShowState，但不注册舞台、不占 owner。
        viewer = await self.client.ws_connect("/api/show/ws?role=viewer&page=index",
                                              headers=STAGE_WS_HEADERS)
        self._websockets.append(viewer)
        hello = await viewer.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        self.assertTrue(hello["data"].get("viewer"))
        self.assertIsNone(self.bridge.stage_owner)
        await self.bridge.push_state()
        msg = await viewer.receive_json(timeout=2)
        self.assertEqual(msg["type"], "state")
        self.assertIn("revision", msg["data"])

    async def test_viewer_is_asked_to_take_over_when_stage_leaves(self):
        ws1 = await self._stage(owner="pg-a")
        viewer = await self.client.ws_connect("/api/show/ws?role=viewer&page=index",
                                              headers=STAGE_WS_HEADERS)
        self._websockets.append(viewer)
        hello = await viewer.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        with patch("server.show_routes.VIEWER_PROMOTE_DELAY_SEC", 0.05):
            await ws1.close()
            state_msg = await viewer.receive_json(timeout=2)
            self.assertEqual(state_msg["type"], "state")
            self.assertFalse(state_msg["data"]["stage"]["online"])
            promote = await viewer.receive_json(timeout=2)
            self.assertEqual(promote["type"], "promote")
            self.assertIn("revision", promote["data"]["state"])

    async def test_same_owner_refresh_takes_over(self):
        ws1 = await self._stage(owner="pg-a")
        ws2 = await self.client.ws_connect("/api/show/ws?role=stage&page=index&owner=pg-a", headers=STAGE_WS_HEADERS)
        self._websockets.append(ws2)
        hello = await ws2.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        close = await ws1.receive()
        self.assertEqual(close.data, 4009)
        self.assertEqual(self.bridge.stage_owner, "pg-a")
        self.assertFalse(ws2.closed)
        self.assertTrue(self.state.snapshot()["stage"]["online"])

    async def test_new_owner_takes_over_after_incumbent_disconnects(self):
        ws1 = await self._stage(owner="pg-a")
        await ws1.close()
        await asyncio.sleep(0.05)
        self.assertFalse(self.state.snapshot()["stage"]["online"])
        ws2 = await self._stage(owner="pg-b")
        self.assertEqual(self.bridge.stage_owner, "pg-b")
        self.assertFalse(ws2.closed)
        self.assertTrue(self.state.snapshot()["stage"]["online"])

    # ─── 预检 / frame / caption ────────────────────────────────────
    async def test_preflight_go_with_connected_stage_and_avatar(self):
        self.add_avatar("sid-stage")
        ws = await self._stage(sessionid="sid-stage")
        await ws.send_json({"type": "status", "data": {
            "sessionid": "sid-stage", "conn": "connected",
            "video": {"width": 1080, "height": 1920,
                      "decoded_frames": 5, "dropped_frames": 0, "presented": True,
                      "last_frame_age_ms": 30, "stalled": False},
        }})
        await asyncio.sleep(0.02)
        preflight = (await (await self.client.get("/api/show/preflight")).json())["data"]
        by_id = {item["id"]: item for item in preflight["checks"]}
        self.assertTrue(by_id["stage"]["ok"])
        self.assertTrue(by_id["avatar"]["ok"])
        self.assertEqual(preflight["status"], "GO")
        self.assertEqual(self.state.snapshot()["avatar"]["video"]["frames"], 5)

    async def test_frame_endpoint_returns_jpeg(self):
        ws = await self._stage()
        raw = b"\xff\xd8\xff\xe0" + b"fake-jpeg" * 40
        frame_ts = int(time.time() * 1000)
        await ws.send_json({"type": "frame", "data": {
            "jpeg": base64.b64encode(raw).decode("ascii"),
            "w": 480, "h": 270, "ts": frame_ts, "seq": 1,
        }})
        await asyncio.sleep(0.02)
        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.content_type, "image/jpeg")
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        self.assertEqual(resp.headers["X-Frame-Width"], "480")
        self.assertEqual(resp.headers["X-Frame-Height"], "270")
        self.assertEqual(resp.headers["X-Frame-Ts"], str(frame_ts))
        self.assertEqual(await resp.read(), raw)

        await ws.send_json({"type": "caption", "data": {
            "speaker": "鲲语", "text": "各位来宾，大家好。", "t": 1000, "final": True,
        }})
        await ws.send_json({"type": "caption", "data": {
            "speaker": "鲲语", "text": "各位来宾，大家好。", "t": 1500, "final": True,
        }})
        await asyncio.sleep(0.02)
        snap = self.state.snapshot()
        self.assertEqual(len(snap["captions"]["recent"]), 1)
        self.assertEqual(snap["captions"]["recent"][0]["text"], "各位来宾，大家好。")

    # ─── 监看音频 ─────────────────────────────────────────────────
    async def test_background_receipt_only_for_current_unmuted_rundown(self):
        ws = await self._stage()
        snap = self.state.snapshot()
        rev = snap["revision"]
        status = {"viewport": {"visible": False, "width": 1280, "height": 720},
                  "applied_revision": rev, "output_local_muted": False}
        ack = {"type": "rundown_applied", "revision": rev}
        task = asyncio.create_task(self.bridge.push_confirmed_output(snap))
        self.assertNotIn("confirm_rundown", await ws.receive_json(timeout=2))
        await ws.send_json({"type": "status", "data": status})
        await ws.send_json(ack)
        # A following visible receipt, not the background one, must win.
        await ws.send_json({"type": "output_applied", "revision": rev})
        self.assertNotIn("background", await task)

        task = asyncio.create_task(self.bridge.push_confirmed_rundown(snap))
        self.assertTrue((await ws.receive_json(timeout=2))["confirm_rundown"])
        await ws.send_json({"type": "status", "data": dict(status, output_local_muted=True)})
        await ws.send_json(ack)
        await ws.send_json({"type": "status", "data": status})
        await ws.send_json(dict(ack, revision=rev+1))
        # A caption on the ordered socket is a barrier for all previous messages.
        await ws.send_json({"type": "caption", "data": {"speaker": "主持", "text": "检查", "final": True}})
        for _ in range(100):
            if self.state.snapshot()["captions"]["recent"]:
                break
            await asyncio.sleep(.01)
        self.assertTrue(self.state.snapshot()["captions"]["recent"])
        self.assertFalse(task.done())
        await ws.send_json(ack)
        result = await task
        self.assertTrue(result["background"] and result["acked"])

    async def test_failed_rundown_take_reverts_program_and_revision(self):
        ws = await self._stage(sessionid="sid-stage")
        lease = await self._acquire(ttl=300)
        await ws.receive_json(timeout=2)  # lease sync state
        snap = self.state.snapshot()
        revision = snap["revision"]
        before = snap["program"]
        with patch("server.show_routes.ACK_TIMEOUT_SEC", 0.05):
            result = await self.state.execute({
                "command_id": "u" * 32,
                "action": "rundown_take",
                "actor": "director",
                "lease_id": lease,
                "expected_revision": revision,
                "args": {"scene": "avatar_live",
                         "data": {"rundown_id": "run-1", "cue_id": "cue-2"}},
            }, deliver=self.bridge, internal=True)
        self.assertTrue(result["degraded"])
        self.assertFalse(result["ack"]["acked"])
        after = self.state.snapshot()
        self.assertEqual(after["program"]["scene"], before["scene"])
        self.assertEqual(after["program"]["data"], before["data"])
        self.assertEqual(after["revision"], revision + 2)
        # The stage received the candidate state, then the rollback state.
        candidate = await ws.receive_json(timeout=2)
        self.assertEqual(candidate["data"]["revision"], revision + 1)
        restored = await ws.receive_json(timeout=2)
        self.assertEqual(restored["data"]["revision"], revision + 2)
        self.assertEqual(restored["data"]["program"]["data"], before["data"])

    async def test_background_receipt_survives_stale_heartbeat_and_lagging_viewport(self):
        ws = await self._stage(sessionid="sid-stage")
        lease = await self._acquire(ttl=300)
        await ws.receive_json(timeout=2)  # lease sync state
        async def barrier():
            await ws.send_json({"type": "caption",
                                "data": {"speaker": "主持", "text": "检查", "final": True}})
            for _ in range(100):
                if self.state.snapshot()["captions"]["recent"]:
                    return
                await asyncio.sleep(.01)
        snap = self.state.snapshot()
        revision = snap["revision"]
        # The page has not yet delivered its hidden viewport update: the last
        # status still reports visible=true. The background ACK message itself
        # is only emitted by the hidden path and must still be accepted.
        await ws.send_json({"type": "status", "data": {
            "viewport": {"visible": True, "width": 1280, "height": 720},
            "applied_revision": revision, "output_local_muted": False,
        }})
        await barrier()
        await ws.send_json({"type": "status", "data": {
            "viewport": {"visible": False, "width": 1280, "height": 720},
            "applied_revision": revision, "output_local_muted": False,
        }})
        await barrier()
        # Simulate a throttled hidden page: heartbeat is now long stale.
        self.state._stage_last_seen_ms = int(time.time() * 1000) - 60_000
        self.assertTrue(self.state.stage_heartbeat_stale())
        task = asyncio.create_task(self.bridge.push_confirmed_rundown(self.state.snapshot()))
        pushed = await ws.receive_json(timeout=2)
        self.assertTrue(pushed["confirm_rundown"])
        await ws.send_json({"type": "rundown_applied", "revision": revision})
        result = await task
        self.assertTrue(result["acked"])
        self.assertTrue(result["background"])

    async def test_monitor_changes_cannot_start_a_weaker_presenter_receipt(self):
        stage = await self._stage()
        frame = dict(self.state.snapshot(), confirm_presenter=True)
        wait = asyncio.create_task(self.bridge.push_confirmed_output(frame))
        try:
            first = await stage.receive_json(timeout=2)
            self.assertTrue(first["confirm_output"])
            self.assertTrue(first["data"]["confirm_presenter"])
            monitor = await self._monitor()
            on = await stage.receive_json(timeout=2)
            await monitor.close()
            off = await stage.receive_json(timeout=2)
            for seq, message in enumerate((on, off), 1):
                self.assertEqual(message["data"]["revision"], frame["revision"])
                self.assertEqual(message["data"]["stage"]["monitor_seq"], seq)
                # A monitor transition is delivered normally, not another request
                # for a vanilla receipt using a frame that predates the switch.
                self.assertFalse(message.get("confirm_output"))
            self.assertFalse(wait.done())
        finally:
            await stage.close()
            result = await wait
        self.assertFalse(result["acked"])
        self.assertFalse(self.bridge._output_receipts)

    async def test_monitor_audio_forwarding(self):
        stage = await self._stage(sessionid="sid-stage")
        monitor = await self._monitor()
        await asyncio.sleep(0.02)
        snap = self.state.snapshot()
        self.assertTrue(snap["stage"]["monitor_active"])
        self.assertEqual(snap["stage"]["monitor_seq"], 1)
        # First subscriber pushes the same program revision to the stage.
        pushed = await stage.receive_json(timeout=2)
        self.assertEqual(pushed["type"], "state")
        self.assertTrue(pushed["data"]["stage"]["monitor_active"])
        self.assertEqual(pushed["data"]["stage"]["monitor_seq"], 1)
        self.assertEqual(pushed["data"]["revision"], snap["revision"])

        # A second monitor joining must not change the sequence.
        monitor2 = await self._monitor()
        await asyncio.sleep(0.02)
        self.assertEqual(self.state.snapshot()["stage"]["monitor_seq"], 1)

        pcm = "AAAA" * 160
        await stage.send_json({"type": "audio", "data": {
            "pcm": pcm, "seq": 7, "ts": 1796550000999,
        }})
        for each in (monitor, monitor2):
            msg = await each.receive_json(timeout=2)
            self.assertEqual(msg["type"], "audio")
            self.assertEqual(msg["data"]["seq"], 7)
            self.assertEqual(msg["data"]["pcm"], pcm)

        await monitor.close()
        await asyncio.sleep(0.02)
        # One monitor left: still active, sequence unchanged.
        snap = self.state.snapshot()
        self.assertTrue(snap["stage"]["monitor_active"])
        self.assertEqual(snap["stage"]["monitor_seq"], 1)

        await monitor2.close()
        await asyncio.sleep(0.05)
        snap = self.state.snapshot()
        self.assertFalse(snap["stage"]["monitor_active"])
        self.assertEqual(snap["stage"]["monitor_seq"], 2)
        off = await stage.receive_json(timeout=2)
        self.assertEqual(off["type"], "state")
        self.assertFalse(off["data"]["stage"]["monitor_active"])
        self.assertEqual(off["data"]["stage"]["monitor_seq"], 2)
        self.assertEqual(off["data"]["revision"], snap["revision"])

    # ─── say_text / interrupt 目标隔离 ────────────────────────────
    async def test_say_text_targets_only_stage_declared_session(self):
        stage_avatar = self.add_avatar("sid-stage")
        other_avatar = self.add_avatar("sid-other")
        ws = await self._stage(sessionid="sid-stage")
        lease = await self._acquire()
        resp, body = await self._post("say_text", {
            "text": "请你介绍本次大会", "type": "echo", "interrupt": True,
        }, lease=lease, revision=0)
        self.assertEqual(resp.status, 200, body)
        self.assertEqual(body["data"]["sessionid"], "sid-stage")
        self.assertEqual(stage_avatar.flushed, 1)
        self.assertEqual(stage_avatar.spoken[-1][0], "请你介绍本次大会")
        # 整段 echo 才允许舞台资料层把这段原文当完整原稿。
        self.assertIs(stage_avatar.spoken[-1][1].get("_display_full"), True)
        self.assertEqual(other_avatar.spoken, [])
        self.assertEqual(other_avatar.flushed, 0)
        self.assertEqual(body["data"]["revision"], 0)

        resp, body = await self._post("interrupt", lease=lease, revision=0)
        self.assertEqual(resp.status, 200)
        self.assertEqual(body["data"]["sessionid"], "sid-stage")
        self.assertEqual(stage_avatar.flushed, 2)

        # 舞台在线但未声明会话时，绝不回退到其他活跃会议
        await ws.close()
        ws2 = await self._stage(sessionid=None, conn="idle")
        resp, body = await self._post("say_text", {"text": "不能投到别的会话"},
                                      lease=lease, revision=0)
        self.assertEqual(resp.status, 409)
        self.assertEqual(body["code"], "unavailable")
        self.assertEqual(other_avatar.spoken, [])

    async def test_say_text_chat_uses_llm_response(self):
        stage_avatar = self.add_avatar("sid-stage")
        ws = await self._stage(sessionid="sid-stage")
        calls = self.llm_calls
        lease = await self._acquire()
        resp, body = await self._post("say_text", {
            "text": "介绍一下鲲语", "type": "chat",
        }, lease=lease, revision=0)
        self.assertEqual(resp.status, 200, body)
        for _ in range(20):
            if calls:
                break
            await asyncio.sleep(0.01)
        self.assertTrue(calls)
        self.assertEqual(calls[0][0], "介绍一下鲲语")
        self.assertIs(calls[0][1], stage_avatar)
        # chat 会被 LLM 拆成多个 TTS 片段，不能标记为完整原稿；标成 partial，
        # 舞台资料层只认整段 echo，避免半段 Markdown 一闪而过。
        self.assertNotIn("_display_full", calls[0][2])
        self.assertIs(calls[0][2].get("_display_partial"), True)
        self.assertEqual(stage_avatar.spoken, [])

    async def test_panic_flushes_say_text_and_blocks_muted_replays_over_http(self):
        stage_avatar = self.add_avatar("sid-stage")
        other_avatar = self.add_avatar("sid-other")
        await self._stage(sessionid="sid-stage")
        lease = await self._acquire()
        resp, body = await self._post("say_text", {
            "text": "急停前的播报", "type": "echo",
        }, lease=lease, revision=0, cid="say-before-panic")
        self.assertEqual(resp.status, 200, body)
        self.assertEqual(len(stage_avatar.spoken), 1)
        self.assertEqual(stage_avatar.flushed, 0)

        resp, panic = await self._post("panic", {"title": "技术调整"},
                                       lease=lease, revision=0)
        self.assertEqual(resp.status, 200, panic)
        self.assertTrue(panic["data"]["state"]["audio"]["muted"])
        self.assertEqual(stage_avatar.flushed, 1)
        self.assertEqual(other_avatar.flushed, 0)

        # 静音后新播报和同 command_id 的缓存回放都必须被安全门禁拦下。
        resp, body = await self._post("say_text", {"text": "静音后的新播报"},
                                      lease=lease, revision=1, cid="say-while-muted")
        self.assertEqual(resp.status, 409, body)
        self.assertEqual(body["code"], "safety_hold")
        resp, body = await self._post("say_text", {
            "text": "急停前的播报", "type": "echo",
        }, lease=lease, revision=0, cid="say-before-panic")
        self.assertEqual(resp.status, 409, body)
        self.assertEqual(body["code"], "safety_hold")
        self.assertEqual(len(stage_avatar.spoken), 1)
        self.assertEqual(stage_avatar.flushed, 1)

        resp, recover = await self._post("recover", lease=lease, revision=1)
        self.assertEqual(resp.status, 200, recover)
        self.assertFalse(recover["data"]["state"]["audio"]["muted"])
        resp, body = await self._post("say_text", {"text": "恢复后的播报"},
                                      lease=lease, revision=2)
        self.assertEqual(resp.status, 200, body)
        self.assertEqual(len(stage_avatar.spoken), 2)
        self.assertEqual(other_avatar.spoken, [])

    async def test_panic_hold_rejects_captions_and_audio_bypass_over_http(self):
        stage_avatar = self.add_avatar("sid-stage")
        await self._stage(sessionid="sid-stage")
        lease = await self._acquire()
        resp, panic = await self._post("panic", {"title": "直播暂停"},
                                       lease=lease, revision=0)
        self.assertEqual(resp.status, 200, panic)
        rev = panic["data"]["revision"]
        self.assertEqual(panic["data"]["state"]["program"]["scene"], "holding")
        self.assertTrue(panic["data"]["state"]["audio"]["muted"])
        self.assertFalse(panic["data"]["state"]["captions"]["visible"])

        # #932: 先开字幕再解除静音不能绕过安全不变量。
        resp, body = await self._post("captions_set",
                                       {"visible": True, "mode": "all"},
                                       lease=lease, revision=rev)
        self.assertEqual(resp.status, 409, body)
        self.assertEqual(body["code"], "safety_hold")
        resp, body = await self._post("audio_set", {"muted": False},
                                       lease=lease, revision=rev)
        self.assertEqual(resp.status, 409, body)
        self.assertEqual(body["code"], "safety_hold")
        resp, body = await self._post("say_text", {"text": "安全静音中播报测试"},
                                       lease=lease, revision=rev)
        self.assertEqual(resp.status, 409, body)
        self.assertEqual(body["code"], "safety_hold")
        self.assertEqual(stage_avatar.spoken, [])
        state = (await self._state())["data"]
        self.assertEqual(state["revision"], rev)
        self.assertEqual(state["program"]["scene"], "holding")
        self.assertTrue(state["audio"]["muted"])
        self.assertFalse(state["captions"]["visible"])
        resp = await self.client.get("/api/show/audit?limit=5")
        audit_body = await resp.json()
        errors = [item for item in audit_body["data"]["items"]
                  if item.get("status") == "error"]
        self.assertEqual({item["action"] for item in errors},
                         {"captions_set", "audio_set", "say_text"})
        self.assertTrue(all(item["code"] == "safety_hold" and item["revision"] == rev
                            for item in errors))

        # recover 正常恢复直播，之后字幕/声音/播报命令恢复可用。
        resp, recover = await self._post("recover", lease=lease, revision=rev)
        self.assertEqual(resp.status, 200, recover)
        self.assertEqual(recover["data"]["revision"], rev + 1)
        resp, body = await self._post("captions_set", {"visible": False,
                                                        "mode": "host_only"},
                                       lease=lease, revision=rev + 1)
        self.assertEqual(resp.status, 200, body)
        resp, body = await self._post("audio_set", {"muted": True},
                                       lease=lease, revision=rev + 2)
        self.assertEqual(resp.status, 200, body)
        resp, body = await self._post("audio_set", {"muted": False},
                                       lease=lease, revision=rev + 3)
        self.assertEqual(resp.status, 200, body)
        resp, body = await self._post("say_text", {"text": "恢复后的播报"},
                                       lease=lease, revision=rev + 4)
        self.assertEqual(resp.status, 200, body)
        self.assertEqual(len(stage_avatar.spoken), 1)

    async def test_say_text_chat_guard_drops_late_reply_after_panic_and_recover(self):
        stage_avatar = self.add_avatar("sid-stage")
        await self._stage(sessionid="sid-stage")
        lease = await self._acquire()
        entered, release, done = threading.Event(), threading.Event(), threading.Event()
        guards = []

        def streaming_llm(text, avatar, datainfo, should_speak=None):
            guards.append(should_speak)
            entered.set()
            release.wait(2)
            try:
                if should_speak is None or should_speak():
                    avatar.put_msg_txt("迟到的旧回答片段", datainfo)
            finally:
                done.set()

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", web.NotAppKeyWarning)
            self.app["llm_response"] = streaming_llm
        resp, body = await self._post("say_text", {
            "text": "介绍一下鲲语", "type": "chat",
        }, lease=lease, revision=0)
        self.assertEqual(resp.status, 200, body)
        for _ in range(100):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        self.assertTrue(entered.is_set())
        self.assertTrue(guards and callable(guards[0]))
        self.assertTrue(guards[0]())

        resp, panic = await self._post("panic", {"title": "技术调整"},
                                       lease=lease, revision=0)
        self.assertEqual(resp.status, 200, panic)
        self.assertFalse(guards[0]())
        resp, recover = await self._post("recover", lease=lease, revision=1)
        self.assertEqual(resp.status, 200, recover)
        # 恢复静音不能复活旧回合：旧 LLM 仍按抓到的 cue epoch 丢弃迟到片段。
        self.assertFalse(guards[0]())
        release.set()
        for _ in range(100):
            if done.is_set():
                break
            await asyncio.sleep(0.01)
        self.assertTrue(done.is_set())
        self.assertEqual(stage_avatar.spoken, [])

    # ─── 音频上传 ─────────────────────────────────────────────────
    async def test_audio_upload_with_headers(self):
        avatar = self.add_avatar("sid-stage")
        ws = await self._stage(sessionid="sid-stage")
        lease = await self._acquire()
        payload = b"RIFFfake-wave-data"
        form = FormData()
        form.add_field("file", payload, filename="clip.wav",
                       content_type="application/octet-stream")
        resp = await self.client.post(
            "/api/show/audio", data=form,
            headers={"X-Show-Actor": "director", "X-Show-Lease": lease,
                     "X-Show-Revision": "0"},
        )
        body = await resp.json()
        self.assertEqual(resp.status, 200, body)
        self.assertEqual(body["data"]["sessionid"], "sid-stage")
        self.assertTrue(body["data"]["queued"])
        self.assertEqual(body["data"]["bytes"], len(payload))
        self.assertEqual(avatar.audio[-1][0], payload)
        self.assertEqual(self.state.snapshot()["revision"], 0)

        # 缺 revision / 租约错误都不能上送
        form2 = FormData()
        form2.add_field("file", payload, filename="clip.wav")
        resp = await self.client.post(
            "/api/show/audio", data=form2,
            headers={"X-Show-Actor": "director", "X-Show-Lease": lease},
        )
        self.assertEqual(resp.status, 400)
        form3 = FormData()
        form3.add_field("file", payload, filename="clip.wav")
        resp = await self.client.post(
            "/api/show/audio", data=form3,
            headers={"X-Show-Actor": "director", "X-Show-Lease": "bad",
                     "X-Show-Revision": "0"},
        )
        self.assertEqual(resp.status, 403)

    async def test_audio_upload_rejected_in_safety_hold_over_http(self):
        avatar = self.add_avatar("sid-stage")
        await self._stage(sessionid="sid-stage")
        lease = await self._acquire()
        resp, panic = await self._post("panic", {"title": "直播暂停"},
                                       lease=lease, revision=0)
        self.assertEqual(resp.status, 200, panic)
        rev = panic["data"]["revision"]
        payload = b"RIFFfake-wave-data"

        def form():
            item = FormData()
            item.add_field("file", payload, filename="clip.wav",
                           content_type="application/octet-stream")
            return item

        resp = await self.client.post(
            "/api/show/audio", data=form(),
            headers={"X-Show-Actor": "director", "X-Show-Lease": lease,
                     "X-Show-Revision": str(rev)},
        )
        body = await resp.json()
        self.assertEqual(resp.status, 409, body)
        self.assertEqual(body["code"], "safety_hold")
        self.assertEqual(avatar.audio, [])
        self.assertEqual(self.state.snapshot()["revision"], rev)

        resp, recover = await self._post("recover", lease=lease, revision=rev)
        self.assertEqual(resp.status, 200, recover)
        resp = await self.client.post(
            "/api/show/audio", data=form(),
            headers={"X-Show-Actor": "director", "X-Show-Lease": lease,
                     "X-Show-Revision": str(rev + 1)},
        )
        body = await resp.json()
        self.assertEqual(resp.status, 200, body)
        self.assertEqual(len(avatar.audio), 1)

    async def test_audio_upload_reused_command_id_checks_content(self):
        avatar = self.add_avatar("sid-stage")
        await self._stage(sessionid="sid-stage")
        lease = await self._acquire()
        first = b"RIFFfake-wave-data"
        second = b"RIFFfake-wave-XXXX"
        self.assertEqual(len(first), len(second))
        headers = {"X-Show-Actor": "director", "X-Show-Lease": lease,
                   "X-Show-Revision": "0", "X-Show-Command-Id": "audio-content-1"}

        def upload(raw):
            form = FormData()
            form.add_field("file", raw, filename="clip.wav",
                           content_type="application/octet-stream")
            return self.client.post("/api/show/audio", data=form, headers=headers)

        resp = await upload(first)
        body = await resp.json()
        self.assertEqual(resp.status, 200, body)
        self.assertEqual(len(avatar.audio), 1)
        resp = await upload(first)
        body = await resp.json()
        self.assertEqual(resp.status, 200, body)
        self.assertTrue(body["data"]["duplicate"])
        self.assertEqual(len(avatar.audio), 1)
        resp = await upload(second)
        body = await resp.json()
        self.assertEqual(resp.status, 409, body)
        self.assertEqual(body["code"], "command_id_reused")
        self.assertEqual(len(avatar.audio), 1)

    # ─── 进程重启持久化 ───────────────────────────────────────────
    async def test_state_persists_across_app_restart(self):
        state_path = self.tmpdir / "restart-state.json"
        audit_path = self.tmpdir / "restart-audit.jsonl"
        app1 = web.Application()
        setup_show_routes(app1, state_path=str(state_path),
                          audit_path=str(audit_path))
        server1 = TestServer(app1)
        client1 = TestClient(server1)
        await client1.start_server()
        try:
            lease = await self._acquire(client=client1)
            for action, args, revision in (
                ("preview_set", {"scene": "qa_card",
                                 "data": {"question": "重启前的问题"}}, 0),
                ("take", {}, 1),
                ("audio_set", {"muted": True}, 2),
                ("captions_set", {"visible": False, "mode": "off"}, 3),
                ("display_set", {"bigscreen": True}, 4),
            ):
                resp, body = await self._post(action, args, lease=lease,
                                               revision=revision, client=client1)
                self.assertEqual(resp.status, 200, body)
            current = (await self._state(client=client1))["data"]["revision"]
            self.assertEqual(current, 5)
            self.assertTrue(state_path.exists())
        finally:
            await client1.close()

        app2 = web.Application()
        state2 = ShowState(state_path=str(state_path), audit_path=str(audit_path))
        # 磁盘恢复保留原状态。没有正在进行的会议时，启动清场另产生一个版本，
        # 不应把上一场的问题或回滚栈带到新舞台。
        restored = state2.snapshot()
        self.assertEqual(restored["revision"], 5)
        self.assertEqual(restored["program"]["scene"], "qa_card")
        self.assertEqual(restored["program"]["data"]["question"], "重启前的问题")
        setup_show_routes(app2, state=state2)
        server2 = TestServer(app2)
        client2 = TestClient(server2)
        await client2.start_server()
        try:
            self.assertEqual(state2.snapshot()["revision"], 6)
            self.assertEqual(state2.snapshot()["program"]["scene"], "avatar_live")
            self.assertEqual(state2.snapshot()["program"]["prev"], [])
            self.assertTrue(state2.snapshot()["audio"]["muted"])
            self.assertFalse(state2.snapshot()["captions"]["visible"])
            self.assertEqual(state2.snapshot()["captions"]["mode"], "off")
            self.assertTrue(state2.snapshot()["display"]["bigscreen"])
            # 租约不跨进程恢复
            self.assertIsNone(state2.snapshot()["lease"])

            stage = await self._stage(sessionid="sid-restarted", client=client2)
            hello_state = state2.snapshot()
            self.assertEqual(hello_state["revision"], 6)
            self.assertEqual(hello_state["program"]["scene"], "avatar_live")

            resp, body = await self._post("take", lease=lease, revision=6,
                                          client=client2)
            self.assertEqual(resp.status, 403)
            self.assertEqual(body["code"], "lease_required")
            lease2 = await self._acquire(client=client2)
            resp, body = await self._post("rollback", lease=lease2, revision=6,
                                           client=client2)
            self.assertEqual(resp.status, 400, body)
            self.assertEqual(body["code"], "invalid")
            self.assertEqual(state2.snapshot()["revision"], 6)
            self.assertEqual(state2.snapshot()["program"]["scene"], "avatar_live")
        finally:
            await client2.close()

    # ─── 租约过期（HTTP 层） ──────────────────────────────────────
    async def test_lease_expiry_over_http(self):
        lease = await self._acquire(ttl=0.2)
        await asyncio.sleep(0.25)
        resp, body = await self._post("audio_set", {"muted": True},
                                       lease=lease, revision=0)
        self.assertEqual(resp.status, 403)
        self.assertEqual(body["code"], "lease_required")
        lease2 = await self._acquire()
        resp, body = await self._post("audio_set", {"muted": True},
                                       lease=lease2, revision=0)
        self.assertEqual(resp.status, 200)


    async def test_audit_endpoint_restores_file_rows_and_validates_query(self):
        audit_path = self.tmpdir / "restore-audit.jsonl"
        rows = [{"ts": 1000 + i, "revision": i, "action": "lease_renew",
                 "actor": "tester", "command_id": "cmd-%04d" % i,
                 "status": "ok", "duplicate": False} for i in range(120)]
        audit_path.write_text(
            "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        app = web.Application()
        setup_show_routes(app, state_path="", audit_path=str(audit_path))
        server = TestServer(app)
        client = TestClient(server)
        await client.start_server()
        try:
            resp = await client.get("/api/show/audit?limit=3")
            self.assertEqual(resp.status, 200)
            items = (await resp.json())["data"]["items"]
            self.assertEqual([item["ts"] for item in items], [1119, 1118, 1117])

            # 早于内存窗口的游标仍从文件补齐，且不标注降级
            resp = await client.get("/api/show/audit?limit=50&before=1050")
            page = (await resp.json())["data"]
            self.assertNotIn("degraded", page)
            self.assertEqual([item["ts"] for item in page["items"]],
                             list(range(1049, 999, -1)))

            # 超大 limit 按 500 截断，不越过磁盘行数
            resp = await client.get("/api/show/audit?limit=100000")
            self.assertEqual(resp.status, 200)
            self.assertEqual(len((await resp.json())["data"]["items"]), 120)

            for query in ("limit=abc", "limit=-1", "limit=1.5",
                          "before=abc", "before=-1"):
                resp = await client.get("/api/show/audit?" + query)
                self.assertEqual(resp.status, 400, query)
                self.assertEqual((await resp.json())["code"], "invalid")

            # 不存在的游标（早于所有记录）→ 空集 200，不报 500
            resp = await client.get("/api/show/audit?before=1")
            self.assertEqual(resp.status, 200)
            self.assertEqual((await resp.json())["data"]["items"], [])
        finally:
            await client.close()

    async def test_audit_endpoint_reports_degraded_instead_of_fake_empty(self):
        audit_path = self.tmpdir / "audit-unreadable"
        audit_path.mkdir()
        app = web.Application()
        setup_show_routes(app, state_path="", audit_path=str(audit_path))
        server = TestServer(app)
        client = TestClient(server)
        await client.start_server()
        try:
            resp = await client.get("/api/show/audit?limit=5")
            self.assertEqual(resp.status, 200)
            data = (await resp.json())["data"]
            self.assertEqual(data["items"], [])
            self.assertTrue(data["degraded"])
            self.assertEqual(data["degraded_reason"], "audit_read_failed")
            self.assertEqual(data["source"], "memory")
        finally:
            await client.close()


    async def test_live_caption_and_stage_status_push_to_viewers_same_revision(self):
        stage = await self._stage()
        viewer = await self.client.ws_connect("/api/show/ws?role=viewer&monitor=1",
                                              headers=STAGE_WS_HEADERS)
        self._websockets.append(viewer)
        hello = await viewer.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        revision = hello["data"]["state"]["revision"]

        async def next_state(predicate):
            for _ in range(6):
                msg = await viewer.receive_json(timeout=2)
                if msg.get("type") == "state" and predicate(msg["data"]):
                    return msg["data"]
            self.fail("expected state push not received")

        await stage.send_json({"type": "caption_live", "data": {
            "active": True, "text": "舞台正在显示", "speaker": "鲲语", "from_user": False, "seq": 1,
        }})
        pushed = await next_state(lambda s: (s.get("captions") or {}).get("current") is not None)
        self.assertEqual(pushed["revision"], revision)
        self.assertEqual(pushed["captions"]["current"]["text"], "舞台正在显示")
        self.assertEqual(pushed["captions"]["current"]["speaker"], "小泰")

        await stage.send_json({"type": "caption_live", "data": {"active": False, "seq": 2}})
        cleared = await next_state(lambda s: s.get("captions", {}).get("current") is None)
        self.assertEqual(cleared["revision"], revision)

        await stage.send_json({"type": "status", "data": {"bigscreen": True, "applied_revision": revision}})
        big = await next_state(lambda s: (s.get("stage") or {}).get("bigscreen") is True)
        self.assertEqual(big["revision"], revision)
        self.assertTrue(big["stage"]["bigscreen"])


class MonitorRelayFailureTest(unittest.IsolatedAsyncioTestCase):
    async def test_failed_last_send_turns_monitor_off(self):
        state = ShowState(state_path="", audit_path="")
        bridge = StageBridge(state)
        state.set_monitor_active(True)

        class DeadMonitor:
            closed = False

            async def send_json(self, payload):
                raise ConnectionResetError("gone")

        bridge.monitors.add(DeadMonitor())
        await bridge.broadcast_audio({"pcm": "AAAA"})
        self.assertEqual(bridge.monitors, set())
        self.assertFalse(state.snapshot()["stage"]["monitor_active"])
        self.assertEqual(state.snapshot()["stage"]["monitor_seq"], 2)


class DeckCollectionMethodTest(unittest.IsolatedAsyncioTestCase):
    """GET /api/show/decks 返回持久文稿列表：不能被根静态目录吞成 404。"""

    async def asyncSetUp(self):
        from server.deck_routes import setup_deck_routes
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        app = web.Application()
        setup_deck_routes(app, lambda req: True, Path(self._tmp.name))
        # 生产在 show 路由之后挂 add_static('/')；正是这个前缀资源会把
        # 「路径命中但 GET 不允许」继续匹配成静态 404。
        app.router.add_static("/", path=str(REPO_ROOT / "web"))
        self.server = TestServer(app)
        self.client = TestClient(self.server)
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_get_collection_is_library_not_shadowed_by_static(self):
        deck = Path(self._tmp.name) / ("a" * 32)
        deck.mkdir()
        (deck / "meta.json").write_text(json.dumps(
            {"id": "a" * 32, "title": "稿", "pages": 1,
             "created_at": "2026-12-11T08:00:00Z"}), encoding="utf-8")
        resp = await self.client.get("/api/show/decks")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        body = await resp.json()
        self.assertEqual(body["decks"][0]["id"], "a" * 32)

    async def test_image_route_is_not_shadowed(self):
        # 同一前缀下的 jpg 路由仍按原样匹配（缺文件 404，而不是被吞成列表）。
        resp = await self.client.get("/api/show/decks/" + "a" * 32 + "/1.jpg")
        self.assertEqual(resp.status, 404)


if __name__ == "__main__":
    unittest.main()
