"""#871: an explicit manual interrupt preempts the line the say-worker is on.

Real MeetingHost worker thread + real queue + stubbed local HTTP only. No
network, TTS, renderer or audio device is used.
"""
import os
import queue
import threading
import time
import unittest
from unittest.mock import patch

from host import brain as brain_mod
from host.brain import MeetingHost


class FakeResponse:
    def __init__(self, speaking):
        self.speaking = speaking

    def json(self):
        return {"code": 0, "data": self.speaking}


class PausedGet(queue.Queue):
    """Park the first dequeued entry after Queue releases its mutex."""

    def __init__(self):
        super().__init__()
        self.dequeued = threading.Event()
        self.release = threading.Event()

    def get(self, block=True, timeout=None):
        entry = super().get(block, timeout)
        if block and entry is not None and not self.dequeued.is_set():
            self.dequeued.set()
            if not self.release.wait(8):
                raise AssertionError("test did not release dequeued line")
        return entry


class InterruptHarness:
    def __init__(self, test, *, settle=0.05, paused_queue=None):
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.posts = []
        self.audio = {}
        self.polls = 0
        self.active_polls = 0
        self.paused_queue = paused_queue

        self.env = patch.dict(os.environ, {
            "HOST_MINUTES_DISABLED": "1",
            "KB_ENABLED": "0",
            "HOST_FLOOR_V2": "0",
            "HOST_STATE_RESUME": "0",
        })
        self.env.start()
        self.patches = [
            patch.object(brain_mod, "SETTLE_SECONDS", settle),
            patch.object(brain_mod, "POLL_INTERVAL_SECONDS", 0.01),
            patch.object(brain_mod, "END_CONFIRM_POLLS", 1),
            patch.object(brain_mod, "NO_START_GIVE_UP_SECONDS", 0.05),
            patch.object(brain_mod, "TURN_GAP", 0),
        ]
        for item in self.patches:
            item.start()
        if paused_queue is not None:
            with patch.object(brain_mod.queue, "Queue", return_value=paused_queue):
                host = MeetingHost("sid", [{"title": "议程", "minutes": 5}])
        else:
            host = MeetingHost("sid", [{"title": "议程", "minutes": 5}])
        self.host = host
        host.state = "discussing"
        host.snapshot_state_soon = lambda: None
        host._post = self._post
        self.local_patch = patch.object(brain_mod, "local_post", self._local_post)
        self.local_patch.start()
        test.addCleanup(self.close)

    def _post(self, path, payload):
        with self.cond:
            self.posts.append((path, dict(payload)))
            if path == "/human":
                self.audio[payload.get("sessionid")] = True
            self.cond.notify_all()

    def _local_post(self, path, payload, timeout=10):
        if path != "/is_speaking":
            raise AssertionError(path)
        with self.cond:
            speaking = bool(self.audio.get(payload.get("sessionid")))
            self.polls += 1
            if speaking:
                self.active_polls += 1
            self.cond.notify_all()
        return FakeResponse(speaking)

    def snapshot(self):
        with self.cond:
            return [(path, dict(payload)) for path, payload in self.posts]

    def humans(self):
        return [payload["text"] for path, payload in self.snapshot() if path == "/human"]

    def interrupts(self):
        return [payload for path, payload in self.snapshot() if path == "/interrupt_talk"]

    def wait_human(self, text, count=1, timeout=3):
        with self.cond:
            return self.cond.wait_for(
                lambda: sum(1 for path, payload in self.posts
                            if path == "/human" and payload.get("text") == text) >= count,
                timeout)

    def let_line_finish(self, sessionid="sid", timeout=2):
        """Observe at least one /is_speaking true poll, then mark audio done."""
        with self.cond:
            before = self.active_polls
            if not self.cond.wait_for(lambda: self.active_polls > before, timeout):
                return False
            self.audio[sessionid] = False
            self.cond.notify_all()
        return True

    def close(self):
        with self.cond:
            self.audio.clear()
            self.cond.notify_all()
        brain_mod.SETTLE_SECONDS = 0.01
        brain_mod.POLL_INTERVAL_SECONDS = 0.005
        brain_mod.NO_START_GIVE_UP_SECONDS = 0.05
        self.host._speech_stop.set()
        if self.paused_queue is not None:
            self.paused_queue.release.set()
        self.host.release_speech_worker()
        self.host._worker.join(3)
        self.local_patch.stop()
        for item in self.patches:
            item.stop()
        self.env.stop()


class InterruptPreemptTest(unittest.TestCase):
    def test_manual_interrupt_preempts_old_line_and_wakes_the_worker(self):
        h = InterruptHarness(self, settle=2.5)
        h.host.speak("原台词", kind="host")
        self.assertTrue(h.wait_human("原台词"))
        deadline = time.time() + 2
        while time.time() < deadline and not h.host._speaking:
            time.sleep(0.005)
        self.assertTrue(h.host._speaking)
        time.sleep(0.05)  # worker is now waiting inside _wait_speaking_done
        generation = h.host._speech_generation

        started = time.time()
        h.host.speak("现场纠正", kind="manual", interrupt=True)
        self.assertTrue(h.wait_human("现场纠正", timeout=1.2),
                        f"manual interrupt queued instead of preempting: {h.snapshot()}")
        self.assertLess(time.time() - started, 1.2)
        # The old fake audio was never marked finished; preemption must stop it.
        self.assertTrue(h.audio.get("sid"))
        self.assertEqual(h.host._speech_generation, generation + 1)
        self.assertEqual(h.humans(), ["原台词", "现场纠正"])
        tail = h.snapshot()
        old_at = next(i for i, (path, payload) in enumerate(tail)
                      if path == "/human" and payload["text"] == "原台词")
        new_at = next(i for i, (path, payload) in enumerate(tail)
                      if path == "/human" and payload["text"] == "现场纠正")
        self.assertEqual([path for path, _ in tail[old_at + 1:new_at]], ["/interrupt_talk"])
        self.assertTrue(tail[new_at][1]["interrupt"])
        time.sleep(0.05)  # old worker cleanup must not clobber the new line
        self.assertTrue(h.host._speaking)

    def test_manual_interrupt_wakes_polling_worker_before_audio_finishes(self):
        h = InterruptHarness(self, settle=0.01)
        h.host.speak("原台词", kind="host")
        self.assertTrue(h.wait_human("原台词"))
        deadline = time.time() + 2
        while time.time() < deadline and not (h.host._speaking and h.active_polls >= 1):
            time.sleep(0.005)
        self.assertTrue(h.host._speaking and h.active_polls >= 1)
        generation = h.host._speech_generation
        h.host.speak("现场纠正", kind="manual", interrupt=True)
        self.assertTrue(h.wait_human("现场纠正", timeout=1.2))
        self.assertTrue(h.audio.get("sid"))  # old audio never finished on its own
        self.assertEqual(h.host._speech_generation, generation + 1)
        self.assertEqual(h.humans(), ["原台词", "现场纠正"])

    def test_preempt_skips_stale_queued_cue_and_keeps_new_fifo(self):
        h = InterruptHarness(self)
        h.host.speak("原台词", kind="host")
        self.assertTrue(h.wait_human("原台词"))
        deadline = time.time() + 2
        while time.time() < deadline and not h.host._speaking:
            time.sleep(0.005)
        h.host.speak("过期排队", kind="host")  # queued under the old generation
        generation = h.host._speech_generation

        h.host.speak("现场纠正", kind="manual", interrupt=True)
        self.assertTrue(h.wait_human("现场纠正"))
        self.assertEqual(h.host._speech_generation, generation + 1)
        h.host.speak("后续新队列", kind="host")  # queued under the new generation
        self.assertTrue(h.let_line_finish())
        self.assertTrue(h.wait_human("后续新队列"))
        self.assertTrue(h.let_line_finish())
        self.assertEqual(h.humans(), ["原台词", "现场纠正", "后续新队列"])
        self.assertNotIn("过期排队", h.humans())
        self.assertNotIn("过期排队", [row.get("text") for row in h.host.host_log])
        deadline = time.time() + 2
        while time.time() < deadline and h.host._say_queue.unfinished_tasks:
            time.sleep(0.01)
        self.assertEqual(h.host._say_queue.unfinished_tasks, 0)

    def test_idle_manual_interrupt_keeps_normal_fifo_and_generation(self):
        paused = PausedGet()
        h = InterruptHarness(self, paused_queue=paused)
        h.host.speak("第一条", kind="host")
        self.assertTrue(paused.dequeued.wait(2))
        h.host.speak("第二条", kind="host")
        generation = h.host._speech_generation
        # The worker has not started speaking; interrupt=True must not flush or
        # advance the generation for queued FIFO lines.
        h.host.speak("空闲打断", kind="manual", interrupt=True)
        self.assertEqual(h.host._speech_generation, generation)
        self.assertEqual(paused.qsize(), 2)
        paused.release.set()
        self.assertTrue(h.wait_human("第一条"))
        self.assertTrue(h.let_line_finish())
        self.assertTrue(h.wait_human("第二条"))
        self.assertTrue(h.let_line_finish())
        self.assertTrue(h.wait_human("空闲打断"))
        self.assertTrue(h.let_line_finish())
        self.assertEqual(h.humans(), ["第一条", "第二条", "空闲打断"])
        self.assertEqual(h.host._speech_generation, generation)
        self.assertEqual(len(h.interrupts()), 1)  # the queued interrupt entry only

    def test_manual_without_interrupt_queues_fifo_while_speaking(self):
        h = InterruptHarness(self)
        h.host.speak("原台词", kind="host")
        self.assertTrue(h.wait_human("原台词"))
        deadline = time.time() + 2
        while time.time() < deadline and not h.host._speaking:
            time.sleep(0.005)
        generation = h.host._speech_generation
        h.host.speak("排队人工", kind="manual")
        time.sleep(0.12)
        self.assertEqual(h.humans(), ["原台词"])
        self.assertEqual(h.host._speech_generation, generation)
        self.assertEqual(h.interrupts(), [])
        self.assertTrue(h.let_line_finish())
        self.assertTrue(h.wait_human("排队人工"))
        self.assertTrue(h.let_line_finish())
        self.assertEqual(h.humans(), ["原台词", "排队人工"])
        self.assertEqual(h.interrupts(), [])
        self.assertEqual(h.host._speech_generation, generation)

    def test_automatic_interrupt_keeps_legacy_queue_order(self):
        h = InterruptHarness(self)
        h.host.speak("原台词", kind="host")
        self.assertTrue(h.wait_human("原台词"))
        deadline = time.time() + 2
        while time.time() < deadline and not h.host._speaking:
            time.sleep(0.005)
        generation = h.host._speech_generation
        h.host.speak("自动打断", kind="host", interrupt=True)
        time.sleep(0.12)
        self.assertEqual(h.humans(), ["原台词"])
        self.assertEqual(h.host._speech_generation, generation)
        self.assertTrue(h.let_line_finish())
        self.assertTrue(h.wait_human("自动打断"))
        self.assertTrue(h.let_line_finish())
        self.assertEqual(h.humans(), ["原台词", "自动打断"])
        snapshot = h.snapshot()
        old_at = next(i for i, (path, payload) in enumerate(snapshot)
                      if path == "/human" and payload["text"] == "原台词")
        new_at = next(i for i, (path, payload) in enumerate(snapshot)
                      if path == "/human" and payload["text"] == "自动打断")
        self.assertEqual([path for path, _ in snapshot[old_at + 1:new_at]], ["/interrupt_talk"])
        self.assertEqual(h.host._speech_generation, generation)


if __name__ == "__main__":
    unittest.main()
