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

    def test_transcribe_normalizes_kunyu_homophones(self):
        for raw, expected in (
            ("困雨，请问联调验收定在什么时候？", "鲲语，请问联调验收定在什么时候？"),
            ("困宇，请问联调验收定在什么时候？", "鲲语，请问联调验收定在什么时候？"),
            ("困宇请问联调验收定在什么时候？", "鲲语请问联调验收定在什么时候？"),
            ("昆雨，请介绍一下今天议程", "鲲语，请介绍一下今天议程"),
        ):
            with self.subTest(raw=raw):
                response = MagicMock(status_code=200)
                response.json.return_value = {"text": raw}
                with patch("host.qwen_asr.requests.post", return_value=response):
                    text = QwenASR(on_final=lambda text: None)._transcribe(b"wav-bytes")
                self.assertEqual(text, expected)

    def test_sensevoice_and_retry_paths_normalize_kunyu_homophones(self):
        from host.kuntai_asr import KuntaiASR

        response = MagicMock(status_code=200)
        response.json.return_value = {"text": "困雨，请问联调验收定在什么时候？"}
        with patch("host.kuntai_asr.requests.post", return_value=response):
            text = KuntaiASR(on_final=lambda text: None)._transcribe(b"wav-bytes")
        self.assertEqual(text, "鲲语，请问联调验收定在什么时候？")

        response.json.return_value = {"text": "困宇，请介绍一下今天议程"}
        with patch("host.qwen_asr.requests.post", return_value=response):
            text = QwenASR(on_final=lambda text: None)._retry_sensevoice(b"wav-bytes")
        self.assertEqual(text, "鲲语，请介绍一下今天议程")

    def test_kunyu_homophones_are_shared_between_asr_and_brain(self):
        from host.brain import HOST_NAMES
        from host.kuntai_asr import _NAME_FIXES, _fix_name
        from utils.presenter_identity import KUNYU_WAKE_ALIASES

        self.assertEqual(tuple(_NAME_FIXES), tuple(KUNYU_WAKE_ALIASES))
        for alias in ("困宇", "困雨", "困语", "昆雨", "坤雨", "坤语", "鲲雨"):
            self.assertIn(alias, _NAME_FIXES)
            self.assertIn(alias, HOST_NAMES)
            self.assertEqual(_fix_name(alias + "，请问"), "鲲语，请问")

    def test_fix_name_keeps_unrelated_text(self):
        from host.kuntai_asr import _fix_name

        for text in ("我有点困了，雨也下得挺大。",
                     "大家继续讨论，我补充一点数据权限的事。",
                     "困雨伞放在门口。",
                     "张困雨，请稍等。",
                     "困宇公司还没回复。"):
            with self.subTest(text=text):
                self.assertEqual(_fix_name(text), text)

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
