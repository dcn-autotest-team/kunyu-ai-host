"""一个节目会话、N 个 display 订阅的角色契约。

- 媒体面：display 通过 RTC /offer 加入已有节目，不新建会话、不占舞台位；
- 控制面：operator（stage）仍只有一个，display 只读 ShowState；
- 兼容：operator/display 是 stage/viewer 的别名，旧值继续工作。
"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import rtc_manager as rtc_module
from server.session_manager import SessionManager
from server.show_routes import setup_show_routes, SHOW_STAGE


class FakePlayer:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


class DisplayProgrammeRoles(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sessions = object.__new__(SessionManager)
        self.sessions.__init__()
        self.sessions.max_session = 3
        self.sessions.init_builder(
            lambda sid, params: SimpleNamespace(
                opt=SimpleNamespace(REF_FILE="", programme_voice=None),
                output=None, quit_event=None))
        patcher = patch.object(rtc_module, "session_manager", self.sessions)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.rtc = rtc_module.RTCManager(SimpleNamespace(stun=""))
        active_patcher = patch.object(
            rtc_module.RTCManager, "_meeting_active_session", lambda self: None)
        active_patcher.start()
        self.addCleanup(active_patcher.stop)

        # 不加载真实 HumanPlayer/MediaRelay；只记录节目记录本身。
        self.ensure_calls = []
        self.created = []

        def fake_ensure(sid, avatar):
            self.ensure_calls.append(sid)
            program = {"avatar": avatar, "player": FakePlayer(), "relay": object()}
            self.rtc._programs[sid] = program
            return program

        self.rtc._ensure_program = fake_ensure
        real_create = self.sessions.create_session

        async def tracking_create(params, sessionid=None):
            self.created.append(sessionid)
            return await real_create(params, sessionid)

        self.sessions.create_session = tracking_create
        self.addAsyncCleanup(self.rtc.shutdown)

    async def test_ensure_program_session_creates_once_and_returns_same_sid(self):
        sid = await self.rtc.ensure_program_session("meet-1")
        self.assertEqual(sid, "meet-1")
        self.assertEqual(self.created, ["meet-1"])
        self.assertEqual(self.ensure_calls, ["meet-1"])
        self.assertIn("meet-1", self.rtc._programs)
        self.assertIn("meet-1", self.sessions.sessions)

        again = await self.rtc.ensure_program_session("meet-1")
        self.assertEqual(again, "meet-1")
        self.assertEqual(self.created, ["meet-1"])
        self.assertEqual(self.ensure_calls, ["meet-1"])

    async def test_display_without_programme_is_rejected_without_creating(self):
        with self.assertRaises(rtc_module.ProgrammeChangedError):
            await self.rtc._browser_session({"meeting": "meet-1"}, role="display")
        self.assertEqual(self.created, [])
        self.assertEqual(self.sessions.sessions, {})

    async def test_two_displays_share_the_same_programme(self):
        await self.rtc.ensure_program_session("meet-1")
        program = self.rtc._programs["meet-1"]

        first, created_first = await self.rtc._browser_session(
            {"meeting": "meet-1"}, role="display")
        second, created_second = await self.rtc._browser_session(
            {"meeting": "meet-1"}, role="display")

        self.assertEqual((first, created_first), ("meet-1", False))
        self.assertEqual((second, created_second), ("meet-1", False))
        # 只有 ensure 建过一次；第二个 display 既不新建，也不关掉第一个。
        self.assertEqual(self.created, ["meet-1"])
        self.assertIs(self.rtc._programs["meet-1"], program)
        self.assertNotIn("meet-1", self.rtc._closing_sessions)

    async def test_stage_prefers_current_programme_over_stale_resume(self):
        await self.rtc.ensure_program_session("programme-1")
        await self.sessions.create_session({}, "stale-1")
        target, created = await self.rtc._browser_session(
            {}, resume="stale-1", viewer_id="tab-1", role="stage")
        self.assertEqual((target, created), ("programme-1", False))
        self.assertEqual(self.rtc._current_program_sid(), "programme-1")

    async def test_stage_meeting_mismatch_is_rejected(self):
        with self.assertRaises(rtc_module.ProgrammeChangedError):
            await self.rtc._browser_session({"meeting": "other"}, role="stage")
        self.assertEqual(self.created, [])


class ShowSocketRoles(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self._tmp.name)
        self.app = web.Application()
        self.state = setup_show_routes(
            self.app,
            state_path=str(self.tmpdir / "state.json"),
            audit_path=str(self.tmpdir / "audit.jsonl"),
        )
        self.bridge = self.app[SHOW_STAGE]
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self._websockets = []

    async def asyncTearDown(self):
        for ws in self._websockets:
            try:
                if not ws.closed:
                    await ws.close()
            except Exception:  # noqa: BLE001
                pass
        await self.client.close()
        self._tmp.cleanup()

    async def test_display_role_is_read_only_viewer_without_media_key(self):
        ws = await self.client.ws_connect("/api/show/ws?role=display&page=index",
                                          headers={"X-Kunyu-Stage": "1"})
        self._websockets.append(ws)
        hello = await ws.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        self.assertTrue(hello["data"].get("viewer"))
        self.assertTrue(hello["data"].get("display"))
        self.assertNotIn("media_key", hello["data"])
        # display 不 attach：舞台位仍然空着。
        self.assertIsNone(self.bridge.stage_ws)
        self.assertEqual(len(self.bridge.viewers), 1)

    async def test_operator_role_attaches_as_the_single_stage(self):
        ws = await self.client.ws_connect("/api/show/ws?role=operator&page=index",
                                          headers={"X-Kunyu-Stage": "1"})
        self._websockets.append(ws)
        hello = await ws.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        self.assertIn("state", hello["data"])
        self.assertIsNotNone(self.bridge.stage_ws)
        self.assertTrue(self.bridge.online())

    async def test_viewer_alias_still_works(self):
        ws = await self.client.ws_connect("/api/show/ws?role=viewer&page=index",
                                          headers={"X-Kunyu-Stage": "1"})
        self._websockets.append(ws)
        hello = await ws.receive_json(timeout=2)
        self.assertTrue(hello["data"].get("viewer"))
        self.assertNotIn("display", hello["data"])
        self.assertNotIn("media_key", hello["data"])
        self.assertIsNone(self.bridge.stage_ws)


if __name__ == "__main__":
    unittest.main()
