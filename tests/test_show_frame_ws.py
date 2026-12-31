"""``GET /api/show/frame/ws``：协议、30fps、去重、fps 夹紧、鉴权、并发与释放。

本地 aiohttp TestServer；帧源用真实 ``StageFrameSource``/``ShowState``，不连
8010/150、不启浏览器、不触发任何推理。
"""
import asyncio
import base64
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image
from aiohttp import WSMsgType, WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import frame_source, frame_ws
from server.frame_source import StageFrameSource
from server.show_routes import setup_show_routes

# #900：无 Origin 的脚本/测试客户端须显式声明身份。
WS_HEADERS = {"X-Kunyu-Stage": "1"}


def _jpeg(ts) -> bytes:
    return b"\xff\xd8\xff\xe0" + str(ts).encode()


def _jpeg_blob(size, color=(12, 34, 56)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG", quality=85)
    return buffer.getvalue()


def _frame(size=(720, 1280)) -> np.ndarray:
    frame = np.zeros((size[0], size[1], 3), dtype=np.uint8)
    frame[:, :] = (20, 40, 60)
    return frame


class FrameWsProtocolTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # 每个用例独立帧源，避免进程级 live 帧串台。
        self.frame_patch = patch.object(frame_source, "SOURCE", StageFrameSource(fps=30))
        self.frame_patch.start()
        self.app = web.Application()
        self.frame = None
        self.streaming = 0
        self.server = frame_ws.setup(self.app, self._authorized, self._pick,
                                     on_client=self._client_change)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.frame_patch.stop()

    def _pick(self):
        return self.frame

    def _client_change(self, on):
        self.streaming += 1 if on else -1

    @staticmethod
    def _authorized(request, ws=False):
        token = os.environ.get("KUNYU_CONTROL_TOKEN", "")
        if not token:
            return True
        return (request.query.get("token") == token
                or request.headers.get("X-Control-Token") == token)

    def _set(self, ts, blob=None, size=(640, 360), source="render"):
        self.frame = (blob or _jpeg(ts), int(ts), tuple(size), source)

    async def _first(self, query=""):
        ws = await self.client.ws_connect(frame_ws.PATH + query,
                                          headers=WS_HEADERS)
        hello = await ws.receive_json()
        text = await ws.receive()
        self.assertEqual(text.type, WSMsgType.TEXT)
        msg = await ws.receive()
        self.assertEqual(msg.type, WSMsgType.BINARY)
        return ws, hello, json.loads(text.data)["ts"], msg.data

    async def test_first_message_fields_and_jpeg(self):
        self._set(41)
        ws, hello, ts, blob = await self._first()
        self.assertEqual(hello, {"fps": 30.0, "width": 640, "height": 360,
                                 "source": "render", "tsPerFrame": True})
        self.assertEqual(ts, 41)
        self.assertTrue(blob.startswith(b"\xff\xd8"))
        await ws.close()

    async def test_fps_is_clamped_to_one_through_thirty(self):
        self._set(41)
        for query, expect in (("?fps=0", 1.0), ("?fps=-7", 1.0),
                              ("?fps=99", 30.0), ("?fps=abc", 30.0),
                              ("", 30.0)):
            ws = await self.client.ws_connect(frame_ws.PATH + query,
                                              headers=WS_HEADERS)
            hello = await ws.receive_json()
            self.assertEqual(hello["fps"], expect, query)
            await ws.close()
        self._set(42)
        ws, hello, _ts, _ = await self._first("?fps=7")
        self.assertEqual(hello["fps"], 7.0)
        await ws.close()

    async def test_same_ts_is_never_resent(self):
        self._set(100)
        ws, _hello, first_ts, _blob = await self._first()
        self.assertEqual(first_ts, 100)
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(ws.receive(), 0.25)
        self.assertGreater(self.server.deduped, 0)
        self._set(101)
        text = await asyncio.wait_for(ws.receive(), 1.0)
        self.assertEqual(text.type, WSMsgType.TEXT)
        self.assertEqual(json.loads(text.data), {"ts": 101})
        msg = await asyncio.wait_for(ws.receive(), 1.0)
        self.assertEqual(msg.type, WSMsgType.BINARY)
        self.assertEqual(msg.data, _jpeg(101))
        await ws.close()

    async def test_ts_is_one_to_one_with_jpeg(self):
        self._set(900)
        ws, _hello, first_ts, first_blob = await self._first()
        self.assertEqual((first_ts, first_blob), (900, _jpeg(900)))
        for ts in (901, 902):
            self._set(ts)
            text = await asyncio.wait_for(ws.receive(), 1.0)
            self.assertEqual(text.type, WSMsgType.TEXT)
            self.assertEqual(json.loads(text.data), {"ts": ts})
            image = await asyncio.wait_for(ws.receive(), 1.0)
            self.assertEqual(image.type, WSMsgType.BINARY)
            self.assertEqual(image.data, _jpeg(ts))
        self.assertEqual(self.server.ts_sent, 3)
        self.assertEqual(self.server.ts_sent, self.server.frames_sent)
        await ws.close()

    async def test_thirty_fps_intervals(self):
        stop = threading.Event()

        def produce():
            seq = 400
            target = time.monotonic()
            while not stop.is_set():
                target += 1.0 / 30
                delay = target - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                seq += 1
                self.frame = (_jpeg(seq), seq, (640, 360), "render")

        thread = threading.Thread(target=produce, daemon=True)
        self._set(399)
        thread.start()
        try:
            ws = await self.client.ws_connect(frame_ws.PATH,
                                              headers=WS_HEADERS)
            await ws.receive_json()
            loop = asyncio.get_running_loop()
            pairs, pending, end = [], None, loop.time() + 0.7
            while loop.time() < end:
                msg = await asyncio.wait_for(ws.receive(), 0.25)
                if msg.type == WSMsgType.TEXT:
                    pending = json.loads(msg.data)["ts"]
                    continue
                self.assertEqual(msg.type, WSMsgType.BINARY)
                self.assertIsNotNone(pending)
                pairs.append((pending, loop.time()))
                pending = None
            await ws.close()
        finally:
            stop.set()
            thread.join(1)
        stamps = [stamp for _ts, stamp in pairs]
        self.assertGreaterEqual(len(stamps), 10, stamps)
        ts_values = [ts for ts, _stamp in pairs]
        self.assertEqual(ts_values, sorted(set(ts_values)))
        gaps = sorted((b - a) * 1000 for a, b in zip(stamps, stamps[1:]))
        self.assertGreaterEqual(gaps[len(gaps) // 2], 20)
        self.assertLessEqual(gaps[len(gaps) // 2], 70)

    async def test_disconnect_releases_slot_and_encode_rate(self):
        self._set(300)
        ws = await self.client.ws_connect(frame_ws.PATH, headers=WS_HEADERS)
        await ws.receive_json()
        await ws.receive()
        self.assertEqual(self.server.connections, 1)
        self.assertEqual(self.streaming, 1)
        await ws.close()
        for _ in range(100):
            if self.server.connections == 0 and self.streaming == 0:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(self.server.connections, 0)
        self.assertEqual(self.streaming, 0)
        ws2, _hello, _ts, _blob = await self._first()
        self.assertEqual(self.server.connections, 1)
        await ws2.close()

    async def test_no_frame_source_reports_and_closes(self):
        ws = await self.client.ws_connect(frame_ws.PATH, headers=WS_HEADERS)
        text = await ws.receive()
        self.assertEqual(text.type, WSMsgType.TEXT)
        self.assertEqual(json.loads(text.data), {"error": "no_frame_source"})
        closing = await ws.receive()
        self.assertEqual(closing.type, WSMsgType.CLOSE)
        self.assertEqual(closing.data, frame_ws.CLOSE_NO_SOURCE)
        self.assertEqual(closing.extra, "no_frame_source")
        self.assertEqual(ws.close_code, frame_ws.CLOSE_NO_SOURCE)
        for _ in range(100):
            if self.streaming == 0:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(self.streaming, 0)

    async def test_concurrency_limit_returns_503(self):
        self.server.max_clients = 1
        self._set(500)
        ws = await self.client.ws_connect(frame_ws.PATH, headers=WS_HEADERS)
        await ws.receive_json()
        with self.assertRaises(WSServerHandshakeError) as caught:
            await self.client.ws_connect(frame_ws.PATH, headers=WS_HEADERS)
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(self.server.rejected_busy, 1)
        await ws.close()

    async def test_control_token_required_when_configured(self):
        with patch.dict(os.environ, KUNYU_CONTROL_TOKEN="fixture-only"):
            ws = await self.client.ws_connect(frame_ws.PATH)
            text = await ws.receive()
            self.assertEqual(text.type, WSMsgType.TEXT)
            self.assertEqual(json.loads(text.data)["message"], "invalid control token")
            closing = await ws.receive()
            self.assertEqual(closing.type, WSMsgType.CLOSE)
            self.assertEqual(ws.close_code, 4401)
            self._set(600)
            ok = await self.client.ws_connect(frame_ws.PATH + "?token=fixture-only")
            hello = await ok.receive_json()
            self.assertEqual(hello["source"], "render")
            await ok.close()

    async def test_stage_frame_is_normalized_once_for_many_clients(self):
        blob = _jpeg_blob((270, 480))
        self._set(700, blob=blob, size=(480, 270), source="stage")
        ws, hello, ts, frame = await self._first()
        self.assertEqual(ts, 700)
        self.assertEqual((hello["width"], hello["height"]), (640, 360))
        self.assertEqual(hello["source"], "stage")
        with Image.open(io.BytesIO(frame)) as image:
            self.assertEqual(image.size, (640, 360))
        self.assertEqual(self.server.fanout.normalized, 1)
        ws2, hello2, _ts2, frame2 = await self._first()
        self.assertEqual(self.server.fanout.normalized, 1)  # 共用同一份转码
        self.assertEqual(frame2, frame)
        await ws.close()
        await ws2.close()


class FrameSourceSemanticsTest(unittest.IsolatedAsyncioTestCase):
    """舞台帧 → 渲染旁路 → 待机静帧的优先级与 source/stage.mode 字段。"""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {"KUNYU_DATA_ROOT": str(self.root)},
                              clear=False)
        self.env.start()
        self.source = StageFrameSource(fps=30)
        self.source_patch = patch.object(frame_source, "SOURCE", self.source)
        self.source_patch.start()
        self.app = web.Application()
        self.state = setup_show_routes(
            self.app,
            state_path=str(self.root / "state.json"),
            audit_path=str(self.root / "audit.jsonl"),
        )
        self.app["opt"] = SimpleNamespace(avatar_id="a36", render_url="")
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.source_patch.stop()
        self.env.stop()
        self.tmp.cleanup()

    def _write_still(self):
        path = self.root / "avatars" / "a36" / "stage.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_jpeg_blob((360, 640)))

    async def _hello(self):
        ws = await self.client.ws_connect(frame_ws.PATH, headers=WS_HEADERS)
        return ws, await ws.receive_json()

    async def test_none_source_http_404_ws_4404_and_mode_none(self):
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "none")
        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.status, 404)
        ws, hello = await self._hello()
        self.assertEqual(hello, {"error": "no_frame_source"})
        await ws.close()

    async def test_render_live_frame_source_names_lowband(self):
        self.assertTrue(self.source.observe(_frame()))
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "lowband")
        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.headers["X-Frame-Source"], "live")
        ws, hello = await self._hello()
        self.assertEqual(hello["source"], "render")
        self.assertEqual((hello["width"], hello["height"]), (640, 360))
        await ws.close()

    async def test_stage_frame_wins_and_keeps_http_header(self):
        raw = _jpeg_blob((270, 480))
        ts = int(time.time() * 1000)
        self.state.set_frame({"jpeg": base64.b64encode(raw).decode("ascii"),
                              "w": 480, "h": 270, "ts": ts})
        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.status, 200)
        self.assertNotIn("X-Frame-Source", resp.headers)
        ws, hello = await self._hello()
        self.assertEqual(hello["source"], "stage")
        await ws.close()

    async def test_stale_or_background_stage_frame_uses_render_live(self):
        raw = _jpeg_blob((270, 480))
        self.source.observe(_frame())
        stale_ts = int(time.time() * 1000) - 10000
        self.state.set_frame({"jpeg": base64.b64encode(raw).decode("ascii"),
                              "w": 480, "h": 270, "ts": stale_ts},
                             now_ms=int(time.time() * 1000) - 10000)
        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["X-Frame-Source"], "live")
        fresh_ts = int(time.time() * 1000)
        self.state.set_frame({"jpeg": base64.b64encode(raw).decode("ascii"),
                              "w": 480, "h": 270, "ts": fresh_ts})
        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.status, 200)
        self.assertNotIn("X-Frame-Source", resp.headers)
        # 舞台页在后台/最小化：即使刚回传的帧也跳过（Chrome 可能回传黑帧）。
        self.state.update_stage_status({"viewport": {"visible": False, "width": 1920, "height": 1080}})
        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["X-Frame-Source"], "live")

    async def test_still_frame_without_render_session(self):
        self._write_still()
        # 待机静帧只占位，不是新鲜低带宽画面证据。
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "none")
        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.headers["X-Frame-Source"], "avatar-still")
        ws, hello = await self._hello()
        self.assertEqual(hello["source"], "still")
        await ws.close()


if __name__ == "__main__":
    unittest.main()
