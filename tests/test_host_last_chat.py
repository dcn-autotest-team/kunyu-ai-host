"""最近 chat 回答落盘/读取（“超出朗读预算只显示”）。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from host import last_chat


class LastChatTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "chat" / "last.json"
        self.env = mock.patch.dict(os.environ,
                                   {"HOST_LAST_CHAT_PATH": str(self.path)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_write_and_read_roundtrip(self):
        self.assertTrue(last_chat.write_last_chat(
            "介绍项目", "## 最近回答\n\n| 项目 | 状态 |\n| --- | --- |\n| 联调 | 完成 |",
            spoken_chars=600, capped=True))
        data = last_chat.read_last_chat()
        self.assertIn("联调", data["text"])
        self.assertEqual(data["chars"], len(data["text"]))
        self.assertEqual(data["spoken_chars"], 600)
        self.assertTrue(data["capped"])
        self.assertEqual(data["prompt"], "介绍项目")

    def test_missing_or_corrupt_file_is_empty(self):
        last_chat.write_last_chat("x", "", capped=False)
        self.assertEqual(last_chat.read_last_chat(), {})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("not json", encoding="utf-8")
        self.assertEqual(last_chat.read_last_chat(), {})
        self.path.write_text(json.dumps({"text": ""}), encoding="utf-8")
        self.assertEqual(last_chat.read_last_chat(), {})


if __name__ == "__main__":
    unittest.main()
