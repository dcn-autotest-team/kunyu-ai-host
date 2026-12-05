"""Unit tests for Kuntai TTS first-piece streaming (no 150 service / network).

The fake _synth uses controlled delays and distinct sample values per piece so
feed order can be reconstructed from put_audio_frame calls.
"""
import threading
import time
import unittest

import numpy as np

from tts import kuntai
from tts.base_tts import State


# Each part is > MAX_PIECE_CHARS/2 so _split keeps them as three separate pieces.
PIECE_TEXTS = ["甲" * 19 + "，", "乙" * 19 + "，", "丙" * 19 + "。"]
TEXT = "".join(PIECE_TEXTS)
FPS = 25
CHUNK = 16000 // (FPS * 2)          # 320 samples = 20 ms
AUDIO_SAMPLES = 8000                # 0.5 s => exactly 25 chunks per piece
FRAMES_PER_PIECE = AUDIO_SAMPLES // CHUNK


class _Opt:
    fps = FPS


class _Parent:
    def __init__(self, on_frame=None):
        self.frames = []
        self._lock = threading.Lock()
        self._on_frame = on_frame

    def put_audio_frame(self, chunk, ep):
        value = round(float(chunk[0]), 2) if len(chunk) else 0.0
        with self._lock:
            self.frames.append((value, dict(ep)))
        if self._on_frame is not None:
            self._on_frame(len(self.frames), value, ep)

    def values(self):
        return [v for v, _ in self.frames]


class FirstPieceStreamTest(unittest.TestCase):
    def setUp(self):
        kuntai.FIRST_PIECE_FAST = True
        # This file pins the low-latency HEAD=1 path; HEAD=2/merge coverage lives
        # in tests/test_tts_gap.py.
        kuntai.FIRST_PIECE_HEAD = 1
        kuntai.MERGE_SHORT_FIRST = False
        self.events = []
        self._lock = threading.Lock()
        self.pieces = list(PIECE_TEXTS)
        # piece 0 fast, later pieces slow: they cannot be ready while piece 0 plays.
        self.synth_delays = [0.02, 0.8, 0.8]
        self.parent = _Parent(self._record_feed)
        self.tts = kuntai.KuntaiTTS(_Opt(), self.parent)
        self.tts._primary_ready = lambda: True
        self.tts._synth = self._fake_synth

    def tearDown(self):
        kuntai.FIRST_PIECE_FAST = True
        kuntai.FIRST_PIECE_HEAD = 1
        kuntai.MERGE_SHORT_FIRST = True

    def _record(self, event):
        with self._lock:
            self.events.append(event)

    def _record_feed(self, count, value, ep):
        self._record(("feed", value))

    def _fake_synth(self, text, speed, sid):
        idx = self.pieces.index(text)
        self._record(("synth_start", idx))
        time.sleep(self.synth_delays[idx])
        millionth = (idx + 1) * 0.1
        audio = np.full(AUDIO_SAMPLES, millionth, dtype=np.float32)
        self._record(("synth_done", idx))
        return audio, 16000

    def _run(self, text):
        self.tts.state = State.RUNNING
        self.tts.txt_to_audio((text, {}))

    def _event_index(self, name, idx):
        for i, ev in enumerate(self.events):
            if ev == (name, idx):
                return i
        self.fail(f"event {name} {idx} not recorded: {self.events}")

    def test_first_piece_fed_before_later_synth_completes(self):
        self._run(TEXT)
        last_first_feed = max(
            i for i, ev in enumerate(self.events) if ev == ("feed", 0.1)
        )
        for later in (1, 2):
            done = self._event_index("synth_done", later)
            self.assertLess(
                last_first_feed, done,
                f"piece 0 must be fully fed before piece {later} synth completes",
            )
        # Feeds strictly in piece order: 25 chunks of 0.1, then 0.2, then 0.3.
        self.assertEqual(
            self.parent.values(),
            [0.1] * FRAMES_PER_PIECE + [0.2] * FRAMES_PER_PIECE + [0.3] * FRAMES_PER_PIECE,
        )

    def test_status_start_and_end_exactly_once(self):
        self._run(TEXT)
        frames = self.parent.frames
        self.assertEqual(frames[0][1].get("status"), "start")
        self.assertEqual(self.parent.values()[0], 0.1)
        starts = [ep for _, ep in frames if ep.get("status") == "start"]
        ends = [ep for _, ep in frames if ep.get("status") == "end"]
        self.assertEqual(len(starts), 1)
        self.assertEqual(len(ends), 1)
        self.assertEqual(frames[-1][1].get("status"), "end")
        self.assertEqual(frames[-1][0], 0.3)
        self.assertEqual(frames[-1][1].get("text"), TEXT)

    def test_interrupt_stops_feeding_later_pieces(self):
        self.parent._on_frame = lambda count, value, ep: (
            setattr(self.tts, "state", State.PAUSE)
            if value == 0.1 and count >= FRAMES_PER_PIECE else None
        )
        self._run(TEXT)
        # Only piece 0 chunks plus the single zero end frame are allowed.
        self.assertNotIn(0.2, self.parent.values())
        self.assertNotIn(0.3, self.parent.values())
        self.assertEqual(len(self.parent.frames), FRAMES_PER_PIECE + 1)
        self.assertEqual(self.parent.frames[-1][1].get("status"), "end")
        self.assertAlmostEqual(self.parent.values()[-1], 0.0)

    def test_single_piece_has_start_and_end_without_extra_end_frame(self):
        self.pieces = ["甲" * 19 + "。"]
        self.synth_delays = [0.02]
        self._run(self.pieces[0])
        self.assertEqual(len(self.parent.frames), FRAMES_PER_PIECE)
        self.assertEqual(self.parent.frames[0][1].get("status"), "start")
        self.assertEqual(self.parent.frames[-1][1].get("status"), "end")
        ends = [ep for _, ep in self.parent.frames if ep.get("status") == "end"]
        self.assertEqual(len(ends), 1)

    def test_legacy_mode_waits_all_synth_then_keeps_order_and_end(self):
        kuntai.FIRST_PIECE_FAST = False
        self.synth_delays = [0.02, 0.3, 0.3]
        self._run(TEXT)
        first_feed = min(
            i for i, ev in enumerate(self.events) if isinstance(ev[1], float)
        )
        for idx in range(3):
            self.assertLess(
                self._event_index("synth_done", idx), first_feed,
                "legacy mode must not feed before all pieces are synthesized",
            )
        self.assertEqual(
            self.parent.values(),
            [0.1] * FRAMES_PER_PIECE + [0.2] * FRAMES_PER_PIECE + [0.3] * FRAMES_PER_PIECE,
        )
        ends = [ep for _, ep in self.parent.frames if ep.get("status") == "end"]
        self.assertEqual(len(ends), 1)


if __name__ == "__main__":
    unittest.main()
