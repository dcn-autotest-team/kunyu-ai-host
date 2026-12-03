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
