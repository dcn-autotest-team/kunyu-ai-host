"""Tracked backend input-validation regressions (no NPU, no live services).

D2: deploy/docker/asr/server.py -> 400 for empty/undecodable audio, valid
    audio and /asr/chunked still work after a rejection.
D3: deploy/docker/render/musetalk_server.py -> 400 for InputError, API 2
    continuity headers accepted, 500 reserved for internal failures.
D4: deploy/tts/melo/tts_srv.py -> blank text and non-positive/non-finite
    speed are rejected before synthesis.
"""
from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import math
import struct
import sys
import threading
import types
import unittest
import urllib.error
import urllib.request
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def wav_bytes(seconds: float = 0.5, rate: int = 16000) -> bytes:
    frames = b"".join(
        struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
        for i in range(int(seconds * rate))
    )
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return buf.getvalue()


class AsrValidationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.modules.setdefault("sherpa_onnx", types.ModuleType("sherpa_onnx"))
        cls.mod = load_module(
            "tracked_asr_server",
            ROOT / "deploy" / "docker" / "asr" / "server.py",
        )
        cls.mod._rec = cls.FakeRec()
        cls.mod._rec_lang[0] = "zh"

    class FakeRec:
        def create_stream(self):
            return AsrValidationTest.FakeStream()

        def decode_stream(self, stream):
            return None

    class FakeStream:
        class Result:
            text = "测试转写"
        result = Result()

        def accept_waveform(self, sr, y):
            return None

    class Upload:
        def __init__(self, data):
            self._data = data

        async def read(self):
            return self._data

    def test_load_audio_boundary(self):
        with self.assertRaises(ValueError):
            self.mod._load_audio(b"")
        with self.assertRaises(ValueError):
            self.mod._load_audio(b"not-audio")
        y, sr = self.mod._load_audio(wav_bytes())
        self.assertEqual(sr, 16000)
        self.assertEqual(len(y), 8000)

    def test_asr_rejects_then_valid_request_still_works(self):
        for raw in (b"", b"not-audio"):
            with self.assertRaises(self.mod.HTTPException) as caught:
                asyncio.run(self.mod.asr(self.Upload(raw), warm=False, lang=""))
            self.assertEqual(caught.exception.status_code, 400)
        resp = asyncio.run(self.mod.asr(self.Upload(wav_bytes()), warm=False, lang=""))
        payload = json.loads(resp.body)
        self.assertEqual(payload["text"], "测试转写")
        self.assertEqual(payload["audio_sec"], 0.5)

    def test_chunked_rejects_bad_input_and_bad_chunk(self):
        with self.assertRaises(self.mod.HTTPException) as caught:
            asyncio.run(self.mod.asr_chunked(self.Upload(b"not-audio"), chunk_sec=2.0))
        self.assertEqual(caught.exception.status_code, 400)
        for bad in (0, -1, float("nan")):
            with self.assertRaises(self.mod.HTTPException):
                asyncio.run(self.mod.asr_chunked(self.Upload(wav_bytes(2.0), ), chunk_sec=bad))
        resp = asyncio.run(self.mod.asr_chunked(self.Upload(wav_bytes(2.0)), chunk_sec=2.0))
        payload = json.loads(resp.body)
        self.assertEqual(payload["chunks" if "chunks" in payload else "wall_sec"] is not None, True)


class RenderValidationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fake = types.ModuleType("musetalk_api")
        cls.InputError = type("InputError", (ValueError,), {})

        def make_avatar_video(body, start_frame=0, audio_offset_ms=0):
            if body == b"bad":
                raise cls.InputError("bad audio")
            return b"\x00\x00\x00\x18ftypmp4", {
                "gen_ms": 1.0, "audio_sec": 0.2, "frames": 5,
                "start_frame": start_frame, "audio_offset_ms": audio_offset_ms,
            }

        fake.InputError = cls.InputError
        fake.AVATAR_ID = "wave_stage_man"
        fake.FPS = 25
        fake._st = {"load_sec": 1.0, "frames": [0] * 286}
        fake.make_avatar_video = make_avatar_video
        sys.modules["musetalk_api"] = fake
        cls.mod = load_module(
            "tracked_render_server",
            ROOT / "deploy" / "docker" / "render" / "musetalk_server.py",
        )
        cls.srv = cls.mod.ThreadingHTTPServer(("127.0.0.1", 0), cls.mod.H)
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.thread.join(timeout=3)
        sys.modules.pop("musetalk_api", None)

    def _post(self, path, body=b"", headers=None):
        req = urllib.request.Request(self.base + path, data=body, method="POST",
                                     headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def test_health_api2(self):
        with urllib.request.urlopen(self.base + "/health", timeout=5) as resp:
            payload = json.loads(resp.read())
        self.assertEqual(resp.status, 200)
        self.assertEqual(payload["api"], 2)
        self.assertEqual(payload["caps"], ["start_frame", "audio_offset_ms"])

    def test_errors_400_and_valid_continuity(self):
        status, _, _ = self._post("/render", b"bad", {"X-Render-Start-Frame": "0"})
        self.assertEqual(status, 400)
        status, _, _ = self._post("/render", b"x", {"X-Render-Audio-Offset-Ms": "41"})
        self.assertEqual(status, 400)
        status, headers, body = self._post(
            "/render?start_frame=25&audio_offset_ms=40", b"wave",
            {"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-Start-Frame"), "25")
        self.assertEqual(headers.get("X-Audio-Offset-Ms"), "40")
        self.assertTrue(body.startswith(b"\x00\x00\x00\x18ftyp"))
        # Rejection did not poison the keep-alive server.
        status, _, _ = self._post("/render", b"bad")
        self.assertEqual(status, 400)


class FallbackTtsValidationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.modules.setdefault("sherpa_onnx", types.ModuleType("sherpa_onnx"))
        cls.mod = load_module(
            "tracked_melo_tts",
            ROOT / "deploy" / "tts" / "melo" / "tts_srv.py",
        )

    def test_validate_request(self):
        for text in ("", "   ", "。", "\n"):
            with self.assertRaises(ValueError):
                self.mod.validate_request(text, 1.0)
        for speed in (0, -1, float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                self.mod.validate_request("你好", speed)
        self.assertEqual(self.mod.validate_request(" 你好 ", 1.0), "你好")

    def test_routes_reject_before_synthesis(self):
        for fn in (self.mod.tts, self.mod.tts_wav):
            with self.assertRaises(self.mod.HTTPException) as caught:
                asyncio.run(fn(self.mod.TTSReq(text="  ", speed=1.0)))
            self.assertEqual(caught.exception.status_code, 400)
            with self.assertRaises(self.mod.HTTPException):
                asyncio.run(fn(self.mod.TTSReq(text="你好", speed=0)))


if __name__ == "__main__":
    unittest.main()
