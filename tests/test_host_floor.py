"""Unit tests for the host floor: backchannel filter and yielding the floor."""
import time
import unittest

from host.brain import MeetingHost, SPEECH_END_GRACE_SECONDS


class HostFloorTest(unittest.TestCase):
    def setUp(self):
        self.host = MeetingHost("test-session")
        self.host.state = "discussing"   # finals are only accepted after the meeting starts
        # Avoid network calls in _yield_floor.
        self.host._post = lambda *args, **kwargs: None

    def test_backchannel_is_not_substantive(self):
        self.assertTrue(self.host._is_backchannel("嗯，对。"))
        self.assertFalse(self.host._is_substantive("嗯，对。"))
        self.assertFalse(self.host._is_substantive("好的"))

    def test_substantive_interjection(self):
        self.assertTrue(self.host._is_substantive("我先补充一个风险点，联调排期可能来不及。"))
        self.assertFalse(self.host._is_backchannel("我先补充一个风险点"))

    def test_yields_floor_on_substantive_interjection(self):
        self.host._speaking = True
        self.host.on_final("我先补充一个风险点，联调排期可能来不及。")
        self.assertFalse(self.host._speaking)
        kinds = [x.get("kind") for x in self.host.host_log]
        self.assertIn("yield", kinds)

    def test_follow_up_question_is_not_backchannel(self):
        for text in ("然后呢", "所以呢", "后来呢"):
            self.assertFalse(self.host._is_backchannel(text))
            self.assertTrue(self.host._is_substantive(text))

    def test_handoff_does_not_yield_floor(self):
        self.host.state = "discussing"
        self.host._speaking = True
        self.host.spoken = []
        self.host.speak = lambda text, kind="host", interrupt=False, citations=None, turn=None: self.host.spoken.append((kind, text))
        self.host.on_final("以上是我的汇报。")
        self.assertEqual([k for k, _ in self.host.spoken], ["prompt"])
        self.assertNotIn("yield", [x.get("kind") for x in self.host.host_log])

    def test_late_final_just_after_speech_still_yields(self):
        # 播报刚结束（_speaking=False）但 ASR final 晚到：仍算对上一句的插话。
        self.host._speaking = False
        self.host._speaking_ended_at = time.time() - 0.7
        self.host.on_final("我补充一个风险。")
        self.assertIn("yield", [x.get("kind") for x in self.host.host_log])

    def test_late_final_after_grace_does_not_yield(self):
        self.host._speaking = False
        self.host._speaking_ended_at = time.time() - SPEECH_END_GRACE_SECONDS - 1.0
        self.host.on_final("我补充一个风险。")
        self.assertNotIn("yield", [x.get("kind") for x in self.host.host_log])

    def test_stop_command_just_after_speech_still_interrupts(self):
        self.host._speaking = False
        self.host._speaking_ended_at = time.time() - 0.6
        self.host.on_final("停一下，我先说个事。")
        self.assertIn("interrupt", [x.get("kind") for x in self.host.host_log])

    def test_stop_command_after_grace_does_not_interrupt(self):
        self.host._speaking = False
        self.host._speaking_ended_at = time.time() - SPEECH_END_GRACE_SECONDS - 1.0
        self.host.on_final("停一下，我先说个事。")
        self.assertNotIn("interrupt", [x.get("kind") for x in self.host.host_log])

    def test_interrupt_releases_wait_without_empty_poll(self):
        self.host._speech_stop.set()
        started = time.time()
        self.host._wait_speaking_done("test-session")
        self.assertLess(time.time() - started, 0.5)


if __name__ == "__main__":
    unittest.main()
