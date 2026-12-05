"""Unit tests for the optional Qwen3-ASR host backend."""
import unittest
from unittest.mock import MagicMock, patch

from host.qwen_asr import QwenASR


class QwenASRBackendTest(unittest.TestCase):
    def test_backend_label(self):
        asr = QwenASR(on_final=lambda text: None)
        self.assertEqual(asr.backend, "qwen3")
        self.assertEqual(asr.name, "ASR-Qwen3")

    def test_transcribe_uses_openai_endpoint(self):
        response = MagicMock(status_code=200)
        response.json.return_value = {"text": "  测试文本  "}
        with patch("host.qwen_asr.requests.post", return_value=response) as post:
            asr = QwenASR(on_final=lambda text: None)
            text = asr._transcribe(b"wav-bytes")
        self.assertEqual(text, "测试文本")
        post.assert_called_once()
        args, kwargs = post.call_args
        self.assertIn("/v1/audio/transcriptions", args[0])
        self.assertIn("model", kwargs["data"])

    def test_start_health_check_and_close(self):
        response = MagicMock(status_code=200)
        response.json.return_value = {"data": [{"id": "qwen3-asr"}]}
        with patch("host.qwen_asr.requests.get", return_value=response):
            asr = QwenASR(on_final=lambda text: None)
            asr.start()
        self.assertTrue(asr.connected)
        self.assertIsNone(asr.error)
        asr.close()


if __name__ == "__main__":
    unittest.main()
