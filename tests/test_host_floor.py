"""Unit tests for the host floor: backchannel filter and yielding the floor."""
import time
import unittest

from host.brain import MeetingHost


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

    def test_interrupt_releases_wait_without_empty_poll(self):
        self.host._speech_stop.set()
        started = time.time()
        self.host._wait_speaking_done("test-session")
        self.assertLess(time.time() - started, 0.5)


if __name__ == "__main__":
    unittest.main()
