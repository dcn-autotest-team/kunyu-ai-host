"""Behaviour tests for the shared caption text engine (caption-text.js).

Runs the real JavaScript module through Node so the browser and the test use
exactly the same implementation. Skipped when Node is not installed.
"""
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "web" / "assets" / "js" / "caption-text.js"

NODE_CODE = r"""
const C = require(process.env.CAPTION_MODULE);
const SAMPLE = '一度以为必死。\n- 最终因**章惇、王安石**（虽政见不同但不愿落井下石）、**曹太后**（"苏轼兄弟忠厚，不可杀之"）等人说情，加之证据牵强，改贬**黄州团练副使**。';
const MARKDOWN = '# 乌台诗案\n\n## 基本概况\n\n乌台诗案是**北宋元丰二年（1079年）**发生的一起文字狱，\n\n---\n\n## 案件经过\n\n- 苏轼历任地方官，\n- 御史**何正臣、舒亶、李定**等人弹劾苏轼"讪上""讥政"，';
const EMOJI = '### 🗡️ 从政治角度\n- 本质是**新旧党争**的工具化。';
const TABLE = '| 项目 | 状态 |\n| --- | --- |\n| 权限 | 完成 |';
const BOX = '关键功能模块：\n┌──────────────┐\n│ AI会议主持人架构 │\n└──────────────┘';
const CODE = '结论：正常。\n```python\nprint("hi")\n```\n下一步看风险。';
const LATIN = '我们使用 Zoom Live Transcript 做实时字幕，延迟控制在 300ms 以内。';
console.log(JSON.stringify({
  sample: C.toPlain(SAMPLE),
  markdown: C.toPlain(MARKDOWN),
  emoji: C.toPlain(EMOJI),
  table: C.toPlain(TABLE),
  box: C.toPlain(BOX),
  code: C.toPlain(CODE),
  wrap: C.wrap(SAMPLE, 24, 2),
  latin: C.wrap(LATIN, 24, 2),
  heading: C.wrap('# 标题\n\n## 小节\n\n正文第一句。', 24, 2),
  partialList: C.toPlain('一度以为必死。\n-'),
  partialHeading: C.toPlain('一度以为必死。\n##'),
  partialOrdered: C.toPlain('一度以为必死。\n1.'),
}));
"""


@unittest.skipUnless(shutil.which("node"), "node not installed")
class CaptionTextJsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = dict(os.environ, CAPTION_MODULE=str(MODULE))
        proc = subprocess.run(
            ["node", "-e", NODE_CODE], env=env, capture_output=True, text=True,
            timeout=20,
        )
        if proc.returncode != 0:
            raise AssertionError(proc.stderr)
        cls.data = json.loads(proc.stdout)

    def test_markdown_is_stripped(self):
        plain = self.data["sample"]
        for marker in ("\n- ", "**", "- 最终"):
            self.assertNotIn(marker, plain)
        self.assertIn("一度以为必死。最终因章惇、王安石", plain)
        self.assertIn("“苏轼兄弟忠厚，不可杀之”", plain)

    def test_headings_lists_rules_and_emoji_are_stripped(self):
        plain = self.data["markdown"]
        for marker in ("#", "---", "- 苏轼", "**", "##"):
            self.assertNotIn(marker, plain)
        self.assertIn("乌台诗案", plain)
        self.assertIn("苏轼历任地方官", plain)
        emoji = self.data["emoji"]
        self.assertNotIn("🗡", emoji)
        self.assertNotIn("\ufe0f", emoji)
        self.assertIn("从政治角度：本质是新旧党争的工具化。", emoji)

    def test_table_is_flat_text(self):
        self.assertEqual(self.data["table"], "项目，状态，权限，完成")

    def test_box_drawing_diagram_keeps_labels(self):
        plain = self.data["box"]
        for marker in ("┌", "─", "│", "└"):
            self.assertNotIn(marker, plain)
        self.assertIn("关键功能模块", plain)
        self.assertIn("AI会议主持人架构", plain)

    def test_code_block_is_not_rendered_in_caption(self):
        plain = self.data["code"]
        self.assertNotIn("print", plain)
        self.assertNotIn("```", plain)
        self.assertIn("结论：正常", plain)
        self.assertIn("下一步看风险", plain)

    def test_wrap_keeps_two_lines_and_subtitle_rules(self):
        layout = self.data["wrap"]
        lines = layout["lines"]
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(layout["truncated"])
        closing = "，。！？；：、）》」』”’…—·"
        opening = "（《「『“‘"
        for line in lines:
            self.assertFalse(closing.find(line[0]) >= 0, line)
            self.assertFalse(opening.find(line[-1]) >= 0, line)
            self.assertLessEqual(len(line), 30, line)

    def test_latin_words_are_not_split(self):
        lines = self.data["latin"]["lines"]
        joined = "".join(lines)
        self.assertIn("Zoom Live Transcript", joined)
        self.assertIn("300ms", joined)
        self.assertIn("300ms", joined)

    def test_heading_gets_separator(self):
        lines = self.data["heading"]["lines"]
        self.assertTrue(lines)
        self.assertIn("标题：", lines[0])

    def test_partial_reveal_markers_are_not_shown(self):
        # 逐字显示可能停在 "\n-" / "\n##" / "\n1." 中间，不能把这些符号漏上屏
        for key in ("partialList", "partialHeading", "partialOrdered"):
            self.assertEqual(self.data[key], "一度以为必死。", key)


if __name__ == "__main__":
    unittest.main()
