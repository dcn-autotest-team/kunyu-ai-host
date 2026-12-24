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



class _FlushEngine(_CountingEngine):
    """Engine stand-in that records the closing flush contract."""

    def __init__(self, markdown_path, *, result=True, delay=0.0, on_flush=None,
                 exc=None, items=None):
        super().__init__(markdown_path)
        self.flush_result = result
        self.delay = delay
        self.on_flush = on_flush
        self.exc = exc
        self.items = list(items or [])
        self.flush_calls = []

    def flush_item(self, reason="item", agenda_index=None, agenda_title=None,
                   wait=False, timeout=None):
        self.flush_calls.append({"reason": reason, "agenda_index": agenda_index,
                                 "agenda_title": agenda_title,
                                 "wait": wait, "timeout": timeout})
        if self.exc is not None:
            raise self.exc
        if wait:
            if self.on_flush is not None:
                self.on_flush(timeout)
            elif self.delay:
                time.sleep(self.delay)
        return self.flush_result


class _BlockingWriteEngine(_CountingEngine):
    def __init__(self, markdown_path):
        super().__init__(markdown_path)
        self.entered = threading.Event()
        self.release = threading.Event()

    def write_minutes(self, context=None):
        self.entered.set()
        if not self.release.wait(5):
            raise TimeoutError("test did not release write")
        return super().write_minutes(context)


class ClosingResidualRegressionTest(unittest.TestCase):
    """#856 residuals: state fence, close settlement, flush barrier, errors."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fix856-")
        self.addCleanup(self.tmp.cleanup)
        env = {"HOST_MINUTES_DIR": os.path.join(self.tmp.name, "minutes"),
               "HOST_MINUTES_LLM": "0", "KB_ENABLED": "0",
               "HOST_STATE_RESUME": "0"}
        p = mock.patch.dict("os.environ", env)
        p.start()
        self.addCleanup(p.stop)
        root = mock.patch("host.brain.MINUTES_DIR", Path(self.tmp.name) / "minutes")
        root.start()
        self.addCleanup(root.stop)

    def _brain(self, state="discussing", engine="unset"):
        brain = MeetingHost("sid", [{"title": "a", "minutes": 2}], meeting_id="m1")
        brain.state = state
        brain.agenda[0]["status"] = "active"
        brain.posts = []

        def post(path, payload):
            brain.posts.append((path, dict(payload)))

        brain._post = post
        brain._wait_speaking_done = lambda sid, timeout=60: None
        if engine == "unset":
            brain.minutes_engine = None
        else:
            brain.minutes_engine = engine
        self.addCleanup(brain.release_speech_worker)
        return brain

    def _human_texts(self, brain):
        return [p["text"] for path, p in brain.posts if path == "/human"]

    def _idle_drain(self, brain, secs=2):
        deadline = time.time() + secs
        while time.time() < deadline:
            with brain._lock:
                if brain._say_queue.unfinished_tasks == 0:
                    return
            time.sleep(0.01)

    def _wait(self, predicate, secs=4):
        deadline = time.time() + secs
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def test_closed_state_blocks_all_dispatch_and_human_posts(self):
        for state in ("closed", "closing", "idle", "discussing"):
            with self.subTest(state=state):
                brain = self._brain(state=state)
                expected = {
                    "closed": set(),
                    "idle": {"manual"},
                    "closing": {"closing"},
                    "discussing": {"host", "answer", "closing", "manual",
                                   "opening", "prompt", "advance", "time_check"},
                }[state]
                kinds = ("host", "answer", "closing", "manual", "opening",
                         "prompt", "advance", "time_check")
                for kind in kinds:
                    self.assertEqual(
                        brain._can_dispatch(brain._speech_generation, kind),
                        kind in expected, (state, kind))
                # Disallowed kinds (all auto lines in idle/closing, everything
                # including manual in closed) must never reach /human.
                if state != "discussing":
                    for kind in kinds:
                        if kind in expected:
                            continue
                        brain.speak("不该发出", kind=kind)
                    self._idle_drain(brain)
                    self.assertEqual(self._human_texts(brain), [], state)

    def test_closed_manual_never_posts_and_idle_manual_audition_is_kept(self):
        brain = self._brain(state="idle")
        brain.speak("开场自动词", kind="host")
        brain.speak("待命自动词", kind="opening")
        self._idle_drain(brain)
        self.assertEqual(self._human_texts(brain), [])
        brain.speak("手动试听", kind="manual")
        self._idle_drain(brain)
        self.assertEqual(self._human_texts(brain), ["手动试听"])
        brain.state = "closed"
        brain.speak("会后手动词", kind="manual")
        self._idle_drain(brain)
        self.assertEqual(self._human_texts(brain), ["手动试听"])

    def test_idle_close_does_not_emit_closing_speech(self):
        for wait in (True, False):
            with self.subTest(wait=wait):
                engine = _CountingEngine(Path(self.tmp.name) / f"idle-{wait}.md")
                brain = self._brain(state="idle", engine=engine)
                brain.close_meeting(wait=wait, timeout=2)
                if not wait:
                    self.assertTrue(self._wait(lambda: brain.state == "closed"))
                self.assertEqual(brain.state, "closed")
                self.assertEqual(self._human_texts(brain), [])
                self.assertEqual(engine.calls, 1)

    def test_generated_closing_waits_for_closing_flush_and_counts_match(self):
        def land(timeout):
            self.assertEqual(timeout, 5.0)
            engine.items = [
                {"type": "decision", "text": "联调验收定在周三"},
                {"type": "decision", "text": "上线时间不变"},
                {"type": "action", "text": "张工补验收报告"},
            ]

        engine = _FlushEngine(Path(self.tmp.name) / "counts.md", on_flush=land)
        brain = self._brain(state="discussing", engine=engine)
        brain.transcript = [{"t": 1.0, "text": "联调验收定在周三", "turn_id": "1"}]
        brain.close_meeting(wait=True, timeout=3)
        self.assertEqual(engine.flush_calls[-1]["reason"], "closing")
        self.assertTrue(engine.flush_calls[-1]["wait"])
        self.assertEqual(len(engine.items), 3)
        lines = self._human_texts(brain)
        self.assertEqual(len(lines), 1)
        self.assertIn("2条结论", lines[0])
        self.assertIn("1条待办", lines[0])
        self.assertNotIn("没有识别到", lines[0])
        self.assertEqual(brain.state, "closed")

    def test_wait_false_close_does_not_block_on_slow_flush(self):
        def slow_flush(timeout):
            time.sleep(0.4)
            engine.items = [{"type": "decision", "text": "同意上线"}]

        engine = _FlushEngine(Path(self.tmp.name) / "slow.md", on_flush=slow_flush)
        brain = self._brain(state="discussing", engine=engine)
        brain.transcript = [{"t": 1.0, "text": "同意上线", "turn_id": "1"}]
        started = time.time()
        brain.close_meeting(wait=False, timeout=3)
        self.assertLess(time.time() - started, 0.25)
        self.assertEqual(brain.state, "closing")
        self.assertTrue(self._wait(lambda: bool(self._human_texts(brain))))
        self.assertIn("1条结论", self._human_texts(brain)[0])
        self.assertTrue(self._wait(lambda: brain.state == "closed"))
        self.assertEqual(engine.calls, 1)

    def test_flush_false_or_exception_uses_neutral_closing_wording(self):
        for label, kwargs in (
            ("false", {"result": False}),
            ("exception", {"exc": RuntimeError("ledger down")}),
        ):
            with self.subTest(label=label):
                engine = _FlushEngine(Path(self.tmp.name) / f"neutral-{label}.md",
                                      **kwargs)
                brain = self._brain(state="discussing", engine=engine)
                brain.transcript = [{"t": 1.0, "text": "大家讨论了很多", "turn_id": "1"}]
                brain.close_meeting(wait=True, timeout=3)
                lines = self._human_texts(brain)
                self.assertEqual(len(lines), 1)
                self.assertNotIn("没有识别到", lines[0])
                self.assertNotIn("已经整理", lines[0])
                self.assertIn("具体结论与待办请以纪要为准", lines[0])
                self.assertEqual(brain.state, "closed")

    def test_custom_closing_does_not_wait_for_flush_barrier(self):
        engine = _FlushEngine(Path(self.tmp.name) / "custom.md", delay=2.0)
        brain = self._brain(state="discussing", engine=engine)
        brain.event = {"closing": "这是大会定制收尾词。"}
        started = time.time()
        brain.close_meeting(wait=True, timeout=0.5)
        self.assertLess(time.time() - started, 1.5)
        self.assertFalse(engine.flush_calls[-1]["wait"])
        self.assertEqual(self._human_texts(brain)[-1], "这是大会定制收尾词。")
        self.assertEqual(brain.state, "closed")

    def test_await_close_settled_only_returns_after_write_and_closed(self):
        engine = _BlockingWriteEngine(Path(self.tmp.name) / "blocked.md")
        brain = self._brain(state="discussing", engine=engine)
        closer = threading.Thread(target=brain.close_meeting,
                                  kwargs={"wait": True, "timeout": 5}, daemon=True)
        closer.start()
        self.assertTrue(engine.entered.wait(2))
        self.assertFalse(brain._await_close_settled(0.1))
        self.assertEqual(brain.state, "closing")
        self.assertFalse(brain._close_finalized)
        result = {}
        waiter = threading.Thread(
            target=lambda: result.setdefault("settled", brain._await_close_settled(3)),
            daemon=True)
        waiter.start()
        time.sleep(0.2)
        self.assertTrue(waiter.is_alive())
        self.assertEqual(brain.state, "closing")
        engine.release.set()
        closer.join(3)
        waiter.join(3)
        self.assertFalse(closer.is_alive())
        self.assertEqual(result.get("settled"), True)
        self.assertEqual(brain.state, "closed")
        self.assertTrue(brain._close_finalized)
        self.assertEqual(engine.calls, 1)

    def test_finalize_timeout_drains_residual_queue_and_posts_interrupt(self):
        brain = self._brain(state="discussing")
        hold = threading.Event()
        brain._wait_speaking_done = lambda sid, timeout=60: hold.wait(5)
        brain.speak("正在播的旧句", kind="host")
        self.assertTrue(self._wait(lambda: brain._say_queue.unfinished_tasks == 1))
        brain.close_meeting(wait=True, timeout=0.3)
        self.assertEqual(brain.state, "closed")
        self.assertTrue(brain._say_queue.empty())
        self.assertIn("/interrupt_talk", [path for path, _ in brain.posts])
        hold.set()
        self.assertTrue(self._wait(lambda: brain._say_queue.unfinished_tasks == 0))

    def test_write_minutes_exception_settles_closed_and_records_error(self):
        brain = self._brain(state="discussing")
        boom = RuntimeError("disk full")
        brain.write_minutes = mock.Mock(side_effect=boom)
        brain.close_meeting(wait=True, timeout=2)
        self.assertEqual(brain.state, "closed")
        self.assertTrue(brain._close_finalized)
        self.assertTrue(brain._await_close_settled(0))
        self.assertIn("disk full", brain.error)
        self.assertEqual(brain.minutes_path, "")
        self.assertTrue(self._wait(lambda: brain._say_queue.unfinished_tasks == 0))

    def test_stop_defers_worker_release_until_inflight_write_finishes(self):
        engine = _BlockingWriteEngine(Path(self.tmp.name) / "stop.md")
        brain = self._brain(state="discussing", engine=engine)
        brain.close_meeting(wait=False, timeout=3)
        self.assertTrue(engine.entered.wait(2))
        with mock.patch.object(MeetingHost.close_meeting, "__defaults__", (True, 0.2)):
            started = time.time()
            brain.stop()
            self.assertLess(time.time() - started, 1.5)
        self.assertFalse(brain._speech_worker_closed)
        self.assertEqual(brain.state, "closing")
        engine.release.set()
        self.assertTrue(self._wait(lambda: brain.state == "closed", 3))
        self.assertTrue(self._wait(lambda: brain._speech_worker_closed, 3))
        self.assertEqual(engine.calls, 1)


if __name__ == "__main__":
    unittest.main()
