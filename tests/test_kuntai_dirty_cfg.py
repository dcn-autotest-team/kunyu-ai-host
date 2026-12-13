"""Issue #144: malformed per-sentence settings must not eat the whole cue."""
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from tts import kuntai


class KuntaiConfigTest(unittest.TestCase):
    def setUp(self):
        # Nonzero SID catches the difference between "missing" and explicit 0.
        defaults = patch.multiple(kuntai, DEFAULT_SPEED=1.1, DEFAULT_SID=9)
        defaults.start()
        self.addCleanup(defaults.stop)
        self.parent = SimpleNamespace(put_audio_frame=Mock())
        self.tts = kuntai.KuntaiTTS(SimpleNamespace(fps=25), self.parent)

    def test_valid_and_missing_settings(self):
        with patch.object(kuntai.logger, "warning") as warn:
            self.assertEqual(self.tts._cfg(None), (1.1, 9))
            self.assertEqual(self.tts._cfg({"tts": {}}), (1.1, 9))
            for speed, sid in [(0.5, 0), ("1.25", "4"), (2, 7)]:
                self.assertEqual(self.tts._cfg({"tts": {"speed": speed, "sid": sid}}),
                                 (float(speed), int(sid)))
            warn.assert_not_called()

    def test_bad_fields_are_independent_and_speed_is_bounded(self):
        for raw, expected in [
            (0, 0.5), ("-2", 0.5), (3.5, 2.0), ("9", 2.0), ("fast", 1.1),
            (float("nan"), 1.1), ("NaN", 1.1), (float("inf"), 1.1),
            (10**400, 1.1), (None, 1.1), ([], 1.1), ({}, 1.1), (True, 1.1),
        ]:
            with self.subTest(speed=raw):
                self.assertEqual(self.tts._cfg({"tts": {"speed": raw, "sid": 5}}),
                                 (expected, 5))
        for raw in ("abc", "", None, [], {}, True, 1.5, float("nan"), float("inf")):
            with self.subTest(sid=raw):
                self.assertEqual(self.tts._cfg({"tts": {"speed": "1.4", "sid": raw}}),
                                 (1.4, 9))
        self.assertEqual(self.tts._cfg({"tts": ["not a mapping"]}), (1.1, 9))

    def test_warnings_deduplicate_by_field_without_logging_input(self):
        with patch.object(kuntai.logger, "warning") as warn:
            for _ in range(3):
                self.tts._cfg({"tts": {"speed": "secret-text", "sid": "secret-text"}})
                self.tts._cfg({"tts": {"speed": float("nan")}})
                self.tts._cfg({"tts": {"speed": 10}})
            self.assertEqual(warn.call_count, 4)
            messages = [args[0] % args[1:] for args, _ in warn.call_args_list]
            self.assertEqual(sum("tts.sid" in msg for msg in messages), 1)
            self.assertEqual(sum("tts.speed" in msg for msg in messages), 3)
            self.assertNotIn("secret-text", " ".join(messages))

    def test_queue_does_not_drop_bad_or_next_good_cue(self):
        stop = Event()
        frames = []
        self.parent.put_audio_frame = lambda chunk, ep: frames.append(
            (ep["cue"], ep.get("status"), bool(np.any(chunk))))
        configs = [{"speed": "fast", "sid": 4}, {"speed": "1.3", "sid": "abc"},
                   {"speed": "fast", "sid": "abc"}, {"speed": "1.2", "sid": "7"}]
        # Quit on the final queue completion even if a cue produces zero frames.
        def finished(generation, token):
            if self.tts.msgqueue.empty():
                stop.set()

        self.parent._finish_tts_generation = finished
        self.tts._primary_ready = lambda: True
        self.tts._synth = Mock(return_value=(np.ones(self.tts.chunk * 2, np.float32), 16000))
        for i, cfg in enumerate(configs):
            self.tts.put_msg_txt(f"第{i}句", {"cue": i, "tts": cfg})
        with patch.object(kuntai.logger, "exception") as error:
            self.tts.process_tts(stop)
            error.assert_not_called()
        self.assertEqual([c.args[1:] for c in self.tts._synth.call_args_list],
                         [(1.1, 4), (1.3, 9), (1.1, 9), (1.2, 7)])
        self.assertEqual(frames, [(i, status, True) for i in range(4)
                                  for status in ("start", "end")])

    def test_fallback_receives_clean_copy_only_after_approval(self):
        event = {"tts": {"speed": "fast", "sid": "abc", "ref_file": "v"}, "cue": 3}
        self.tts._primary_ready = lambda: False
        self.tts._sense = Mock(return_value=object())
        self.tts._speak_with = Mock(return_value=2)
        with patch.object(kuntai.voice_switch, "get_gate") as gate, \
                patch.object(kuntai, "BACKEND"), patch.object(kuntai, "_mark_error"), \
                patch.object(kuntai, "_mark_ok"):
            gate.return_value.allow.return_value = False
            self.tts.txt_to_audio(("测试", event))
            self.tts._sense.assert_not_called()
            self.tts._speak_with.assert_not_called()
            gate.return_value.allow.return_value = True
            self.tts.txt_to_audio(("测试", event))
        self.tts._speak_with.assert_called_once_with(
            self.tts._sense.return_value, "测试",
            {"tts": {"speed": 1.1, "sid": 9, "ref_file": "v"}, "cue": 3})
        self.assertEqual(event["tts"], {"speed": "fast", "sid": "abc", "ref_file": "v"})


if __name__ == "__main__":
    unittest.main()
