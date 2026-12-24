"""无 TURN 兜底：/api/show/audio WS 的旁路源、协议、限速、背压与鉴权。

本地 aiohttp TestServer + 假渲染线程推帧，不连 8010/150、不启浏览器。
"""
import asyncio
import hmac
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from aiohttp import WSMsgType, WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import show_audio
from server.show_audio import FRAME_BYTES, FRAME_SAMPLES, AudioServer, AudioTap
from server.show_routes import setup_show_routes

# #900：无 Origin 的脚本/测试客户端须显式声明身份。
WS_HEADERS = {"X-Kunyu-Stage": "1"}


def _frame(marker: int):
    return np.full(FRAME_SAMPLES, marker, dtype=np.int16)


def _sample(frame: bytes) -> int:
    return int(np.frombuffer(frame, dtype=np.int16)[0])


class AudioTapTest(unittest.TestCase):
    def test_only_20ms_int16_is_tapped(self):
        tap = AudioTap(capacity=4)
        self.assertTrue(tap.observe(_frame(1)))
        self.assertFalse(tap.observe(np.zeros(FRAME_SAMPLES - 1, dtype=np.int16)))
        # float32 的 320-sample 帧是 1280 字节，不能被当成 int16 直接送出去。
        self.assertFalse(tap.observe(np.zeros(FRAME_SAMPLES, dtype=np.float32)))
        self.assertTrue(tap.observe(b"\x01" * FRAME_BYTES))
        self.assertEqual(tap.latest_seq(), 2)
        self.assertEqual(tap.rejected, 2)

    def test_ring_is_bounded_and_counts_overwrite(self):
        tap = AudioTap(capacity=3)
        for i in range(5):
            tap.observe(_frame(i))
        self.assertEqual(tap.overwritten, 2)
        self.assertEqual(tap.stats()["buffered"], 3)
        data, next_seq, skipped = tap.take(1)
        self.assertEqual(skipped, 2)          # seq 1/2 已被环形缓冲覆盖
        self.assertEqual(next_seq, 4)
        self.assertEqual(_sample(data), 2)    # seq 3 的 marker
        self.assertEqual(len(data), FRAME_BYTES)

    def test_take_bounds_latency_to_max_lag(self):
        tap = AudioTap(capacity=20)
        for i in range(10):
            tap.observe(_frame(i))
        data, next_seq, skipped = tap.take(1, max_lag=3)
        self.assertEqual(skipped, 6)          # floor = 10 - 3 = 7
        self.assertEqual(next_seq, 8)
        self.assertEqual(_sample(data), 6)    # seq 7 的 marker
        data, next_seq, skipped = tap.take(8, max_lag=3)
        self.assertEqual((next_seq, skipped), (9, 0))  # 最新一帧不跳
        self.assertEqual(_sample(data), 7)

    def test_take_without_new_frame_is_underrun_not_error(self):
        tap = AudioTap(capacity=4)
        tap.observe(_frame(3))
        data, next_seq, skipped = tap.take(2)
        self.assertIsNone(data)
        self.assertEqual((next_seq, skipped), (2, 0))

    def test_fresh_needs_a_recent_programme_frame(self):
        clock = [0.0]
        tap = AudioTap(clock=lambda: clock[0])
        self.assertFalse(tap.fresh())
        tap.observe(_frame(0))
        self.assertTrue(tap.fresh())
        clock[0] = show_audio.LIVE_TTL_SEC + 0.1
        self.assertFalse(tap.fresh())


class ShowAudioRouteTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # 每个用例独立 tap，避免上一用例的帧让 404 / 并发判据串台。
        self.tap = AudioTap()
        self._tap_patch = patch.object(show_audio, "SOURCE", self.tap)
        self._tap_patch.start()
        self.app = web.Application()
        self.server = show_audio.setup(self.app, self._authorized)
        # 隔离进程级帧源：默认没有视频帧，节目活跃判据只看本用例推的 PCM；
        # 静默会议用例再显式打开 video_fresh。
        self.server.video_fresh = lambda: False
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self._tap_patch.stop()

    @staticmethod
    def _authorized(request, ws=False):
        # 与 show_routes._authorized 同判据：token 走 query 或 X-Control-Token。
        token = os.environ.get("KUNYU_CONTROL_TOKEN", "")
        if not token:
            return True
        provided = request.query.get("token") or request.headers.get(
            "X-Control-Token", "")
        return hmac.compare_digest(provided, token)

    async def _connect(self, path="/api/show/audio"):
        ws = await self.client.ws_connect(path, headers=WS_HEADERS)
        hello = await ws.receive_json()
        return ws, hello

    async def test_hello_json_precedes_first_pcm(self):
        self.tap.observe(_frame(7))
        ws, hello = await self._connect()
        self.assertEqual(hello["type"], "hello")
        self.assertEqual(hello["protocol"], "kunyu-show-audio-v1")
        self.assertEqual(hello["sampleRate"], 16000)
        self.assertEqual(hello["channels"], 1)
        self.assertEqual(hello["format"], "s16le")
        self.assertEqual(hello["frameSamples"], FRAME_SAMPLES)
        self.assertEqual(hello["frameMs"], 20)
        msg = await asyncio.wait_for(ws.receive(), 2)
        self.assertEqual(msg.type, WSMsgType.BINARY)
        self.assertEqual(len(msg.data), FRAME_BYTES)
        self.assertEqual(_sample(msg.data), 7)  # 旁路取的就是渲染线程这一帧
        await ws.close()

    async def test_frames_are_640_bytes_and_clock_paced(self):
        self.tap.observe(_frame(0))            # 让握手通过 3s 新鲜度判据
        ws, _ = await self._connect()
        started = time.monotonic()
        for _ in range(10):
            msg = await asyncio.wait_for(ws.receive(), 2)
            self.assertEqual(msg.type, WSMsgType.BINARY)
            self.assertEqual(len(msg.data), FRAME_BYTES)
        elapsed = time.monotonic() - started
        # 10 帧 = 200ms；一次性突发补发会明显短于这个下界。握手后的前几帧
        # 可能已在客户端队列里，所以只校验整段总时长，不看单帧间隔。
        self.assertGreaterEqual(elapsed, 0.14)
        self.assertLess(elapsed, 0.6)
        self.assertEqual(self.server.frames_sent, 1)
        self.assertGreaterEqual(self.server.silence_sent, 9)
        await ws.close()

    async def test_no_programme_audio_is_404(self):
        with self.assertRaises(WSServerHandshakeError) as caught:
            await self.client.ws_connect("/api/show/audio", headers=WS_HEADERS)
        self.assertEqual(caught.exception.status, 404)

    async def test_auth_rejection_closes_4401(self):
        self.tap.observe(_frame(1))
        with patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "secret"}, clear=False):
            ws = await self.client.ws_connect("/api/show/audio")
            first = await asyncio.wait_for(ws.receive_json(), 2)
            self.assertEqual(first["type"], "error")
            msg = await asyncio.wait_for(ws.receive(), 2)
            self.assertIn(msg.type, (WSMsgType.CLOSE, WSMsgType.CLOSED,
                                     WSMsgType.ERROR))
        self.assertEqual(ws.close_code, 4401)
        await ws.close()

    async def test_token_in_query_is_accepted(self):
        self.tap.observe(_frame(1))
        with patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "secret"}, clear=False):
            ws, hello = await self._connect("/api/show/audio?token=secret")
        self.assertEqual(hello["type"], "hello")
        await ws.close()

    async def test_silent_programme_keeps_connection_and_stops_fake_traffic(self):
        # 视频帧源新鲜 = 会议静默但渲染没停：不能因长时间无 PCM 断开。
        self.server.video_fresh = lambda: True
        self.server.idle_timeout = 0.3
        self.tap.observe(_frame(1))
        ws, _ = await self._connect()
        # 1 帧真实 PCM + 最多 10 帧（200ms）静音垫片，之后不再发空帧。
        for _ in range(11):
            msg = await asyncio.wait_for(ws.receive(), 1)
            self.assertEqual(msg.type, WSMsgType.BINARY)
            self.assertEqual(len(msg.data), FRAME_BYTES)
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(ws.receive(), 0.25)
        self.assertFalse(ws.closed)
        self.assertEqual(self.server.connections, 1)
        self.assertEqual(self.server.frames_sent, 1)
        self.assertEqual(self.server.silence_sent, 10)
        await ws.close()

    async def test_concurrency_limit_and_disconnect_release(self):
        self.server.max_clients = 1
        self.server.tap.observe(_frame(1))
        ws1, _ = await self._connect()
        with self.assertRaises(WSServerHandshakeError) as caught:
            await self.client.ws_connect("/api/show/audio", headers=WS_HEADERS)
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(self.server.rejected_busy, 1)
        await ws1.close()
        for _ in range(50):
            if self.server.connections == 0:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(self.server.connections, 0)
        ws2, _ = await self._connect()
        self.assertEqual(self.server.connections, 1)
        await ws2.close()

    async def test_idle_timeout_closes_1013(self):
        self.server.idle_timeout = 0.3
        self.server.tap.observe(_frame(1))
        ws, _ = await self._connect()
        code = None
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            msg = await asyncio.wait_for(ws.receive(), 2)
            if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                code = ws.close_code
                break
        self.assertEqual(code, 1013)
        await ws.close()


class _SlowWS:
    """假 WebSocket：发送慢/传输积压，用于确定性压发送侧背压。"""

    def __init__(self, delay=0.0, backlog=0):
        self.delay = delay
        self.closed = False
        self.sent = 0
        self.transport = SimpleNamespace(get_write_buffer_size=lambda: backlog)

    async def send_bytes(self, data):
        self.sent += 1
        if self.delay:
            await asyncio.sleep(self.delay)

    async def close(self, code=1000, message=b""):
        self.closed = True


class AudioBackpressureTest(unittest.IsolatedAsyncioTestCase):
    async def _run(self, server, ws, seconds):
        task = asyncio.create_task(server._stream(ws))
        await asyncio.sleep(seconds)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def test_slow_sender_skips_ticks_instead_of_bursting(self):
        server = AudioServer(tap=AudioTap(), idle_timeout=5.0,
                             video_fresh=lambda: False)
        for i in range(5):
            server.tap.observe(_frame(i))
        ws = _SlowWS(delay=0.09)
        await self._run(server, ws, 0.5)
        self.assertGreater(server.dropped_frames, 0)
        # 0.5s 最多约 5 次发送（0.09s 发送 + 20ms 时钟），而不是 25 帧突发。
        self.assertLessEqual(ws.sent, 7)

    async def test_transport_backlog_drops_frames_without_memory_growth(self):
        server = AudioServer(tap=AudioTap(), idle_timeout=5.0,
                             video_fresh=lambda: False)
        server.tap.observe(_frame(1))
        ws = _SlowWS(backlog=show_audio.MAX_PENDING_BYTES + 1)
        await self._run(server, ws, 0.12)
        self.assertEqual(ws.sent, 0)           # 积压未降就不继续写
        self.assertGreater(server.dropped_frames, 0)


class ShowRoutesRegistrationTest(unittest.IsolatedAsyncioTestCase):
    """用真实 setup_show_routes 挂载（不是只调 show_audio.setup）。"""

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tap = AudioTap()
        self._tap_patch = patch.object(show_audio, "SOURCE", self.tap)
        self._tap_patch.start()
        self.app = web.Application()
        setup_show_routes(
            self.app,
            state_path=str(Path(self._tmp.name) / "state.json"),
            audit_path=str(Path(self._tmp.name) / "audit.jsonl"),
        )
        self.server = self.app[show_audio.AUDIO_SERVER]
        self.server.video_fresh = lambda: False
        self.tap.observe(_frame(3))
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self._tap_patch.stop()
        self._tmp.cleanup()

    async def test_show_routes_mounts_get_audio(self):
        ws = await self.client.ws_connect("/api/show/audio", headers=WS_HEADERS)
        hello = await ws.receive_json()
        self.assertEqual(hello["type"], "hello")
        self.assertEqual(hello["frameSamples"], FRAME_SAMPLES)
        msg = await asyncio.wait_for(ws.receive(), 2)
        self.assertEqual(msg.type, WSMsgType.BINARY)
        self.assertEqual(len(msg.data), FRAME_BYTES)
        self.assertEqual(_sample(msg.data), 3)
        await ws.close()


class OutputTapWiringTest(unittest.TestCase):
    def test_webrtc_output_taps_pcm_before_player(self):
        from streamout import webrtc
        tap = AudioTap(capacity=4)
        with patch.object(show_audio, "SOURCE", tap):
            output = webrtc.WebRTCOutput()
            self.assertFalse(output.push_audio_frame(
                np.zeros(FRAME_SAMPLES, dtype=np.int16)))
        self.assertEqual(tap.latest_seq(), 1)
        self.assertEqual(tap.stats()["buffered"], 1)


if __name__ == "__main__":
    unittest.main()
