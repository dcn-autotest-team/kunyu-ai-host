"""llm_response 朗读预算集成：超过预算不送 TTS，但完整回答落盘可查。"""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import llm
from host import last_chat


class _Avatar:
    def __init__(self):
        self.opt = SimpleNamespace(llm_provider="dashscope", llm_model="fake")
        self.spoken = []

    def put_msg_txt(self, text, datainfo=None):
        self.spoken.append(text)


class _FakeClient:
    def __init__(self, text):
        self.chat = SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kwargs: iter([
                SimpleNamespace(choices=[SimpleNamespace(
                    delta=SimpleNamespace(content=text))]),
                SimpleNamespace(choices=[]),
            ])))


class LlmBudgetIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "last.json"
        self.env = mock.patch.dict(os.environ,
                                   {"HOST_LAST_CHAT_PATH": str(self.path)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_over_budget_speaks_less_but_writes_full_text(self):
        sentence = "这是一段用于测试朗读预算的说明，应该按句子切开。"
        text = sentence * 20  # ~500 chars
        avatar = _Avatar()
        with mock.patch.object(llm, "_llm_client", return_value=_FakeClient(text)), \
                mock.patch.object(llm, "_llm_model", return_value="fake"), \
                mock.patch.object(llm, "MAX_CHAT_SPEECH_CHARS", 120), \
                mock.patch.object(llm, "thinking_off_extra_body", return_value=None):
            llm.llm_response("测试", avatar, {"kind": "manual"})
        spoken = "".join(avatar.spoken)
        self.assertLessEqual(len(spoken), 120)
        self.assertIn("测试朗读预算", spoken)
        data = last_chat.read_last_chat()
        self.assertEqual(data["text"], text)
        self.assertEqual(data["spoken_chars"], len(spoken))
        self.assertTrue(data["capped"])


if __name__ == "__main__":
    unittest.main()
