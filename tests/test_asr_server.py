"""Remote Qwen3-ASR adapter: WAV packaging, request contract, retry and health."""
import importlib.util
import io
import sys
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer


REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "server" / "asr_server.py"


class FakeLogger:
    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def exception(self, *args, **kwargs):
        pass


def load_asr_server():
    """Import server/asr_server.py with a silent logger (no repo log files)."""
    fake_utils = types.ModuleType("utils")
    fake_logger_module = types.ModuleType("utils.logger")
    fake_logger_module.logger = FakeLogger()
    module_name = f"asr_server_under_test_{id(object())}"
    spec = importlib.util.spec_from_file_location(module_name, MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"utils": fake_utils, "utils.logger": fake_logger_module}):
        spec.loader.exec_module(module)
    return module


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload


class FakeRequests(types.ModuleType):
    def __init__(self, responses):
        super().__init__("requests")
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class ASRWebSocketTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module = load_asr_server()
        app = web.Application()
        app.router.add_get("/asr", self.module.asr_websocket_handler)
        self.http = TestClient(TestServer(app))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)

    async def test_duplicate_end_does_not_repeat_inference(self):
        with patch.object(self.module, "_run_inference", return_value=("ok", 0, 0)) as infer:
            async with self.http.ws_connect("/asr") as ws:
                await ws.send_json([])
                for _ in range(2):
                    await ws.send_json({"is_speaking": True})
                    await ws.send_bytes(bytes(641))
                    await ws.send_json({"is_speaking": False})
                    await ws.send_json({"is_speaking": False})
                    self.assertEqual((await ws.receive_json(timeout=2))["text"], "ok")
                self.assertEqual(infer.call_count, 2)
                self.assertEqual(infer.call_args.args[0].size, 320)

    async def test_buffer_limit_applies_across_websocket_frames(self):
        with patch.object(self.module, "MAX_AUDIO_BYTES", 1024):
            async with self.http.ws_connect("/asr") as ws:
                await ws.send_json({"is_speaking": True})
                await ws.send_bytes(bytes(1024))
                await ws.send_bytes(bytes(2))
                result = await ws.receive(timeout=2)
                self.assertEqual(result.type, WSMsgType.CLOSE)
                self.assertEqual(result.data, 1009)

    async def test_empty_segment_returns_empty_without_inference(self):
        with patch.object(self.module, "_run_inference") as infer:
            async with self.http.ws_connect("/asr") as ws:
                await ws.send_json({"is_speaking": True})
                await ws.send_json({"is_speaking": False})
                data = await ws.receive_json(timeout=2)
        self.assertEqual(data["text"], "")
        self.assertTrue(data["is_final"])
        self.assertNotIn("error", data)
        infer.assert_not_called()

    async def test_inference_failure_keeps_session_usable(self):
        outcomes = [RuntimeError("remote down"), ("恢复", 0, 0)]

        def fake_infer(*args):
            item = outcomes.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        with patch.object(self.module, "_run_inference", side_effect=fake_infer):
            async with self.http.ws_connect("/asr") as ws:
                for _ in range(2):
                    await ws.send_json({"is_speaking": True})
                    await ws.send_bytes(bytes(641))
                    await ws.send_json({"is_speaking": False})
                first = await ws.receive_json(timeout=2)
                second = await ws.receive_json(timeout=2)
        # 单次失败只影响这一句，不能把整场 ASR 打挂。
        self.assertEqual(first["text"], "")
        self.assertIn("error", first)
        self.assertTrue(first["is_final"])
        self.assertEqual(second["text"], "恢复")


class PcmToWavTest(unittest.TestCase):
    def test_pcm_to_wav_keeps_rate_and_length(self):
        module = load_asr_server()
        audio = np.zeros(1600, dtype=np.float32)
        data = module._pcm_to_wav_bytes(audio, 16000)
        with wave.open(io.BytesIO(data), "rb") as w:
            self.assertEqual(w.getnchannels(), 1)
            self.assertEqual(w.getsampwidth(), 2)
            self.assertEqual(w.getframerate(), 16000)
            self.assertEqual(w.getnframes(), 1600)

    def test_nan_and_inf_audio_are_sanitized(self):
        module = load_asr_server()
        audio = np.array([np.nan, np.inf, -np.inf, 0.5], dtype=np.float32)
        data = module._pcm_to_wav_bytes(audio, 16000)
        with wave.open(io.BytesIO(data), "rb") as w:
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        # NaN/Inf 不能变成 int16 未定义值（旧实现会刷 warning 并写出脏样本）。
        self.assertEqual(list(pcm), [0, 32767, -32767, int(0.5 * 32767)])


class RemoteInferenceTest(unittest.TestCase):
    def test_success_returns_text_latency_and_duration(self):
        module = load_asr_server()
        fake = FakeRequests([FakeResponse(payload={"text": "  你好，鲲语。  "})])
        audio = np.zeros(1600, dtype=np.float32)
        with patch.dict(sys.modules, {"requests": fake}):
            text, inference_ms, duration = module._run_inference(audio, 16000, True)

        self.assertEqual(text, "你好，鲲语。")
        self.assertGreaterEqual(inference_ms, 0)
        self.assertAlmostEqual(duration, 0.1)
        url, kwargs = fake.calls[0]
        self.assertTrue(url.endswith("/v1/audio/transcriptions"))
        self.assertEqual(kwargs["data"]["model"], module.ASR_MODEL)
        self.assertEqual(kwargs["data"]["language"], module.ASR_LANGUAGE)
        self.assertEqual(kwargs["files"]["file"][0], "speech.wav")

    def test_retry_then_success(self):
        module = load_asr_server()
        fake = FakeRequests([RuntimeError("down"), FakeResponse(payload={"text": "ok"})])
        audio = np.zeros(1600, dtype=np.float32)
        with patch.dict(sys.modules, {"requests": fake}):
            text, _, _ = module._run_inference(audio, 16000, False)
        self.assertEqual(text, "ok")
        self.assertEqual(len(fake.calls), 2)

    def test_persistent_failure_raises_after_retries(self):
        module = load_asr_server()
        fake = FakeRequests([RuntimeError("down")] * (module.ASR_RETRY + 1))
        audio = np.zeros(1600, dtype=np.float32)
        with patch.dict(sys.modules, {"requests": fake}):
            with self.assertRaises(RuntimeError):
                module._run_inference(audio, 16000, False)
        self.assertEqual(len(fake.calls), module.ASR_RETRY + 1)

    def test_non_200_is_retried_and_reported(self):
        module = load_asr_server()
        fake = FakeRequests([FakeResponse(status_code=503, text="busy")] * (module.ASR_RETRY + 1))
        audio = np.zeros(1600, dtype=np.float32)
        with patch.dict(sys.modules, {"requests": fake}):
            with self.assertRaises(RuntimeError):
                module._run_inference(audio, 16000, False)
        self.assertEqual(len(fake.calls), module.ASR_RETRY + 1)

    def test_timeout_is_bounded_by_total_budget(self):
        module = load_asr_server()
        fake = FakeRequests([RuntimeError("down"), FakeResponse(payload={"text": "ok"})])
        audio = np.zeros(1600, dtype=np.float32)
        with patch.dict(sys.modules, {"requests": fake}):
            module._run_inference(audio, 16000, False)
        connect_timeout, read_timeout = fake.calls[0][1]["timeout"]
        # 本地 ASR 客户端只等 30s；单次请求的 connect+read 不能超出总预算。
        self.assertLessEqual(connect_timeout, 2)
        self.assertLessEqual(read_timeout, module.ASR_TIMEOUT)
        self.assertLessEqual(module.ASR_TOTAL_TIMEOUT, 30)

    def test_total_budget_stops_retries(self):
        module = load_asr_server()
        module.ASR_RETRY = 5
        module.ASR_TOTAL_TIMEOUT = 12
        fake = FakeRequests([RuntimeError("down")] * 10)
        clock = {"t": 0.0}

        def perf_counter():
            clock["t"] += 5.0
            return clock["t"]

        fake_time = types.SimpleNamespace(
            perf_counter=perf_counter, sleep=lambda seconds: None
        )
        audio = np.zeros(1600, dtype=np.float32)
        with patch.object(module, "time", fake_time), \
             patch.dict(sys.modules, {"requests": fake}):
            with self.assertRaises(RuntimeError):
                module._run_inference(audio, 16000, False)
        # 预算耗尽后不再重试：不让客户端等过 30s 才超时。
        self.assertEqual(len(fake.calls), 1)


class RemoteHealthTest(unittest.TestCase):
    def test_health_ok(self):
        module = load_asr_server()
        fake = FakeRequests([FakeResponse(status_code=200)])
        with patch.dict(sys.modules, {"requests": fake}):
            self.assertTrue(module.remote_health()["ok"])

    def test_health_failure_is_reported_not_raised(self):
        module = load_asr_server()
        fake = FakeRequests([RuntimeError("down")])
        with patch.dict(sys.modules, {"requests": fake}):
            result = module.remote_health()
        self.assertFalse(result["ok"])
        self.assertIn("error", result)


if __name__ == "__main__":
    unittest.main()
