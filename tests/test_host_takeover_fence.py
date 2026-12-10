"""Host dispatch fencing: no HTTP server, microphone, model, or speaker is used."""
import os
import queue
import threading
import unittest
from unittest.mock import Mock, patch

from host import brain


class PausedGet(queue.Queue):
    """Park the first *already dequeued* line outside Queue's mutex."""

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


class TakeoverFenceTests(unittest.TestCase):
    def host(self, q=None):
        env = patch.dict(os.environ, {
            "HOST_FLOOR_V2": "0", "HOST_MINUTES_DISABLED": "1",
            "KB_ENABLED": "0", "HOST_STATE_SNAPSHOT": "0",
        })
        env.start()
        self.addCleanup(env.stop)
        if q is not None:
            with patch.object(brain.queue, "Queue", return_value=q):
                h = brain.MeetingHost(11)
        else:
            h = brain.MeetingHost(11)
        h.state = "discussing"
        h.snapshot_state_soon = lambda: None
        h._wait_speaking_done = lambda sid: None
        # Dispatch boundary, not hardware silence. Capture approved targets exactly.
        self.posts = []
        h._post = lambda path, payload: self.posts.append((path, dict(payload)))
        self.addCleanup(self.shutdown, h, q)
        return h

    def shutdown(self, h, q):
        if q is not None:
            q.release.set()
        h.release_speech_worker()
        h._worker.join(3)
        self.assertFalse(h._worker.is_alive(), "worker swallowed the shutdown sentinel")
        self.assertEqual(h._say_queue.unfinished_tasks, 0)

    def drain(self, h):
        q = h._say_queue
        with q.all_tasks_done:
            self.assertTrue(q.all_tasks_done.wait_for(lambda: q.unfinished_tasks == 0, 4))

    def lines(self):
        return [(p["sessionid"], p["text"]) for path, p in self.posts if path == "/human"]

    def dequeue_case(self, kind):
        q = PausedGet()
        h = self.host(q)
        h.speak("旧台词", kind=kind)
        self.assertTrue(q.dequeued.wait(3), "first item was not dequeued")
        h.speak("还在队列中的台词")
        h.set_standby(True)
        h.set_sessionid(22)    # reconnect is not authorization to replay
        h.set_standby(False)
        h.speak("新台词")
        q.release.set()
        self.drain(h)
        self.assertEqual(self.lines(), [(22, "新台词")])
        self.assertNotIn("旧台词", [r.get("text") for r in h.host_log])

    def test_dequeued_auto_and_queued_lines_do_not_replay_after_rebind(self):
        self.dequeue_case("host")

    def test_stale_operator_override_is_not_a_new_manual_command(self):
        self.dequeue_case("manual")

    def test_stale_closing_line_is_not_a_new_close_command(self):
        self.dequeue_case("closing")

    def answer_case(self, use_turn):
        h = self.host()
        entered, release = threading.Event(), threading.Event()
        exceptions = []

        def delayed(question):
            entered.set()
            if not release.wait(6):
                raise AssertionError("test did not release the pending answer")
            return "旧答复。", ["old-source"]

        def answer():
            try:
                h.answer_question("旧问题", turn=(h._turn_id, h.current) if use_turn else None)
            except BaseException as exc:
                exceptions.append(exc)

        h._make_answer = delayed
        t = threading.Thread(target=answer, daemon=True)
        t.start()
        try:
            self.assertTrue(entered.wait(3))
            h.set_standby(True)
            h.set_standby(False)
        finally:
            release.set()
            t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(exceptions, [])
        self.drain(h)
        self.assertEqual(self.lines(), [])
        self.assertNotIn("old-source", h.last_citations)
        h.speak("新问题的新答复。")
        self.drain(h)
        self.assertEqual(self.lines(), [(11, "新问题的新答复。")])

    def test_late_unbound_model_reply_does_not_resurrect_after_handback(self):
        self.answer_case(False)

    def test_late_turn_bound_model_reply_does_not_resurrect_after_handback(self):
        self.answer_case(True)

    def test_interrupt_failure_leaves_autospeech_inhibited_even_after_rebind(self):
        h = self.host()
        old_post = h._post

        def failed_cut(path, payload):
            old_post(path, payload)
            if path == "/interrupt_talk":
                raise RuntimeError("unconfirmed transport stop")

        h._post = failed_cut
        self.assertTrue(h.set_standby(True)["standby"])  # logical hold, not confirmed silence
        h.set_sessionid(22)
        h.speak("仍待命时不该自动播")
        self.drain(h)
        self.assertEqual(self.lines(), [])
        h.set_standby(False)
        h.speak("明确交回后才播")
        self.drain(h)
        self.assertEqual(self.lines(), [(22, "明确交回后才播")])

    def test_overlap_with_old_http_post_is_compensated_on_original_session(self):
        h = self.host()
        entered, release = threading.Event(), threading.Event()
        old_post = h._post

        def delayed_response(path, payload):
            if path == "/human" and payload["text"] == "已发请求的旧词":
                entered.set()
                if not release.wait(6):
                    raise AssertionError("test did not release transport")
            old_post(path, payload)  # response/acceptance recorded, not physical audio

        h._post = delayed_response
        h.speak("已发请求的旧词")
        try:
            self.assertTrue(entered.wait(3))
            h.set_standby(True)
            h.set_sessionid(22)
            h.set_standby(False)
            h.speak("切换后的新词")
        finally:
            release.set()
        self.drain(h)
        self.assertEqual(self.lines(), [(11, "已发请求的旧词"), (22, "切换后的新词")])
        old = next(i for i, (path, p) in enumerate(self.posts)
                   if path == "/human" and p["sessionid"] == 11)
        fresh = next(i for i, (path, p) in enumerate(self.posts)
                     if path == "/human" and p["sessionid"] == 22)
        self.assertIn(("/interrupt_talk", 11),
                      [(path, p["sessionid"]) for path, p in self.posts[old+1:fresh]])
        self.assertNotIn("已发请求的旧词", [r.get("text") for r in h.host_log])

    def test_pending_executor_job_does_not_start_old_answer_on_handback(self):
        h = self.host()
        captured = []
        def capture(fn, *args, **kwargs):
            captured.append(lambda: fn(*args, **kwargs))
        h._make_answer = lambda _: ("延迟执行的旧问题。", [])
        with patch.object(brain.ANSWER_WORKER, "submit", side_effect=capture):
            h.on_final("鲲语，请介绍明天的安排？")
        self.assertEqual(len(captured), 1)
        h.set_standby(True)
        h.set_standby(False)
        captured[0]()
        self.drain(h)
        self.assertEqual(self.lines(), [])

    def test_pause_replay_captured_before_takeover_cannot_resend(self):
        h = self.host()
        floor = Mock()
        floor.tick.return_value = True
        h.floor_v2, h.floor = True, floor
        def handover_during_retrieval():
            h.set_standby(True)
            h.set_standby(False)
            return "旧的剩余半句。"
        floor.resume_text.side_effect = handover_during_retrieval
        self.assertFalse(h._floor_tick())
        self.assertEqual(self.lines(), [])

    def test_interrupted_missing_session_retry_does_not_follow_new_binding(self):
        h = self.host()
        requested, release = threading.Event(), threading.Event()
        attempts = []
        old_post = h._post
        def old_sid_gone(path, payload):
            if path == "/human":
                attempts.append((payload["sessionid"], payload["text"]))
                if len(attempts) == 1:
                    requested.set()
                    if not release.wait(6):
                        raise AssertionError("test did not release missing-session response")
                    raise brain.SessionUnavailable("mock: old session removed")
            old_post(path, payload)
        h._post = old_sid_gone
        h.speak("待重试旧句")
        try:
            self.assertTrue(requested.wait(3))
            h.set_standby(True)
            h.set_sessionid(22)
            h.set_standby(False)
            h.speak("明确授权的新句")
        finally:
            release.set()
        self.drain(h)
        self.assertEqual(attempts, [(11, "待重试旧句"), (22, "明确授权的新句")])

    def test_explicit_new_operator_line_in_standby_still_works(self):
        h = self.host()
        h.set_standby(True)
        h.speak("编导手动纠正现场话术", kind="manual")
        self.drain(h)
        self.assertEqual(self.lines(), [(11, "编导手动纠正现场话术")])

    def test_taken_over_worker_shutdown_still_consumes_one_sentinel(self):
        q = PausedGet()
        h = self.host(q)
        h.speak("会后不得播放")
        self.assertTrue(q.dequeued.wait(3))
        h.set_standby(True)
        h.release_speech_worker()
        q.release.set()
        h._worker.join(3)
        self.assertFalse(h._worker.is_alive())
        self.assertEqual(self.lines(), [])
        self.assertEqual(q.unfinished_tasks, 0)


if __name__ == "__main__":
    unittest.main()
