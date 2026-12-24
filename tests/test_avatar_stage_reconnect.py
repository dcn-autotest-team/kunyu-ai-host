"""换形象后舞台立刻重建媒体会话的回归。

形象热切换会关掉旧的 WebRTC 会话。隐藏的舞台标签页不一定会马上自己发现
（帧看门狗只在可见时运行），现场就会停在旧形象上，直到有人切回那个标签页。
因此切换成功后由服务端主动给舞台下发 ``avatar_reconnect``：

- ``StageBridge.request_reconnect`` 下发命令并等待 ack，不改节目状态、不占租约；
- ``avatar_routes._reconnect_stage_after_switch`` 只在 Show Control 注册了舞台
  桥时调用，旧链路（``?show_control=0``）安静跳过。
"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web

from server import avatar_routes
from server.show_routes import SHOW_STAGE, SHOW_STATE, StageBridge
from server.show_state import ShowState


class FakeStageWS:
    """只要 send_json/closed 的最小舞台 WS。"""

    def __init__(self):
        self.sent = []
        self.closed = False

    async def send_json(self, payload):
        self.sent.append(payload)


class _BridgeFixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.state = ShowState(state_path=str(base / "state.json"),
                               audit_path=str(base / "audit.jsonl"))
        self.bridge = StageBridge(self.state)
        self.ws = FakeStageWS()


class RequestReconnectTest(_BridgeFixture):
    async def test_sends_avatar_reconnect_and_waits_for_ack(self):
        self.assertTrue(await self.bridge.attach(self.ws, page="index.html"))
        task = asyncio.create_task(self.bridge.request_reconnect(reason="avatar_switch"))
        for _ in range(100):
            if self.ws.sent:
                break
            await asyncio.sleep(0.01)
        self.assertTrue(self.ws.sent, "舞台没有收到重连命令")
        message = self.ws.sent[0]
        self.assertEqual(message["type"], "command")
        self.assertEqual(message["action"], "avatar_reconnect")
        self.assertEqual(message["args"], {"reason": "avatar_switch"})
        self.assertEqual(message["revision"], self.state.snapshot()["revision"])
        self.bridge.resolve_ack({"id": message["id"], "ok": True, "effect_ms": 4})
        result = await task
        self.assertTrue(result["delivered"])
        self.assertTrue(result["acked"])

    async def test_offline_stage_is_silently_skipped(self):
        result = await self.bridge.request_reconnect()
        self.assertFalse(result["delivered"])
        self.assertIsNone(result["error"])

    async def test_request_reconnect_does_not_touch_programme(self):
        await self.bridge.attach(self.ws, page="index.html")
        before = self.state.snapshot()
        task = asyncio.create_task(self.bridge.request_reconnect(reason="avatar_switch"))
        for _ in range(100):
            if self.ws.sent:
                break
            await asyncio.sleep(0.01)
        self.bridge.resolve_ack({"id": self.ws.sent[0]["id"], "ok": True})
        await task
        after = self.state.snapshot()
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(after["program"], before["program"])


class ReconnectAfterSwitchTest(_BridgeFixture):
    async def test_calls_registered_bridge(self):
        app = web.Application()
        app[SHOW_STAGE] = self.bridge
        with patch.object(self.bridge, "request_reconnect",
                          new=AsyncMock(return_value={"acked": True})) as mocked:
            result = await avatar_routes._reconnect_stage_after_switch(app)
        # ack 成功即停：只应调用一次（带 timeout），并回报 attempt。
        mocked.assert_awaited_once()
        kwargs = mocked.await_args.kwargs
        self.assertEqual(kwargs.get("reason"), "avatar_switch")
        self.assertIn("timeout", kwargs)
        self.assertEqual(result, {"acked": True, "attempt": 1})

    async def test_skips_when_show_control_disabled(self):
        app = web.Application()
        self.assertEqual(await avatar_routes._reconnect_stage_after_switch(app), {})

    async def test_skips_when_show_state_has_no_media_intent(self):
        app = web.Application()
        app[SHOW_STAGE] = self.bridge
        app[SHOW_STATE] = self.state
        with patch.object(self.bridge, "request_reconnect",
                          new=AsyncMock(return_value={"acked": True})) as mocked:
            result = await avatar_routes._reconnect_stage_after_switch(app)
        self.assertEqual(result, {})
        mocked.assert_not_awaited()

    async def test_bridge_failure_does_not_raise(self):
        app = web.Application()
        app[SHOW_STAGE] = self.bridge
        with patch.object(self.bridge, "request_reconnect",
                          new=AsyncMock(side_effect=RuntimeError("ws gone"))):
            result = await avatar_routes._reconnect_stage_after_switch(app)
        self.assertIn("ws gone", result["error"])


if __name__ == "__main__":
    unittest.main()
