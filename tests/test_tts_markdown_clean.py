"""Markdown 清洗回归：正文不变，只去掉会引发 TTS 打结的标记。"""
import sys
import unittest

sys.path.insert(0, ".")

from tts.base_tts import BaseTTS, caption_text, clean_tts_text


class CleanTtsTextTest(unittest.TestCase):
    def test_removes_bold_markers(self):
        self.assertEqual(
            clean_tts_text("特别适合那些**需要高频重复**的会议场景。"),
            "特别适合那些需要高频重复的会议场景。",
        )

    def test_removes_heading_and_quote_prefix(self):
        self.assertEqual(clean_tts_text("## 方案\n> 重点内容"), "方案\n重点内容")

    def test_removes_backticks_and_strikethrough(self):
        self.assertEqual(clean_tts_text("执行 `ls -l` 与 ~~旧的~~ 命令"), "执行 ls -l 与 旧的 命令")

    def test_keeps_plain_text_untouched(self):
        text = "近期重点项目整体进展顺利，测试环境已经搭建完成。"
        self.assertEqual(clean_tts_text(text), text)

    def test_put_msg_txt_queues_cleaned_text_and_keeps_display_text(self):
        tts = BaseTTS.__new__(BaseTTS)
        import threading
        from queue import Queue
        tts.msgqueue = Queue()
        tts._queue_lock = threading.Lock()
        tts._generation = 0
        tts.put_msg_txt("**需要**重复", {"k": "v"})
        msg, _ = tts.msgqueue.get_nowait()
        self.assertEqual(msg[0], "需要重复")
        self.assertEqual(msg[1]["_display_text"], "**需要**重复")
        self.assertEqual(msg[1]["k"], "v")

    def test_caption_text_prefers_display_text(self):
        self.assertEqual(caption_text("需要重复", {"_display_text": "**需要**重复"}), "**需要**重复")
        self.assertEqual(caption_text("需要重复", {}), "需要重复")


if __name__ == "__main__":
    unittest.main()
