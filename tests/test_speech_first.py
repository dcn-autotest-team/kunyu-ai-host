"""Speech-first answer shaping: structured display -> spoken rendering."""
import queue
import threading
import unittest

from host.brain import MeetingHost
from host.speech_first import speech_first_text
from tts.speech_text import needs_normalization

PLAIN = "近期重点项目整体进展顺利，测试环境已经搭建完成。"
TABLE = (
    "关键特点：\n"
    "方面 | 说明\n--- | ---\n"
    "技术底座 | 鲲鹏处理器 + 昇腾AI\n"
    "生态定位 | 华为鲲鹏生态的核心合作伙伴\n"
    "应用场景 | 政务、金融、电信、能源等关键行业\n"
    "战略意义 | 推动国产替代、自主可控"
)
NATURAL = (
    "神州鲲泰基于鲲鹏处理器和昇腾AI生态，是华为鲲鹏生态的核心合作伙伴，"
    "面向政务、金融、电信、能源等行业，推动国产替代和自主可控。"
)


class SpeechFirstTest(unittest.TestCase):
    def test_plain_answer_is_unchanged_and_no_rewrite_call(self):
        calls = []

        def rewrite(_):
            calls.append(1)
            return "should not be used"

        speech, display = speech_first_text(PLAIN, rewrite)
        self.assertEqual(speech, PLAIN)
        self.assertEqual(display, PLAIN)
        self.assertEqual(calls, [])

    def test_structured_answer_is_rewritten_and_display_preserved(self):
        speech, display = speech_first_text(TABLE, lambda _text: NATURAL)
        self.assertEqual(display, TABLE)
        self.assertEqual(speech, NATURAL)
        self.assertFalse(needs_normalization(speech))

    def test_markup_rewrite_falls_back_to_deterministic_renderer(self):
        speech, display = speech_first_text(TABLE, lambda _text: "**bad** | table")
        self.assertEqual(display, TABLE)
        self.assertNotEqual(speech, "**bad** | table")
        self.assertNotIn("|", speech)
        self.assertNotIn("**", speech)
        self.assertNotIn("┌", speech)

    def test_rewrite_exception_falls_back(self):
        def boom(_text):
            raise RuntimeError("llm down")

        speech, display = speech_first_text(TABLE, boom)
        self.assertEqual(display, TABLE)
        self.assertTrue(speech)
        self.assertNotIn("|", speech)

    def test_answer_question_speaks_rewritten_but_logs_display(self):
        host = MeetingHost.__new__(MeetingHost)
        host._muted = False
        host._standby = False
        host._make_answer = lambda _q: (TABLE, [])
        host._rewrite_for_speech = lambda _t: NATURAL
        spoken = []
        host.speak = lambda text, kind=None, citations=None, turn=None, display_text=None: spoken.append(
            (text, display_text)
        )
        host.answer_question("介绍一下神州鲲泰")
        self.assertEqual(spoken, [(NATURAL, TABLE)])

    def test_plain_answer_does_not_call_rewriter(self):
        host = MeetingHost.__new__(MeetingHost)
        host._muted = False
        host._standby = False
        host._make_answer = lambda _q: (PLAIN, [])

        def boom(_t):
            raise AssertionError("plain answer must not be rewritten")

        host._rewrite_for_speech = boom
        spoken = []
        host.speak = lambda text, kind=None, citations=None, turn=None, display_text=None: spoken.append(
            (text, display_text)
        )
        host.answer_question("总结一下")
        self.assertEqual(spoken, [(PLAIN, PLAIN)])

    def test_speak_queue_carries_display_text(self):
        host = MeetingHost.__new__(MeetingHost)
        host._lock = threading.Lock()
        host._speech_worker_closed = False
        host.state = "discussing"
        host._muted = False
        host._say_queue = queue.Queue()
        host._turn_id = 1
        host._speech_rewrite_cache = {}
        host.current = 0
        host.agenda = []
        host.speak("口语", display_text="原文")
        entry = host._say_queue.get_nowait()
        self.assertEqual(entry[0], "口语")
        self.assertEqual(entry[1], "原文")


if __name__ == "__main__":
    unittest.main()
