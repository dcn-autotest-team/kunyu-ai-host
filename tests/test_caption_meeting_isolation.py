"""#893 会议字幕隔离：上一场 live 字幕不能进入下一场快照/只读观众初始 snapshot。

基线问题（main 243ebb29 / ad0795c）：
- ShowState.reset_after_meeting() 只收节目/图形层，captions.recent 原样保留；
  A 写字幕、reset、开始 B 后，B 的 snapshot.captions.recent 仍含 A，且 reset
  因“无节目变化”返回 False、revision 不变。
- state.json 重启也会把上一场 recent 读回来。
- 只读观众 WS hello 直接发完整 snapshot，所以新观众一连接就拿到 A 的字幕。

本用例只用临时 ShowState/state.json/audit.jsonl 与 aiohttp TestServer，
不连接生产端口、不触碰真实会议记录/SQLite 纪要。
"""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import show_routes
from server.show_routes import SHOW_STATE
from server.show_state import ShowState


STAGE_WS_HEADERS = {"X-Kunyu-Stage": "1"}
A, B = "meeting_caption_A", "meeting_caption_B"
SAME_PROGRAMME = "programme_shared_stage"


class CaptionMeetingIsolationUnitTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.state_path = root / "state.json"
        self.audit_path = root / "audit.jsonl"
        self.state = ShowState(str(self.state_path), str(self.audit_path))

    def _start(self, instance_id, *, session=None, state="discussing"):
        self.state.update_meeting({
            "running": True, "state": state, "phase": None,
            "instance_id": instance_id,
            "program_session_id": session or instance_id,
            "started_at": 1_000_000,
            "event_id": "annual_event",
        })

    def _close(self, instance_id, *, session=None):
        self.state.update_meeting({
            "running": False, "state": "closed", "phase": None,
            "instance_id": instance_id,
            "program_session_id": session or instance_id,
            "ended_at": 2_000_000,
        })

    def _texts(self, state=None):
        snap = (state or self.state).snapshot()
        return [item["text"] for item in snap["captions"]["recent"]]

    def test_reset_after_meeting_clears_live_captions_and_reports_change(self):
        self._start(A)
        self.state.add_caption({"speaker": "小泰", "text": "A 的定稿", "t": 1001})
        self.assertEqual(self._texts(), ["A 的定稿"])
        revision = self.state.snapshot()["revision"]

        changed = self.state.reset_after_meeting()

        self.assertTrue(changed, "清掉本场字幕必须算一次状态变化")
        self.assertEqual(self._texts(), [])
        self.assertGreater(self.state.snapshot()["revision"], revision)

        self._start(B)
        self.state.add_caption({"speaker": "小泰", "text": "B 的定稿", "t": 2001})
        self.assertEqual(self._texts(), ["B 的定稿"])
        self.assertEqual(self.state.recent_captions(), [
            {"t": 2001, "speaker": "小泰", "text": "B 的定稿", "final": True},
        ])

    def test_new_meeting_identity_clears_previous_captions_even_without_reset(self):
        self._start(A)
        self.state.add_caption({"speaker": "小泰", "text": "A 定稿", "t": 1001, "final": True})
        self.state.add_caption({"speaker": "你", "text": "A 未完句", "t": 1002, "final": False})

        # 同节目会话（同一个 program_session_id）换到新会议实例 B。
        self._start(B, session=SAME_PROGRAMME)
        self.assertEqual(self._texts(), [])

        self.state.add_caption({"speaker": "小泰", "text": "B 定稿", "t": 2001, "final": True})
        self.assertEqual(self._texts(), ["B 定稿"])

    def test_closed_boundary_clears_immediately_for_new_viewers(self):
        self._start(A)
        self.state.add_caption({"speaker": "小泰", "text": "A 的定稿", "t": 1001})
        self._close(A)
        self.assertEqual(self._texts(), [])
        # 收尾清场后幂等：没有残留内容就不必再 bump。
        self.assertFalse(self.state.reset_after_meeting())

    def test_scoped_reset_of_old_meeting_keeps_new_meeting_captions(self):
        self._start(A)
        self.state.add_caption({"speaker": "小泰", "text": "A 的定稿", "t": 1001})
        self._start(B)
        self.state.add_caption({"speaker": "小泰", "text": "B 的定稿", "t": 2001})

        # 迟到的 A 收尾 watcher 不能把已开始的 B 字幕清掉。
        self.assertFalse(self.state.reset_after_meeting(meeting_instance=A))
        self.assertEqual(self._texts(), ["B 的定稿"])

    def test_late_old_caption_and_translation_cannot_enter_new_meeting(self):
        self._start(A)
        self.state.add_caption({
            "speaker": "小泰", "text": "A 的定稿", "t": 1001, "final": True,
            "meeting_instance": A,
        })
        self.state.reset_after_meeting()
        self._start(B)
        self.state.add_caption({
            "speaker": "小泰", "text": "B 的定稿", "t": 2001, "final": True,
            "meeting_instance": B,
        })

        # 显式带旧场实例归属的迟到字幕直接拒绝。
        self.assertFalse(self.state.add_caption({
            "speaker": "小泰", "text": "A 迟到句", "t": 1002,
            "meeting_instance": A,
        }))
        # 旧 JS 没带实例字段时，同 t 的晚到译文按退役字幕拒绝。
        self.assertFalse(self.state.add_caption({
            "speaker": "小泰", "text": "A 的定稿", "t": 1001, "final": True,
            "translation": "A final", "lang": "en", "translation_unavailable": False,
        }))
        # 同文案的新场译文仍按当前场基础句合并。
        self.assertTrue(self.state.add_caption({
            "speaker": "小泰", "text": "B 的定稿", "t": 2001, "final": True,
            "translation": "B final", "lang": "en", "translation_unavailable": False,
        }))
        self.assertEqual(self._texts(), ["B 的定稿"])
        self.assertEqual(self.state.recent_captions()[-1]["translation"], "B final")

    def test_late_old_close_update_cannot_overwrite_or_clear_new_meeting(self):
        self.state.update_meeting({
            "running": True, "state": "discussing", "instance_id": B,
            "program_session_id": B, "started_at": 3_000_000,
        })
        self.state.add_caption({"speaker": "小泰", "text": "B 的定稿", "t": 2001})
        # 迟到心跳携带更早的 started_at，也不能把当前 B 覆盖回 A。
        self.state.update_meeting({
            "running": True, "state": "discussing", "instance_id": A,
            "program_session_id": A, "started_at": 1_000_000,
        })
        # 迟到的 A 结束上报不得把当前 B 改成 closed/清掉 B 字幕。
        self._close(A)
        snap = self.state.snapshot()
        self.assertEqual(snap["meeting"]["instance_id"], B)
        self.assertTrue(snap["meeting"]["running"])
        self.assertEqual(self._texts(), ["B 的定稿"])

    def test_restart_never_restores_previous_live_captions(self):
        self._start(A)
        self.state.add_caption({"speaker": "小泰", "text": "A 定稿", "t": 1001})
        # 模拟旧 state.json 残留（add_caption 本身不必每次刷盘）。
        self.state.save_state()
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        raw["captions"]["recent"] = [{
            "t": 1001, "speaker": "小泰", "text": "A 定稿", "final": True,
        }]
        self.state_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

        restarted = ShowState(str(self.state_path), str(self.audit_path))
        self.assertEqual(self._texts(restarted), [])
        self.assertEqual(restarted.recent_captions(), [])

    def test_audit_history_is_kept_when_live_captions_are_cleared(self):
        self._start(A)
        self.state.add_caption({"speaker": "小泰", "text": "A 定稿", "t": 1001})
        self.state.reset_after_meeting()
        actions = [item["action"] for item in self.state.audit_items(limit=20)]
        self.assertIn("meeting_end_reset", actions)
        on_disk = [json.loads(line) for line in self.audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertIn("meeting_end_reset", [item["action"] for item in on_disk])


class CaptionWatcherScopeTest(unittest.IsolatedAsyncioTestCase):
    async def test_delayed_watcher_for_old_meeting_does_not_clear_new_captions(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = ShowState(str(Path(tmp.name) / "state.json"), str(Path(tmp.name) / "audit.jsonl"))

        class Bridge:
            _media_hold = None
            pushed = 0

            async def push_state(self):
                self.pushed += 1
                return True

        state.update_meeting({"running": True, "state": "discussing",
                              "instance_id": A, "program_session_id": SAME_PROGRAMME})
        state.add_caption({"speaker": "小泰", "text": "A 定稿", "t": 1001,
                           "meeting_instance": A})
        state.update_meeting({"running": True, "state": "discussing",
                              "instance_id": B, "program_session_id": SAME_PROGRAMME})
        state.add_caption({"speaker": "小泰", "text": "B 定稿", "t": 2001,
                           "meeting_instance": B})

        cleared = await show_routes._clear_meeting_show(
            state, Bridge(), meeting_instance=A)

        self.assertFalse(cleared)
        self.assertEqual([item["text"] for item in state.snapshot()["captions"]["recent"]],
                         ["B 定稿"])


class CaptionScopeFrontendContractTest(unittest.TestCase):
    def test_stage_scripts_tag_captions_with_meeting_instance(self):
        web = Path(__file__).resolve().parents[1] / "web" / "assets" / "js"
        for name in ("show-agent.js", "stage-control.js"):
            text = (web / name).read_text(encoding="utf-8")
            self.assertIn("captionMeetingScope", text, name)
            self.assertIn("meeting_instance", text, name)


class CaptionViewerHelloIsolationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state_path = Path(self._tmp.name) / "state.json"
        self.audit_path = Path(self._tmp.name) / "audit.jsonl"
        self.app = web.Application()
        self.state = show_routes.setup_show_routes(
            self.app, state_path=str(self.state_path), audit_path=str(self.audit_path))
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()
        self._websockets = []
        self.addAsyncCleanup(self._close_client)

    async def _close_client(self):
        for ws in self._websockets:
            if not ws.closed:
                await ws.close()
        await self.client.close()

    async def _viewer_hello(self):
        ws = await self.client.ws_connect(
            "/api/show/ws?role=viewer&page=index", headers=STAGE_WS_HEADERS)
        self._websockets.append(ws)
        hello = await ws.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        return ws, hello["data"]["state"]

    async def _stage(self):
        ws = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index", headers=STAGE_WS_HEADERS)
        self._websockets.append(ws)
        await ws.receive_json(timeout=2)
        await ws.send_json({"type": "hello", "data": {
            "page": "index.html", "sessionid": "sid-stage", "conn": "connected",
            "viewport": {"width": 1920, "height": 1080},
        }})
        return ws

    async def _caption(self, stage_ws, data):
        await stage_ws.send_json({"type": "caption", "data": data})
        for _ in range(100):
            if self.state.snapshot()["captions"]["recent"] or data.get("meeting_instance") not in (None, B):
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.02)

    async def test_viewer_hello_and_reconnect_only_see_current_meeting_captions(self):
        stage = await self._stage()
        self.state.update_meeting({
            "running": True, "state": "discussing", "instance_id": A,
            "program_session_id": SAME_PROGRAMME, "started_at": 1_000_000,
        })
        await self._caption(stage, {
            "speaker": "小泰", "text": "A final", "t": 1001, "final": True,
            "meeting_instance": A,
        })
        await self._caption(stage, {
            "speaker": "你", "text": "A 未完句", "t": 1002, "final": False,
            "meeting_instance": A,
        })
        self.assertTrue(self.state.reset_after_meeting(meeting_instance=A))

        self.state.update_meeting({
            "running": True, "state": "discussing", "instance_id": B,
            "program_session_id": SAME_PROGRAMME, "started_at": 3_000_000,
        })
        await self._caption(stage, {
            "speaker": "小泰", "text": "B final", "t": 2001, "final": True,
            "meeting_instance": B,
        })

        ws, first = await self._viewer_hello()
        self.assertEqual([item["text"] for item in first["captions"]["recent"]],
                         ["B final"])
        await ws.close()
        # 重新连接/新只读观众初始化也只看 B；A 的迟到字幕/译文不复活。
        await self._caption(stage, {
            "speaker": "小泰", "text": "A final", "t": 1001, "final": True,
            "translation": "A late", "lang": "en", "translation_unavailable": False,
        })
        ws2, second = await self._viewer_hello()
        self.assertEqual([item["text"] for item in second["captions"]["recent"]],
                         ["B final"])

    async def test_viewer_hello_after_close_does_not_carry_ended_meeting_captions(self):
        stage = await self._stage()
        self.state.update_meeting({
            "running": True, "state": "discussing", "instance_id": A,
            "program_session_id": A, "started_at": 1_000_000,
        })
        await self._caption(stage, {
            "speaker": "小泰", "text": "A 定稿", "t": 1001, "final": True,
            "meeting_instance": A,
        })
        self.state.update_meeting({
            "running": False, "state": "closed", "instance_id": A,
            "program_session_id": A, "ended_at": 2_000_000,
        })
        _, hello = await self._viewer_hello()
        self.assertEqual(hello["captions"]["recent"], [])
        self.assertEqual(hello["meeting"]["state"], "closed")


if __name__ == "__main__":
    unittest.main()
