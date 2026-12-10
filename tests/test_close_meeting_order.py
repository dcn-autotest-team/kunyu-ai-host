"""P0: close_meeting must not mark closed before the closing line finishes."""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from host.brain import MeetingHost


class _CountingEngine:
    def __init__(self, markdown_path):
        self.markdown_path = Path(markdown_path)
        self.calls = 0

    def write_minutes(self, context=None):
        self.calls += 1
        self.markdown_path.parent.mkdir(parents=True, exist_ok=True)
        self.markdown_path.write_text("# minutes\n", encoding="utf-8")
        return {"ok": True, "path": str(self.markdown_path)}


class CloseMeetingOrderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fixC-")
        self.addCleanup(self.tmp.cleanup)
        env = {"HOST_MINUTES_DIR": os.path.join(self.tmp.name, "minutes"),
               "HOST_MINUTES_LLM": "0", "KB_ENABLED": "0"}
        p = mock.patch.dict("os.environ", env)
        p.start()
        self.addCleanup(p.stop)
        # host.brain 在 import 时就把 MINUTES_DIR 固化成生产目录，改 env 已经太晚；
        # 不替换会把单测纪要写进 meeting_host/minutes（并出现在纪要目录里）。
        root = mock.patch("host.brain.MINUTES_DIR", Path(self.tmp.name) / "minutes")
        root.start()
        self.addCleanup(root.stop)

    def _brain(self):
        brain = MeetingHost("sid", [{"title": "a", "minutes": 2}], meeting_id="m1")
        brain._post = lambda *a, **k: None
        brain._wait_speaking_done = lambda sid, timeout=60: None
        brain.state = "discussing"
        brain.agenda[0]["status"] = "active"
        return brain

    def test_closed_only_after_speaking_settles(self):
        brain = self._brain()
        observed = []

        def fake_post(path, payload):
            if path == "/human" and payload.get("text", "").startswith("今天的会议到这里"):
                with brain._lock:
                    brain._speaking = True
                    brain._speaking_until = time.time() + 60
                # hold the line "speaking" for a moment
                time.sleep(1.0)
                observed.append(brain.state)
                with brain._lock:
                    brain._speaking = False
                    brain._speaking_until = 0.0

        brain._post = fake_post
        brain.close_meeting(wait=True, timeout=10)
        self.assertEqual(brain.state, "closed")
        # while the closing line was still "speaking", state must not already be closed
        self.assertNotEqual(observed, [])
        for st in observed:
            self.assertNotEqual(st, "closed")
        self.assertFalse(brain.is_speaking())
        self.assertEqual(brain._say_queue.unfinished_tasks, 0)

    def test_close_and_stop_write_single_minutes(self):
        brain = self._brain()
        engine = _CountingEngine(Path(self.tmp.name) / "minutes" / "m.md")
        brain.minutes_engine = engine
        brain.close_meeting(wait=True, timeout=5)
        brain.stop()
        brain.stop()
        self.assertEqual(engine.calls, 1)
        self.assertEqual(brain.state, "closed")

    def test_async_close_does_not_block(self):
        brain = self._brain()
        started = time.time()

        def slow_post(path, payload):
            if path == "/human":
                with brain._lock:
                    brain._speaking = True
                time.sleep(1.5)
                with brain._lock:
                    brain._speaking = False

        brain._post = slow_post
        brain.close_meeting(wait=False, timeout=10)
        self.assertLess(time.time() - started, 1.0)
        # wait for the background finalize to finish
        deadline = time.time() + 10
        while brain.state != "closed" and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(brain.state, "closed")

    def _wait_closed(self, brain, secs=6):
        deadline = time.time() + secs
        while brain.state != "closed" and time.time() < deadline:
            time.sleep(0.05)

    def test_on_final_close_non_blocking_when_speech_stuck(self):
        brain = self._brain()
        engine = _CountingEngine(Path(self.tmp.name) / "minutes" / "nf.md")
        brain.minutes_engine = engine
        brain._post = lambda *a, **k: None
        brain.is_speaking = lambda: True  # 收尾语迟迟不落定
        # 缩短默认等落定上限（def 时已绑定，改 __defaults__ 生效）。
        with mock.patch.object(MeetingHost.close_meeting, "__defaults__", (True, 0.5)):
            started = time.time()
            brain.on_final("那我们散会吧")
            self.assertLess(time.time() - started, 1.0)
            self.assertEqual(brain.state, "closing")
            self._wait_closed(brain)
        self.assertEqual(brain.state, "closed")
        self.assertEqual(engine.calls, 1)

    def test_advance_last_item_close_non_blocking(self):
        brain = self._brain()
        engine = _CountingEngine(Path(self.tmp.name) / "minutes" / "adv.md")
        brain.minutes_engine = engine
        brain._post = lambda *a, **k: None
        brain.current = len(brain.agenda) - 1
        brain.is_speaking = lambda: True
        with mock.patch.object(MeetingHost.close_meeting, "__defaults__", (True, 0.5)):
            started = time.time()
            brain.advance("host")
            self.assertLess(time.time() - started, 1.0)
            self.assertEqual(brain.state, "closing")
            self._wait_closed(brain)
        self.assertEqual(brain.state, "closed")
        self.assertEqual(engine.calls, 1)


if __name__ == "__main__":
    unittest.main()
