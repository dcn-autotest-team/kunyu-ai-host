"""外挂采集 WS 被拒绝时：保留原因、等待并自动重连；会议开始后恢复推流。"""
import asyncio
import unittest

from aiohttp import web
from aiohttp.test_utils import TestServer

from capture_app.capture_app import ReconnectingPcmSocket


class RejectThenAcceptTest(unittest.IsolatedAsyncioTestCase):
    async def test_rejection_waits_and_auto_connects(self):
        events = []
        state = {"reject": True}
        received = []

        async def handler(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            if state["reject"]:
                await ws.send_json({"code": -1, "msg": "会议未开始"})
                await ws.close()
                return ws
            async for msg in ws:
                if msg.type == web.WSMsgType.BINARY:
                    received.append(bytes(msg.data))
                    if len(received) >= 3:
                        break
            await ws.close()
            return ws

        app = web.Application()
        app.router.add_get("/api/host/audio", handler)
        server = TestServer(app)
        await server.start_server()
        port = server.port

        sock = ReconnectingPcmSocket(
            "http://127.0.0.1:%d" % port,
            on_event=lambda e, f: events.append((e, dict(f))),
        )
        # 真实采集器在连接建立前就可能已有缓冲 PCM：一连上就发送，会和服务端
        # “发拒绝消息后立即关闭”竞态。这里预置帧，防止回归成误判断线。
        for _ in range(5):
            sock.send(b"\x00\x01" * 1600)
        sock.start()
        try:
            # 1) 会议未开始：服务端拒绝，采集器应保留原因并继续等待。
            for _ in range(50):
                await asyncio.sleep(0.1)
                if any(e == "rejected" for e, _ in events):
                    break
            self.assertTrue(any(e == "rejected" for e, _ in events), events)
            self.assertIn("会议未开始", sock.last_error or "")

            # 2) 会议开始：无需重启采集器，应自动连上并发送缓冲帧。
            state["reject"] = False
            for _ in range(100):
                await asyncio.sleep(0.1)
                # sent_frames can be counted just before the server consumes
                # the binary message; wait for both sides before asserting.
                if sock.connected and sock.sent_frames and received:
                    break

            self.assertTrue(sock.connected, events)
            self.assertGreaterEqual(sock.connections, 2, "拒绝后应自动重试")
            self.assertGreaterEqual(sock.sent_frames, 1, events)
            self.assertGreaterEqual(len(received), 1, "服务端应收到 PCM")
        finally:
            sock.stop()
            await server.close()


class TakeoverTest(unittest.IsolatedAsyncioTestCase):
    async def test_takeover_4001_stops_old_instance(self):
        events = []

        async def handler(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.close(code=4001, message=b"another capture client took over")
            return ws

        app = web.Application()
        app.router.add_get("/api/host/audio", handler)
        server = TestServer(app)
        await server.start_server()

        sock = ReconnectingPcmSocket(
            "http://127.0.0.1:%d" % server.port,
            on_event=lambda e, f: events.append((e, dict(f))),
        )
        sock.start()
        try:
            for _ in range(50):
                await asyncio.sleep(0.05)
                if any(f.get("fatal") for _, f in events):
                    break
        finally:
            sock.stop()
            await server.close()

        self.assertTrue(any(f.get("fatal") for _, f in events), events)
        self.assertEqual(sock.connections, 1, "被接管后不应再重连")
        self.assertEqual(sock.reconnects, 0, "被接管不应进入等待重连")
        self.assertIn("接管", sock.last_error or "")


if __name__ == "__main__":
    unittest.main()
