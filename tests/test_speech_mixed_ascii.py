"""Speech-channel cleanup for English words glued into Chinese text.

Qwen-style models occasionally emit 'vast'/'another'/'just' in the middle of a
Chinese sentence; a Chinese TTS reads them as broken half-English.  The spoken
text drops them, the caption/display keeps the original.
"""
import unittest

from tts.base_tts import caption_text, clean_tts_text
from tts.speech_text import sanitize_mixed_ascii


class SanitizeMixedAsciiTest(unittest.TestCase):
    def test_stray_english_word_between_chinese_is_dropped(self):
        self.assertEqual(
            sanitize_mixed_ascii("中部是vast的高原、盆地和丘陵。"),
            "中部是的高原、盆地和丘陵。")
        self.assertEqual(
            sanitize_mixed_ascii("这个叫 another 的例子。"),
            "这个叫的例子。")

    def test_spaces_around_dropped_word_collapse(self):
        self.assertEqual(
            sanitize_mixed_ascii("什么也不干， just 抬头看天。"),
            "什么也不干，抬头看天。")
        self.assertEqual(
            sanitize_mixed_ascii("枝干上就挂满了橙 red red 的柿子。"),
            "枝干上就挂满了橙的柿子。")

    def test_acronyms_and_short_terms_are_kept(self):
        for text in ("芯片生态，主要基于华为鲲鹏CPU。",
                     "用 AI 生成，支持 x86 架构。",
                     "运行在 Docker 上，用python写脚本。",
                     "产品代号 Kunpeng 9000，速度提升3倍。",
                     "接口用 HTTP 调用，数据存 JSON。"):
            self.assertEqual(sanitize_mixed_ascii(text), text)

    def test_english_only_text_is_untouched(self):
        text = "I support over 100 languages, so feel free to chat."
        self.assertEqual(sanitize_mixed_ascii(text), text)

    def test_markdown_cleanup_then_word_drop(self):
        self.assertEqual(clean_tts_text("中部是**vast**的高原、盆地和丘陵。"),
                         "中部是的高原、盆地和丘陵。")

    def test_display_keeps_the_original(self):
        original = "中部是vast的高原。"
        self.assertEqual(caption_text(original, {"_display_text": original}), original)

    def test_empty_and_plain_text(self):
        self.assertEqual(sanitize_mixed_ascii(""), "")
        plain = "地形西高东低，呈三级阶梯状分布。"
        self.assertEqual(sanitize_mixed_ascii(plain), plain)


if __name__ == "__main__":
    unittest.main()
