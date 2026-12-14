"""Offline K5/#146: slow primary requests must not hold the TTS consumer."""
from contextlib import ExitStack
from threading import Event, Lock, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
import requests

from tts import kuntai
from tts.base_tts import State


class InterruptTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        for key, value in (("FIRST_PIECE_FAST", True), ("FIRST_PIECE_HEAD", 1),
                           ("LOOKAHEAD_WORKERS", 3), ("SYNTH_RETRY", 1),
                           ("TTS_URL", "http://127.0.0.1:18802")):
            stack.enter_context(patch.object(kuntai, key, value))
        network = stack.enter_context(patch.object(
            requests.adapters.HTTPAdapter, "send", side_effect=AssertionError("offline")))
        stack.callback(network.assert_not_called)
        stack.enter_context(patch.object(kuntai.tts_status, "_lasterror", None))
        stack.enter_context(patch.object(kuntai, "BACKEND", "kuntai"))
        self.frames = []
        self.new_end, self.release, self.blocked = Event(), Event(), Event()
        self.fallback = Mock(return_value=True)
        self.tts = t = kuntai.KuntaiTTS(SimpleNamespace(fps=25),
                                       SimpleNamespace(put_audio_frame=self.frame))
        t._primary_ready = lambda: True
        t._speak_fallback = self.fallback
        t._split = lambda text: list(text)
        self.addCleanup(self.cleanup)

    def frame(self, chunk, ep):
        self.frames.append((int(chunk[0]), ep.get("status")))
        if self.frames[-1] == (1, "end"):
            self.new_end.set()

    def cleanup(self):
        self.release.set()
        self.tts.stop_tts()
        self.tts._pool.shutdown(wait=True)

    def start(self, text):
        done = Event()
        def speak():
            self.tts.txt_to_audio((text, {}))
            done.set()

        thread = Thread(target=speak, daemon=True)
        thread.start()
        self.assertTrue(self.blocked.wait(2))
        return done

    def slow(self, text, speed, sid):
        self.blocked.set()
        self.release.wait(3)
        return np.zeros(640, dtype=np.float32), 16000

    def test_single_piece_pause_does_not_wait_for_running_synth(self):
        self.tts._synth = self.slow
        done = self.start("甲")
        self.tts.state = State.PAUSE
        self.assertTrue(done.wait(0.4))
        self.assertEqual(self.frames, [])
        self.fallback.assert_not_called()

    def test_flush_while_waiting_for_lookahead_does_not_replay_or_emit_stale_end(self):
        first = Event()
        def synth(text, speed, sid):
            if text == "甲":
                return np.zeros(640, dtype=np.float32), 16000
            return self.slow(text, speed, sid)

        def frame(chunk, ep):
            self.frame(chunk, ep)
            if len(self.frames) == 2:
                first.set()

        self.tts.parent.put_audio_frame = frame
        self.tts._synth = synth
        done = self.start("甲乙")
        self.assertTrue(first.wait(1))
        self.tts.flush_talk()
        self.assertTrue(done.wait(0.4))
        self.assertEqual(self.frames, [(0, "start"), (0, None)])
        self.fallback.assert_not_called()

    def test_head_two_is_interruptible(self):
        self.tts._synth = self.slow
        with patch.object(kuntai, "FIRST_PIECE_HEAD", 2):
            done = self.start("甲乙丙")
            self.tts.flush_talk()
            self.assertTrue(done.wait(0.4))
        self.assertEqual(self.frames, [])

    def test_legacy_presynthesis_is_interruptible(self):
        self.tts._synth = self.slow
        with patch.object(kuntai, "FIRST_PIECE_FAST", False):
            done = self.start("甲乙丙丁戊己庚")
            self.tts.flush_talk()
            self.assertTrue(done.wait(0.4))
        self.assertEqual(self.frames, [])

    def test_real_queue_next_sentence_starts_before_old_http_returns(self):
        # The late posts fail, time out and succeed respectively. None may reset
        # an approval, retry, trip the breaker, trigger fallback or emit frames.
        stop = Event()
        seen, lock = [], Lock()
        gate = Mock(approved=False)

        def post(url, *, json, timeout):
            text = json["text"]
            with lock:
                seen.append(text)
                if len(seen) == 3:
                    self.blocked.set()
            if text != "新":
                self.release.wait(3)
                if text == "甲":
                    return SimpleNamespace(status_code=503)
                if text == "乙":
                    raise requests.Timeout("old request")
            return SimpleNamespace(status_code=200, content=b"wav")

        worker = Thread(target=self.tts.process_tts, args=(stop,), daemon=True)
        with patch.object(kuntai.requests, "post", side_effect=post), \
             patch.object(kuntai.sf, "read", return_value=(np.ones(640), 16000)) as decode, \
             patch.object(kuntai.voice_switch, "get_gate", return_value=gate):
            worker.start()
            try:
                self.tts.put_msg_txt("甲乙丙丁戊己庚")
                self.assertTrue(self.blocked.wait(2))
                self.tts.flush_talk()
                self.tts.put_msg_txt("新")
                self.assertTrue(self.new_end.wait(0.4))
                gate.approved = True
            finally:
                self.release.set()
                stop.set()
                worker.join(2)
                self.tts._pool.shutdown(wait=True)
        self.assertFalse(worker.is_alive())
        self.assertCountEqual(seen, list("甲乙丙新"))
        self.assertEqual(self.frames, [(1, "start"), (1, "end")])
        self.assertEqual(self.tts._fallback_until, 0.0)
        self.assertIsNone(self.tts._last_primary_error)
        gate.reset.assert_not_called()
        self.fallback.assert_not_called()
        decode.assert_called_once()

    def test_rapid_barge_in_keeps_a_fixed_backend_budget(self):
        calls = []
        def slow(text, speed, sid):
            calls.append(text)
            return self.slow(text, speed, sid)

        self.tts._synth = slow
        for _ in range(4):
            self.blocked.clear()
            done = self.start("甲")
            self.tts.flush_talk()
            self.assertTrue(done.wait(0.4))
            self.tts.state = State.RUNNING
        # All four original slots are occupied. Subsequent sentences must be
        # interruptible even *while acquiring* a slot, not queued without limit.
        for _ in range(8):
            trying = Event()
            acquire = self.tts._slots.acquire
            def enter(*args, **kwargs):
                trying.set()
                return acquire(*args, **kwargs)
            with patch.object(self.tts._slots, "acquire", side_effect=enter):
                done = self.start("乙")
                self.assertTrue(trying.wait(1))
                self.tts.flush_talk()
                self.assertTrue(done.wait(0.4))
            self.tts.state = State.RUNNING
        self.release.set()
        self.tts._pool.shutdown(wait=True)
        self.assertEqual(calls, ["甲"] * 4)
        self.assertEqual(self.frames, [])
        self.fallback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
