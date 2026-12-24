"""Regression tests for page-refresh recovery of a running meeting host."""
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from host import brain as brain_mod
from host.brain import MeetingHost, SessionUnavailable
from host.runner import HostRunner


class FakeASR:
    connected = True
    error = None
    def send_pcm(self, pcm):
        pass
    def finish(self):
        pass
    def close(self):
        pass


class FakeSource:
    frames = 0
    last_rms = 0.0
    completed = False
    error = None
    def stop(self):
        pass


class MeetingHostRetryTest(unittest.TestCase):
    def setUp(self):
        self._old_retry = brain_mod.SAY_RETRY_SECONDS

    def tearDown(self):
        brain_mod.SAY_RETRY_SECONDS = self._old_retry

    def test_line_waits_for_rebound_session(self):
        brain = MeetingHost("old-sid", [{"title": "a", "minutes": 1}])
        brain.state = "discussing"
        brain_mod.SAY_RETRY_SECONDS = 5.0
        seen = []

        def fake_post(path, payload):
            seen.append(payload["sessionid"])
            if payload["sessionid"] == "old-sid":
                raise SessionUnavailable("session not found")

        brain._post = fake_post
        brain._wait_speaking_done = lambda sid, timeout=60: None

        brain.speak("hello", kind="host")
        time.sleep(0.6)
        self.assertFalse([x for x in brain.host_log if x["text"] == "hello"])

        brain.set_sessionid("new-sid")
        deadline = time.time() + 3
        while time.time() < deadline and not [x for x in brain.host_log if x["text"] == "hello"]:
            time.sleep(0.05)
        self.assertTrue([x for x in brain.host_log if x["text"] == "hello"])
        self.assertEqual(seen[-1], "new-sid")

    def test_line_dropped_when_no_session_returns(self):
        brain = MeetingHost("old-sid", [{"title": "a", "minutes": 1}])
        brain.state = "discussing"
        brain_mod.SAY_RETRY_SECONDS = 0.4

        def fake_post(path, payload):
            raise SessionUnavailable("session not found")

        brain._post = fake_post
        brain._wait_speaking_done = lambda sid, timeout=60: None

        brain.speak("hello", kind="host")
        time.sleep(1.5)
        self.assertFalse([x for x in brain.host_log if x["text"] == "hello"])
        self.assertIn("没有播出", brain.error)

    def test_status_exposes_sessionid(self):
        brain = MeetingHost("sid-1", [{"title": "a", "minutes": 1}])
        self.assertEqual(brain.status()["sessionid"], "sid-1")
        brain.set_sessionid("sid-2")
        self.assertEqual(brain.status()["sessionid"], "sid-2")


class RunnerResumeTest(unittest.TestCase):
    def _live_runner(self):
        runner = HostRunner()
        brain = MeetingHost("old-sid", [{"title": "a", "minutes": 5}])
        brain.state = "discussing"
        brain.transcript.append({"t": 1.0, "text": "已经说过的内容"})
        runner.brain = brain
        runner.asr = FakeASR()
        runner.source = FakeSource()
        runner.mode = "mic"
        runner.device = None
        return runner, brain

    def test_start_while_live_resumes_instead_of_rebuilding(self):
        runner, brain = self._live_runner()
        runner._session_exists = lambda sid: True
        status = runner.start("old-sid", [{"title": "b", "minutes": 1}], "mic", None, None)
        self.assertIs(runner.brain, brain)
        self.assertEqual(brain.transcript[0]["text"], "已经说过的内容")
        self.assertEqual(status["sessionid"], "old-sid")
        self.assertTrue(status["running"])

    def test_rebind_keeps_meeting_state(self):
        runner, brain = self._live_runner()
        runner._session_exists = lambda sid: True
        status = runner.rebind("new-sid")
        self.assertIs(runner.brain, brain)
        self.assertEqual(status["sessionid"], "new-sid")
        self.assertEqual(brain.transcript[0]["text"], "已经说过的内容")

    def test_failed_input_restart_cleans_up_and_preserves_session(self):
        runner, brain = self._live_runner()
        runner._session_exists = lambda sid: True
        asr = Mock()
        asr.finish.side_effect = RuntimeError("finish failed")
        runner.asr = asr

        def fail_after_open(*args, **kwargs):
            runner.asr = asr
            raise RuntimeError("capture unavailable")

        runner._start_input = fail_after_open
        with self.assertRaisesRegex(RuntimeError, "capture unavailable"):
            runner.start("new-sid", mode="loopback")
        self.assertEqual(brain.sessionid, "old-sid")
        self.assertIsNone(runner.asr)
        self.assertIsNone(runner.source)
        self.assertEqual(asr.close.call_count, 2)
        self.assertFalse(runner.status()["running"])

    def test_rebind_rejects_ended_meeting(self):
        runner, brain = self._live_runner()
        brain.state = "closed"
        with self.assertRaises(ValueError):
            runner.rebind("new-sid")


if __name__ == "__main__":
    unittest.main()
