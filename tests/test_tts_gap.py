"""Gap-focused tests for the Kuntai TTS first-piece pipeline (no network).

Synthetic delays reproduce the measured risk shape: the first piece carries only
0.3 s of audio while the next piece needs 1.2 s to synthesize. HEAD=2 must start
sound no later than the second piece's completion; HEAD=1 may block waiting for
the next piece but must never insert fake silence frames.
"""
import threading
import time
import unittest

import numpy as np

from tts import kuntai
from tts.base_tts import State


FPS = 25
CHUNK = 16000 // (FPS * 2)          # 320 samples = 20 ms
SHORT_SAMPLES = 4800                # 0.3 s, the risky first piece
LONG_SAMPLES = 16000                # 1.0 s


class _Opt:
    fps = FPS


class _Parent:
    def __init__(self):
        self.frames = []
        self.feed_times = []
        self._lock = threading.Lock()

    def put_audio_frame(self, chunk, ep):
        value = round(float(chunk[0]), 2) if len(chunk) else 0.0
        with self._lock:
            self.frames.append((value, dict(ep)))
            self.feed_times.append(time.perf_counter())

    def values(self):
        return [v for v, _ in self.frames]


class GapTest(unittest.TestCase):
    def setUp(self):
        kuntai.FIRST_PIECE_FAST = True
        kuntai.FIRST_PIECE_HEAD = 1
        kuntai.MERGE_SHORT_FIRST = False
        self._old_head = 1
        self.lock = threading.Lock()
        self.synth_started = {}
        self.synth_done = {}
        self.delays = {}
        self.samples = {}
        self.values = {}
        self.parent = _Parent()
        self.tts = kuntai.KuntaiTTS(_Opt(), self.parent)
        self.tts._primary_ready = lambda: True
        self.tts._synth = self._fake_synth
        self.pieces = []

    def tearDown(self):
        kuntai.FIRST_PIECE_FAST = True
        kuntai.FIRST_PIECE_HEAD = 1
        kuntai.MERGE_SHORT_FIRST = True

    def _fake_synth(self, text, speed, sid):
        idx = self.pieces.index(text)
        with self.lock:
            self.synth_started[idx] = time.perf_counter()
        time.sleep(self.delays[idx])
        with self.lock:
            self.synth_done[idx] = time.perf_counter()
        audio = np.full(self.samples[idx], self.values[idx], dtype=np.float32)
        return audio, 16000

    def _run(self, text):
        self.tts.state = State.RUNNING
        self.tts.txt_to_audio((text, {}))

    def _frames(self, value):
        return sum(1 for v, _ in self.parent.frames if v == value)

    def test_head2_first_sound_waits_second_piece_and_skips_slow_third(self):
        # Piece 0 is short (0.3 s); piece 1 needs 1.2 s; piece 2 is slower (1.6 s).
        self.pieces = ["甲" * 19 + "，", "乙" * 19 + "，", "丙" * 19 + "。"]
        self.delays = {0: 0.05, 1: 1.2, 2: 1.6}
        self.samples = {0: SHORT_SAMPLES, 1: LONG_SAMPLES, 2: LONG_SAMPLES}
        self.values = {0: 0.1, 1: 0.2, 2: 0.3}
        kuntai.FIRST_PIECE_HEAD = 2
        self._run("".join(self.pieces))

        first_feed = self.parent.feed_times[0]
        p1_done = self.synth_done[1]
        p2_done = self.synth_done[2]
        # Waited for piece 1 (not fed early), but did not wait for piece 2.
        self.assertGreaterEqual(first_feed, p1_done - 0.005)
        self.assertLess(first_feed, p2_done - 0.05)
        self.assertLess(first_feed - p1_done, 0.15)

        # start/end exactly once, first chunk from piece 0 and final from piece 2.
        statuses = [ep.get("status") for _, ep in self.parent.frames]
        self.assertEqual(statuses.count("start"), 1)
        self.assertEqual(statuses.count("end"), 1)
        self.assertEqual(statuses[0], "start")
        self.assertEqual(statuses[-1], "end")
        self.assertEqual(self._frames(0.1), SHORT_SAMPLES // CHUNK)
        self.assertEqual(self._frames(0.2), LONG_SAMPLES // CHUNK)
        self.assertEqual(self._frames(0.3), LONG_SAMPLES // CHUNK)

    def test_head1_blocks_for_next_piece_without_fake_silence(self):
        self.pieces = ["甲" * 19 + "，", "乙" * 19 + "。"]
        self.delays = {0: 0.05, 1: 1.2}
        self.samples = {0: SHORT_SAMPLES, 1: LONG_SAMPLES}
        self.values = {0: 0.1, 1: 0.2}
        kuntai.FIRST_PIECE_HEAD = 1
        self._run("".join(self.pieces))

        p0_frames = SHORT_SAMPLES // CHUNK
        # While piece 1 is still synthesizing, exactly piece 0's chunks are out
        # and nothing else: no silence padding was emitted.
        with self.lock:
            p1_done = self.synth_done[1]
        times_before = [t for t in self.parent.feed_times if t < p1_done]
        self.assertEqual(len(times_before), p0_frames)
        self.assertEqual(self._frames(0.1), p0_frames)

        first_p1 = min(t for t in self.parent.feed_times if t >= p1_done - 0.001)
        self.assertGreaterEqual(first_p1, p1_done - 0.005)
        self.assertEqual(self._frames(0.2), LONG_SAMPLES // CHUNK)
        # Only real audio and the final end marker, never inserted zeros.
        self.assertNotIn(0.0, self.parent.values())
        self.assertEqual(len(self.parent.frames), p0_frames + LONG_SAMPLES // CHUNK)
        statuses = [ep.get("status") for _, ep in self.parent.frames]
        self.assertEqual(statuses.count("start"), 1)
        self.assertEqual(statuses.count("end"), 1)

    def test_short_first_clause_is_merged_by_default(self):
        text = "各位好，我是本次会议的AI主持鲲语。今天有三项议程：开场与议程说明、项目进展同步。"
        kuntai.MERGE_SHORT_FIRST = True
        merged = self.tts._split(text)
        self.assertTrue(merged[0].startswith("各位好，"))
        self.assertGreaterEqual(len(merged[0]), kuntai.MIN_FIRST_PIECE_CHARS)
        kuntai.MERGE_SHORT_FIRST = False
        legacy = self.tts._split(text)
        self.assertEqual(legacy[0], "各位好，")
        self.assertTrue(any(len(p) < 8 for p in legacy))

    def test_head2_single_piece_keeps_start_and_end(self):
        self.pieces = ["甲" * 19 + "。"]
        self.delays = {0: 0.05}
        self.samples = {0: SHORT_SAMPLES}
        self.values = {0: 0.1}
        kuntai.FIRST_PIECE_HEAD = 2
        self._run(self.pieces[0])
        self.assertEqual(len(self.parent.frames), SHORT_SAMPLES // CHUNK)
        self.assertEqual(self.parent.frames[0][1].get("status"), "start")
        self.assertEqual(self.parent.frames[-1][1].get("status"), "end")

    def test_long_first_clause_is_hard_capped(self):
        # K1 回归：无标点/超长首句曾整段进首片（_max_chunks 只切后续分片），
        # 首包要等一次超长合成，甚至超时。
        for text in ("长" * 100, "甲" * 60 + "。"):
            pieces = self.tts._split(text)
            self.assertTrue(
                all(len(p) <= kuntai.MAX_PIECE_CHARS for p in pieces), pieces
            )
            self.assertEqual("".join(pieces), text)


class MidSentenceFailureTest(unittest.TestCase):
    def test_failure_after_first_piece_does_not_replay(self):
        pieces = ["甲" * 19 + "，", "乙" * 19 + "。"]
        parent = _Parent()
        tts = kuntai.KuntaiTTS(_Opt(), parent)
        tts._primary_ready = lambda: True

        def fake_synth(text, speed, sid):
            if text == pieces[0]:
                return np.full(SHORT_SAMPLES, 0.1, dtype=np.float32), 16000
            return None, None

        tts._synth = fake_synth
        fallback_calls = []
        tts._speak_fallback = lambda text, ev: fallback_calls.append(text) or True
        tts.state = State.RUNNING
        tts.txt_to_audio(("".join(pieces), {}))

        # 首片已经播出去了，不能再让兜底把整句重播一遍。
        self.assertEqual(fallback_calls, [])
        self.assertEqual(parent.values()[-1], 0.0)
        statuses = [ep.get("status") for _, ep in parent.frames]
        self.assertEqual(statuses.count("start"), 1)
        self.assertEqual(statuses.count("end"), 1)

    def test_legacy_presynth_mid_failure_does_not_replay(self):
        pieces = ["甲" * 19 + "，", "乙" * 19 + "。"]
        parent = _Parent()
        tts = kuntai.KuntaiTTS(_Opt(), parent)
        tts._primary_ready = lambda: True

        def fake_synth(text, speed, sid):
            if text == pieces[0]:
                return np.full(SHORT_SAMPLES, 0.1, dtype=np.float32), 16000
            return None, None

        tts._synth = fake_synth
        fallback_calls = []
        tts._speak_fallback = lambda text, ev: fallback_calls.append(text) or True
        tts.state = State.RUNNING
        old = kuntai.FIRST_PIECE_FAST
        kuntai.FIRST_PIECE_FAST = False
        try:
            tts.txt_to_audio(("".join(pieces), {}))
        finally:
            kuntai.FIRST_PIECE_FAST = old
        self.assertEqual(fallback_calls, [])
        self.assertEqual(parent.values()[-1], 0.0)


if __name__ == "__main__":
    unittest.main()
