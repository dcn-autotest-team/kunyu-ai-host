"""服务端帧源兜底：/api/show/frame 在舞台无回传时给 JPEG，不碰渲染服务。

覆盖：舞台帧优先、live 旁路帧（ts 前进）、2–5fps 节流、形象包待机静帧、
什么来源都没有时明确 404、编码失败不抛到路由。
"""
import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import frame_source
from server.frame_source import StageFrameSource
from server.show_routes import setup_show_routes


def _frame(h=720, w=1280, color=(20, 40, 60)):
    frame = np.zeros((h, w, 3), dtype=np.uint8)
    frame[:, :] = color
    return frame


def _write_stage(path: Path, size=(1280, 720)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (12, 34, 56)).save(path, "JPEG", quality=85)


def _is_jpeg(blob: bytes) -> bool:
    return bool(blob) and blob.startswith(b"\xff\xd8")


class StageFrameSourceTest(unittest.TestCase):
    def test_rate_limit_keeps_one_encode_per_interval(self):
        clock = [0.0]
        source = StageFrameSource(fps=3, clock=lambda: clock[0])
        for _ in range(10):
            source.observe(_frame(), now=clock[0])
        self.assertEqual(source.offers, 10)
        self.assertEqual(source.encoded, 1)
        self.assertTrue(_is_jpeg(source.live()[0]))
        clock[0] = 1.0 / 3 + 0.01
        self.assertTrue(source.observe(_frame(color=(9, 9, 9))))
        self.assertEqual(source.encoded, 2)

    def test_streaming_encodes_every_offered_frame_until_the_last_client_leaves(self):
        clock = [0.0]
        source = StageFrameSource(fps=3, clock=lambda: clock[0])
        source.stream(True)
        for i in range(5):
            clock[0] += 0.002
            self.assertTrue(source.observe(_frame(color=(i, i, i))))
        self.assertEqual(source.encoded, 5)
        source.stream(False)
        self.assertFalse(source.observe(_frame()))  # 最后一个客户端离开后回到节流
        clock[0] += 0.5
        self.assertTrue(source.observe(_frame()))
        self.assertEqual(source.encoded, 6)

    def test_fps_env_is_clamped_to_2_5(self):
        with patch.dict(os.environ, {"SHOW_FRAME_FALLBACK_FPS": "0.5"}, clear=False):
            self.assertEqual(frame_source.fallback_fps(), 2.0)
        with patch.dict(os.environ, {"SHOW_FRAME_FALLBACK_FPS": "30"}, clear=False):
            self.assertEqual(frame_source.fallback_fps(), 5.0)
        with patch.dict(os.environ, {"SHOW_FRAME_FALLBACK_FPS": "nope"}, clear=False):
            self.assertEqual(frame_source.fallback_fps(), 3.0)

    def test_encode_failure_does_not_raise_or_replace_live(self):
        source = StageFrameSource(fps=5)
        self.assertFalse(source.observe("not-a-frame"))
        self.assertIsNone(source.live())

    def test_live_expires_after_ttl(self):
        source = StageFrameSource(fps=5, ttl_ms=1000)
        source._live = (b"\xff\xd8old", int(time.time() * 1000) - 5000, (640, 360))
        self.assertIsNone(source.live())
        source._live = (b"\xff\xd8new", int(time.time() * 1000), (640, 360))
        self.assertEqual(source.live()[0][:2], b"\xff\xd8")

    def test_still_is_cached_by_path_and_mtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_stage(root / "avatars" / "a36" / "stage.jpg")
            with patch.dict(os.environ, {"KUNYU_DATA_ROOT": str(root)}, clear=False):
                source = StageFrameSource(fps=3)
                first = source.still("a36")
                self.assertTrue(_is_jpeg(first[0]))
                self.assertEqual(first[2], (640, 360))
                second = source.still("a36")
                self.assertIs(second, first)          # 命中缓存，不重复读盘/编码
                self.assertEqual(source.still("../a36"), None)
                self.assertEqual(source.still("missing"), None)


class ShowFrameFallbackTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _write_stage(self.root / "avatars" / "a36" / "stage.jpg")
        self._env = patch.dict(os.environ, {"KUNYU_DATA_ROOT": str(self.root)},
                               clear=False)
        self._env.start()
        self.source = StageFrameSource(fps=3)
        self._patch = patch.object(frame_source, "SOURCE", self.source)
        self._patch.start()
        self.app = web.Application()
        self.state = setup_show_routes(
            self.app,
            state_path=str(self.root / "state.json"),
            audit_path=str(self.root / "audit.jsonl"),
        )
        self.app["opt"] = SimpleNamespace(avatar_id="a36", render_url="",
                                          model="remote_m150")
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self._patch.stop()
        self._env.stop()
        self._tmp.cleanup()

    async def test_stage_frame_still_wins(self):
        raw = b"\xff\xd8\xff\xe0" + b"stage-jpeg" * 20
        import base64
        stamp = int(time.time() * 1000)
        self.state.set_frame({"jpeg": base64.b64encode(raw).decode("ascii"),
                              "w": 480, "h": 270, "ts": stamp})
        self.source.observe(_frame())
        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.status, 200)
        self.assertEqual(await resp.read(), raw)
        self.assertEqual(resp.headers["X-Frame-Ts"], str(stamp))
        self.assertNotIn("X-Frame-Source", resp.headers)

    async def test_mirror_revalidates_jpeg_bytes_even_at_the_same_timestamp(self):
        import base64
        url = "/api/show/frame"
        stamp = int(time.time() * 1000)

        def push(raw):
            self.assertTrue(self.state.set_frame({
                "jpeg": base64.b64encode(raw).decode("ascii"), "ts": stamp, "w": 640, "h": 360,
            }))

        raw = b"\xff\xd8" + b"frame" * 64
        push(raw)
        first = await self.client.get(url)
        self.assertEqual(await first.read(), raw)
        params = {"since_hash": first.headers["X-Frame-Hash"]}
        same = await self.client.get(url, params=params)
        self.assertEqual(same.status, 204)
        self.assertEqual(await same.read(), b"")
        self.assertEqual(same.headers["X-Frame-Ts"], str(stamp))
        push(raw + b"new")
        changed = await self.client.get(url, params=params)
        self.assertEqual(await changed.read(), raw + b"new")
        self.assertNotEqual(changed.headers["X-Frame-Hash"], first.headers["X-Frame-Hash"])
        legacy = await self.client.get("/api/show/frame")
        self.assertEqual(await legacy.read(), raw + b"new")

    async def test_stage_frame_freshness_uses_server_receipt_clock(self):
        import base64
        now = int(time.time() * 1000)
        fresh = b"\xff\xd8\xff\xe0" + b"fresh" * 40
        self.assertTrue(self.state.set_frame({
            "jpeg": base64.b64encode(fresh).decode("ascii"),
            "w": 480, "h": 270, "ts": now - 100_000,  # skewed slow device clock
        }, now_ms=now))
        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.status, 200)
        self.assertEqual(await resp.read(), fresh)
        self.assertNotIn("X-Frame-Source", resp.headers)
        self.assertEqual(resp.headers["X-Frame-Ts"], str(now - 100_000))
        # A fast device clock must not keep a frame fresh after 6s without receipt.
        stale = b"\xff\xd8\xff\xe0" + b"stale" * 40
        self.assertTrue(self.state.set_frame({
            "jpeg": base64.b64encode(stale).decode("ascii"),
            "w": 480, "h": 270, "ts": now + 10_000,
        }, now_ms=now - 7_000))
        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["X-Frame-Source"], "avatar-still")
        self.assertNotEqual(await resp.read(), stale)

    async def test_same_millisecond_still_switch_revalidates_but_same_frame_dedupes(self):
        green = self.root / "avatars" / "a37" / "stage.jpg"
        green.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (1280, 720), (1, 255, 2)).save(green, "JPEG", quality=85)
        red = self.root / "avatars" / "a36" / "stage.jpg"
        base_ns = 1_700_000_000_000_000_000
        os.utime(red, ns=(base_ns + 100, base_ns + 100))
        os.utime(green, ns=(base_ns + 200, base_ns + 200))
        first = await self.client.get("/api/show/frame")
        self.assertEqual(first.status, 200)
        red_bytes = await first.read()
        stamp = first.headers["X-Frame-Ts"]
        for _ in range(9):
            same = await self.client.get("/api/show/frame", params={"since_ts": stamp})
            self.assertEqual(same.status, 204)
            self.assertEqual(await same.read(), b"")
        self.app["opt"].avatar_id = "a37"
        changed = await self.client.get("/api/show/frame", params={"since_ts": stamp})
        self.assertEqual(changed.status, 200)
        green_bytes = await changed.read()
        self.assertNotEqual(green_bytes, red_bytes)
        self.assertNotEqual(changed.headers["X-Frame-Ts"], stamp)
        cached = await self.client.get(
            "/api/show/frame", headers={"If-None-Match": changed.headers["ETag"]})
        self.assertEqual(cached.status, 304)
        self.assertEqual(await cached.read(), b"")

    async def test_live_frame_fallback_advances_ts(self):
        self.assertTrue(self.source.observe(_frame(), now=0.0))
        first = await self.client.get("/api/show/frame")
        self.assertEqual(first.status, 200)
        self.assertEqual(first.content_type, "image/jpeg")
        self.assertEqual(first.headers["Cache-Control"], "no-store")
        self.assertEqual(first.headers["X-Frame-Source"], "live")
        self.assertEqual(first.headers["X-Frame-Width"], "640")
        self.assertEqual(first.headers["X-Frame-Height"], "360")
        self.assertTrue(_is_jpeg(await first.read()))
        time.sleep(0.01)
        self.source.observe(_frame(color=(1, 2, 3)))
        second = await self.client.get("/api/show/frame")
        self.assertEqual(second.status, 200)
        self.assertGreater(int(second.headers["X-Frame-Ts"]),
                           int(first.headers["X-Frame-Ts"]))

    async def test_still_fallback_without_any_render_session(self):
        resp = await self.client.get("/api/show/frame")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["X-Frame-Source"], "avatar-still")
        self.assertEqual(resp.headers["X-Frame-Width"], "640")
        self.assertTrue(_is_jpeg(await resp.read()))
        stamp = Path(self.root / "avatars" / "a36" / "stage.jpg").stat().st_mtime_ns
        self.assertEqual(resp.headers["X-Frame-Ts"], str(int(stamp // 1000000)))

    async def test_no_source_at_all_is_explicit_404(self):
        app = web.Application()
        setup_show_routes(app, state_path=str(self.root / "state2.json"),
                          audit_path=str(self.root / "audit2.jsonl"))
        app["opt"] = SimpleNamespace(avatar_id="", render_url="")
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            resp = await client.get("/api/show/frame")
            body = await resp.text()
        finally:
            await client.close()
        self.assertEqual(resp.status, 404)
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        self.assertEqual(resp.headers["X-Frame-Source"], "none")
        self.assertEqual(body, "no frame yet")


if __name__ == "__main__":
    unittest.main()
