"""Markdown 清洗回归：正文不变，只去掉会引发 TTS 打结的标记。"""
import sys
import unittest

sys.path.insert(0, ".")

from tts.base_tts import BaseTTS, VISUAL_SPOKEN_FALLBACK, caption_text, clean_tts_text


class CleanTtsTextTest(unittest.TestCase):
    def test_removes_bold_markers(self):
        self.assertEqual(
            clean_tts_text("特别适合那些**需要高频重复**的会议场景。"),
            "特别适合那些需要高频重复的会议场景。",
        )

    def test_removes_heading_and_quote_prefix(self):
        self.assertEqual(clean_tts_text("## 方案\n> 重点内容"), "方案。重点内容。")

    def test_removes_backticks_and_strikethrough(self):
        self.assertEqual(clean_tts_text("执行 `ls -l` 与 ~~旧的~~ 命令"), "执行 ls -l 与 旧的 命令。")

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
        self.assertEqual(msg[0], "需要重复。")
        self.assertEqual(msg[1]["_display_text"], "**需要**重复")
        self.assertEqual(msg[1]["k"], "v")

    def test_caption_text_normalizes_display_markup(self):
        # lower-third 是纯文本；原文仍由 host_log 保留，不再把 ** 原样上屏
        self.assertEqual(caption_text("需要重复", {"_display_text": "**需要**重复"}), "需要重复")
        self.assertEqual(caption_text("需要重复", {}), "需要重复")

    def test_diagram_uses_alt_summary_and_keeps_caption_labels(self):
        # 展示通道保留原文；语音/字幕用短 alt 摘要，不念框线
        text = "关键功能模块：\n┌──────────────┐\n│ AI会议主持人架构 │\n└──────────────┘"
        self.assertEqual(
            clean_tts_text(text), "关键功能模块包括：AI会议主持人架构。详见侧栏。"
        )
        self.assertEqual(
            caption_text("x", {"_display_text": text}), "关键功能模块：AI会议主持人架构"
        )

    def test_table_summary_and_caption(self):
        table = "| 项目 | 状态 |\n| --- | --- |\n| 权限 | 完成 |"
        self.assertEqual(
            clean_tts_text(table),
            "表格列有项目、状态；第一行是权限，完成。详见侧栏。",
        )
        self.assertEqual(
            caption_text("x", {"_display_text": table}), "表格：项目、状态 · 权限，完成"
        )

    def test_mermaid_and_vertical_flow_become_spoken_sequence(self):
        mermaid = "```mermaid\ngraph TD\n A[会议开始] --> B[语音识别]\n B --> C[数字人渲染]\n```"
        self.assertEqual(
            clean_tts_text(mermaid),
            "流程是：会议开始，然后语音识别，然后数字人渲染。详见侧栏。",
        )
        flow = "会议开始\n↓\n语音识别\n↓\n数字人渲染"
        self.assertEqual(
            clean_tts_text(flow),
            "流程是：会议开始，然后语音识别，然后数字人渲染。详见侧栏。",
        )

    def test_mixed_prose_and_code_keeps_prose(self):
        text = "结论：项目进展正常。\n```python\nprint('hi')\n```\n下一步看风险。"
        self.assertEqual(
            clean_tts_text(text),
            "结论：项目进展正常。这里有一段 Python 代码，详见侧栏。下一步看风险。",
        )

    def test_unparseable_diagram_falls_back_and_caption_is_empty(self):
        # fail-closed：标签过少/过杂时不猜，固定 fallback；原文仍在 host_log
        code = "```mermaid\ngraph TD\nA-->B\n```"
        self.assertEqual(clean_tts_text(code), VISUAL_SPOKEN_FALLBACK)
        self.assertEqual(caption_text("x", {"_display_text": code}), "流程图见侧栏")

    def test_caption_text_strips_box_drawing(self):
        text = "关键功能模块：\n┌──┐\n│ AI会议主持人架构 │\n└──┘"
        out = caption_text("x", {"_display_text": text})
        self.assertNotIn("┌", out)
        self.assertNotIn("│", out)
        self.assertIn("关键功能模块", out)
        self.assertIn("AI会议主持人架构", out)

    def test_code_fence_with_brace_only_info_string_does_not_crash(self):
        # info string 为 "{}" / "{ }" 时 strip("{}") 后为空，旧实现 split()[0] 会
        # IndexError 打断整句播报。回归：不抛异常、退回通用“代码”摘要。
        for info in ("{}", "{ }", " { } "):
            text = "看这段：\n```%s\nx=1\n```\n完。" % info
            self.assertIn("代码", clean_tts_text(text))


if __name__ == "__main__":
    unittest.main()
