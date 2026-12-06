"""Adversarial gate for speech/caption normalisation.

These cases are deliberately hostile: box-drawing diagrams, ASCII art,
Markdown tables, code fences (including Mermaid/PlantUML/SVG), HTML, LaTeX,
partial reveal markers, bidi/zero-width controls, emoji, XSS-ish text, long
labels and mixed prose+visual answers.  The gate fails if anything visual or
markup-like reaches TTS or the lower-third caption.
"""
from __future__ import annotations

import random
import threading
import unittest
from queue import Queue

from tests.speech_corpus import CORPUS, FUZZ_SEPARATORS, FUZZ_TOKENS
from tts.base_tts import BaseTTS, VISUAL_SPOKEN_FALLBACK, caption_text, clean_tts_text

VISUAL_RE = r"[\u2500-\u257F\u2580-\u259F\u2190-\u21FF\u25A0-\u25FF]"
CONTROL_RE = r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
FORBIDDEN = ("```", "~~~", "**", "|", "-->", "->>", "<script", "<svg", "<div", "<table", "$", "#", "{", "}", "[", "]", "＃", "＊", "＄")


class SpeechGateTest(unittest.TestCase):
    def assert_clean(self, src: str):
        spoken = clean_tts_text(src)
        caption = caption_text(src, {"_display_text": src})
        for label, out in (("speech", spoken), ("caption", caption)):
            self.assertNotRegex(out, VISUAL_RE, label)
            self.assertNotRegex(out, CONTROL_RE, label)
            for token in FORBIDDEN:
                self.assertNotIn(token, out, f"{label}: {token}")
        return spoken, caption

    def test_known_alt_outputs(self):
        box = "关键功能模块：\n┌──────────────┐\n│ AI会议主持人架构 │\n└──────────────┘"
        self.assertEqual(
            clean_tts_text(box), "关键功能模块包括：AI会议主持人架构。详见侧栏。"
        )
        self.assertEqual(
            caption_text("x", {"_display_text": box}), "关键功能模块：AI会议主持人架构"
        )
        table = "| 项目 | 状态 |\n| --- | --- |\n| 权限 | 完成 |"
        self.assertEqual(
            clean_tts_text(table), "表格列有项目、状态；第一行是权限，完成。详见侧栏。"
        )
        mermaid = "```mermaid\ngraph TD\n A[会议开始] --> B[语音识别]\n B --> C[数字人渲染]\n```"
        self.assertEqual(
            clean_tts_text(mermaid), "流程是：会议开始，然后语音识别，然后数字人渲染。详见侧栏。"
        )

    def test_box_variants_never_leak(self):
        cases = [
            "┏━━━━━━━━┓\n┃ 模块 A ┃\n┗━━━━━━━━┛",
            "╔════════╗\n║ 模块 B ║\n╚════════╝",
            "┌────────┐\n│ 模块 C │\n│ 模块 D │\n└────────┘",
            "+----------+\n| 模块 E   |\n+----------+",
            "模块 F\n ↓\n模块 G\n ↓\n模块 H",
        ]
        for src in cases:
            self.assert_clean(src)

    def test_ascii_art_without_labels_falls_back(self):
        art = "     /\\\n    /  \\\n   /____\\\n  /      \\"
        spoken, caption = self.assert_clean(art)
        self.assertEqual(spoken, VISUAL_SPOKEN_FALLBACK)

    def test_table_variants_never_leak_pipes(self):
        cases = [
            "| 项目 | 状态 | 负责人 |\n| --- | --- | --- |\n| A | 完成 | 张三 |\n| B | 进行中 | 李四 |",
            "| 只有一列 |\n| --- |\n| 值 |",
            "| 项目 |\n| --- |",
        ]
        for src in cases:
            self.assert_clean(src)
            self.assertNotIn("|", clean_tts_text(src))

    def test_code_fences_all_languages_are_not_read(self):
        cases = [
            "```python\nprint('secret')\n```",
            "```bash\nrm -rf /tmp/demo\n```",
            "```json\n{\"password\": \"x\"}\n```",
            "```html\n<script>alert(1)</script>\n```",
            "```svg\n<svg><rect/></svg>\n```",
            "```plantuml\n@startuml\nA -> B\n@enduml\n```",
            "```graphviz\ndigraph G { A -> B; }\n```",
            "```\nplain code\n```",
        ]
        for src in cases:
            spoken, caption = self.assert_clean(src)
            self.assertNotIn("print(", spoken)
            self.assertNotIn("rm -rf", spoken)
            self.assertNotIn("password", spoken)
            self.assertNotIn("alert", spoken)

    def test_unclosed_code_fence_is_announced_not_read(self):
        src = "```python\nprint('x')\n"
        spoken, _ = self.assert_clean(src)
        self.assertEqual(spoken, "这里有一段代码，详见侧栏。")

    def test_html_and_svg_are_not_spoken(self):
        cases = [
            "<svg><rect width='10' height='10'/></svg>",
            "<div style='color:red'>结论：正常</div><svg><circle/></svg>",
            "<table><tr><td>A</td></tr></table>",
            "<script>alert(1)</script>",
        ]
        for src in cases:
            spoken, caption = self.assert_clean(src)
            self.assertNotIn("<", spoken)
            self.assertNotIn("<", caption)

    def test_latex_is_not_read_as_dollar(self):
        for src in ("结论是 $E=mc^2$。", "公式：$$\\frac{1}{2}$$"):
            spoken, caption = self.assert_clean(src)
            self.assertNotIn("$", spoken)
            self.assertNotIn("\\frac", spoken)

    def test_partial_reveal_markers_are_removed(self):
        for src in ("一度以为必死。\n-", "一度以为必死。\n##", "一度以为必死。\n> ", "一度以为必死。\n```"):
            spoken, caption = self.assert_clean(src)
            self.assertIn("一度以为必死", spoken)
            self.assertNotIn("```", caption)

    def test_mixed_prose_keeps_text_and_summarises_block(self):
        src = "结论：项目进展正常。\n```python\nprint('hi')\n```\n下一步看风险。"
        spoken, caption = self.assert_clean(src)
        self.assertIn("结论：项目进展正常", spoken)
        self.assertIn("下一步看风险", spoken)
        self.assertIn("Python", spoken)
        self.assertIn("结论：项目进展正常", caption)

    def test_long_labels_fall_back(self):
        src = "结构：\n┌──────────────┐\n│ " + "很长" * 25 + " │\n└──────────────┘"
        spoken, _ = self.assert_clean(src)
        self.assertEqual(spoken, VISUAL_SPOKEN_FALLBACK)

    def test_bidi_zero_width_emoji_are_stripped(self):
        src = "结论\u202e正常\u200b\u200d🗡️"
        spoken, caption = self.assert_clean(src)
        self.assertNotIn("\u202e", spoken)
        self.assertNotIn("🗡", spoken)
        self.assertNotIn("\u202e", caption)

    def test_large_ascii_art_is_bounded(self):
        src = ("┌────┐\n│ 模块 │\n└────┘\n" * 200)
        spoken, caption = self.assert_clean(src)
        self.assertLess(len(spoken), 300)
        self.assertLess(len(caption), 300)

    def test_plain_prose_is_untouched(self):
        src = "近期重点项目整体进展顺利，测试环境已经搭建完成。"
        self.assertEqual(clean_tts_text(src), src)
        self.assertEqual(caption_text(src, {"_display_text": src}), src)

    def test_put_msg_txt_keeps_original_display_text(self):
        box = "关键功能模块：\n┌──┐\n│ AI会议主持人架构 │\n└──┘"
        tts = BaseTTS.__new__(BaseTTS)
        tts.msgqueue = Queue()
        tts._queue_lock = threading.Lock()
        tts._generation = 0
        tts.put_msg_txt(box, {"kind": "answer"})
        msg, _ = tts.msgqueue.get_nowait()
        spoken, event = msg
        self.assertNotRegex(spoken, VISUAL_RE)
        self.assertEqual(event["_display_text"], box)
        self.assertEqual(event["kind"], "answer")

    def test_corpus_diversity_and_no_leaks(self):
        total = sum(len(v) for v in CORPUS.values())
        self.assertGreaterEqual(len(CORPUS), 10, "corpus categories shrank")
        self.assertGreaterEqual(total, 170, f"corpus cases shrank: {total}")
        for category, cases in CORPUS.items():
            for idx, src in enumerate(cases):
                with self.subTest(category=category, index=idx):
                    self.assert_clean(src)

    def test_corpus_is_idempotent(self):
        for category, cases in CORPUS.items():
            for idx, src in enumerate(cases):
                spoken, _ = self.assert_clean(src)
                with self.subTest(category=category, index=idx):
                    self.assertEqual(clean_tts_text(spoken), spoken)

    def test_seeded_fuzz_never_leaks(self):
        rng = random.Random(20261205)
        for i in range(200):
            parts = [rng.choice(FUZZ_TOKENS) for _ in range(rng.randint(3, 8))]
            src = rng.choice(FUZZ_SEPARATORS).join(parts)
            with self.subTest(index=i, src=src[:80]):
                spoken, _ = self.assert_clean(src)
                self.assertEqual(clean_tts_text(spoken), spoken)

    def test_data_and_logs_are_announced_not_read(self):
        for src in CORPUS["data_blobs"]:
            spoken, caption = self.assert_clean(src)
            for token in ("name:", "version:", "a,b,c", "id\tname", "SELECT", "Traceback", '"a":'):
                self.assertNotIn(token, spoken)
                self.assertNotIn(token, caption)


    def test_user_reported_kuntai_intro_is_spoken_as_prose(self):
        # 用户实测：无外框 Markdown 表被逐字念成“方面，说明，技术底座…”
        src = CORPUS["user_reported"][0]
        spoken, caption = self.assert_clean(src)
        self.assertNotIn("方面，说明", spoken)
        self.assertNotIn("方面 | 说明", spoken)
        for token in (
            "技术底座是鲲鹏处理器",
            "生态定位是华为鲲鹏生态",
            "应用场景是政务",
            "战略意义是推动国产替代",
            "简单理解：神州数码",
        ):
            self.assertIn(token, spoken)
        self.assertNotIn("|", caption)

    def test_prose_operators_and_sharp_names_keep_meaning(self):
        cases = {
            "覆盖率>90%，延迟<200ms。": "覆盖率大于90%，延迟小于200ms。",
            "价格区间 1000~2000 元。": "价格区间 1000到2000 元。",
            "C# 和 C++ 团队都在用。": "C sharp 和 C++ 团队都在用。",
            "我们用了 a->b 的调用链。": "我们用了 a到b 的调用链。",
        }
        for src, expected in cases.items():
            with self.subTest(src=src):
                self.assertEqual(clean_tts_text(src), expected)
                self.assertNotEqual(clean_tts_text(src), VISUAL_SPOKEN_FALLBACK)

    def test_negative_controls_are_not_over_normalized(self):
        for src in CORPUS["negative"]:
            self.assertEqual(clean_tts_text(src), src)
            self.assertEqual(caption_text(src, {"_display_text": src}), src)


    def test_streaming_prefixes_never_leak(self):
        samples = [
            ("box", "关键功能模块：\n┌──────────────┐\n│ AI会议主持人架构 │\n└──────────────┘"),
            ("table", "| 项目 | 状态 |\n| --- | --- |\n| 权限 | 完成 |"),
            ("code", "```python\nprint('x')\n```"),
            ("mermaid", "```mermaid\ngraph TD\n A[开始] --> B[结束]\n```"),
            ("html", "<div>结论</div><svg><rect/></svg>"),
            ("data", '{"a": 1, "b": [2,3]}'),
            ("latex", "公式：$$\\frac{1}{2}$$"),
        ]
        for name, src in samples:
            for n in range(1, len(src) + 1):
                with self.subTest(sample=name, prefix=n):
                    self.assert_clean(src[:n])

    def test_streaming_chunks_never_leak(self):
        rng = random.Random(20261206)
        samples = [
            "关键功能模块：\n┌────┐\n│ A │\n└────┘\n下一步。",
            "结论：正常。\n| A | B |\n| --- | --- |\n| 1 | 2 |\n下一步。",
            "结论：正常。\n```python\nprint(1)\n```\n下一步。",
        ]
        for src in samples:
            cuts = sorted(rng.sample(range(1, len(src)), min(8, len(src) - 1)))
            start = 0
            for cut in cuts + [len(src)]:
                chunk = src[start:cut]
                start = cut
                if chunk:
                    self.assert_clean(chunk)


if __name__ == "__main__":
    unittest.main()
