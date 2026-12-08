"""Streaming LLM text -> TTS fragments: keep sentences together, cut rarely.

Every fragment the avatar receives becomes one TTS request, which pays the
full first-sound latency and restarts the renderer.  Fragments must therefore
be sentence-sized, not clause-sized.
"""
import unittest

import llm


def fragments(text):
    return list(llm._speech_fragments([text]))


def fragments_delta(text, step=3):
    """Same text, delivered in small streaming deltas, must split identically."""
    return list(llm._speech_fragments(
        text[i:i + step] for i in range(0, len(text), step)))


class SpeechFragmentsTest(unittest.TestCase):
    def test_short_sentences_are_merged(self):
        out = fragments("你好。今天天气不错。我们开始吧。")
        self.assertEqual(out, ["你好。今天天气不错。我们开始吧。"])

    def test_commas_do_not_split_short_sentences(self):
        out = fragments("地形西高东低，呈三级阶梯状分布：青藏高原平均海拔四千米以上。")
        self.assertEqual(len(out), 1)

    def test_first_short_sentence_is_not_isolated(self):
        # A markdown title / one-word opener must not become its own TTS job,
        # otherwise the answer opens with "title, pause, body".
        out = fragments("各位好。接下来我要用一个很长的篇幅介绍今天的全部议程和安排。")
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("各位好。"))

    def test_long_run_on_is_cut_at_clause_cap(self):
        text = "这是一段很长的没有句号的连续说明，" * 20 + "结束。"
        out = fragments(text)
        self.assertGreater(len(out), 2)
        for piece in out[:-1]:
            self.assertLessEqual(len(piece), llm.TTS_MAX_FRAGMENT_CHARS)
            self.assertTrue(piece.endswith(("，", "。", "；", "：", ",", ";", ":")),
                            piece[-6:])
        self.assertTrue(out[-1].endswith("结束。"))

    def test_hard_cap_without_punctuation(self):
        text = "a" * 300
        out = fragments(text)
        self.assertTrue(all(len(p) <= llm.TTS_MAX_FRAGMENT_CHARS for p in out))
        self.assertEqual("".join(out), text)

    def test_blank_stream_prefix_is_not_a_fragment(self):
        out = fragments("\n\n## 一、说明\n这一段说明要先讲背景，再讲结论，最后给出下一步安排。")
        self.assertEqual(out[0].strip(), "## 一、说明\n这一段说明要先讲背景，再讲结论，最后给出下一步安排。")

    def test_streaming_deltas_match_whole_text(self):
        text = (
            "唐朝的开放包容令人神往，女性地位相对较高，文化多元。"
            "宋朝经济文化极度繁荣，活字印刷、指南针、火药在此期间广泛应用。"
            "元朝是蒙古族建立的统一王朝，疆域横跨欧亚。"
        )
        self.assertEqual(fragments(text), fragments_delta(text))

    def test_every_character_is_kept(self):
        text = "第一句。第二句，带逗号；第三句：还有冒号。第四句没有标点结尾"
        self.assertEqual("".join(fragments_delta(text, step=5)), text)

    def test_speech_budget_stops_tts_but_keeps_full_text(self):
        sentence = "这是一段用于测试朗读预算的中文说明，应该按句子切开。"
        text = sentence * 60  # ~2500 chars
        state = {}
        spoken = list(llm._speech_budget_stream([text], 600, state))
        self.assertLessEqual(sum(len(piece) for piece in spoken), 600)
        # 超过预算的片段不再送 TTS，但完整文本仍然收齐（供编导台“只显示”）。
        self.assertEqual(state["full"], text)
        self.assertEqual(state["spoken_chars"], sum(len(p) for p in spoken))
        self.assertTrue(state["capped"])
        self.assertLess(state["spoken_chars"], len(text))

    def test_speech_budget_zero_is_unlimited(self):
        text = "第一句。第二句。第三句。"
        state = {}
        spoken = list(llm._speech_budget_stream([text], 0, state))
        self.assertEqual("".join(spoken), text)
        self.assertEqual(state["full"], text)
        self.assertFalse(state["capped"])

    def test_fragment_cap_default_is_small_enough_for_buffer(self):
        # 2026-12-08：默认从 140 降到 90，避免单次 TTS 超过预缓冲窗口。
        self.assertLessEqual(llm.TTS_MAX_FRAGMENT_CHARS, 90)
        self.assertLessEqual(llm.TTS_MAX_FRAGMENT_CHARS,
                             llm.MAX_CHAT_SPEECH_CHARS)


if __name__ == "__main__":
    unittest.main()
