"""ZipVoice CPU sidecar client / slow-supply fallback tests (2026-12-24)."""
from __future__ import annotations

import os
import unittest
from unittest import mock

from tts import zipvoice


class FakeParent:
    def __init__(self):
        self.frames = []

    def put_audio_frame(self, frame, eventpoint=None):
        self.frames.append((frame.copy(), dict(eventpoint or {})))


class SplitTest(unittest.TestCase):
    def test_splits_chinese_punctuation_and_merges_short_clause(self):
        parts = zipvoice.split_sentences(
            "各位来宾，请稍候。今天的会议到这里，我是小泰。")
        self.assertEqual(parts[0], "各位来宾，请稍候。")
        self.assertTrue(any("我是小泰" in p for p in parts))
        self.assertEqual("".join(parts), "各位来宾，请稍候。今天的会议到这里，我是小泰。")

    def test_long_no_punctuation_is_bounded(self):
        parts = zipvoice.split_sentences("长" * 250)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= zipvoice.MAX_SENTENCE_CHARS for p in parts))

    def test_empty(self):
        self.assertEqual(zipvoice.split_sentences("  "), [])


class UrlAndLanguageTest(unittest.TestCase):
    def test_url_env_off_values(self):
        for value in ("", "0", "off", "false", "no", "none"):
            with mock.patch.dict(os.environ, {"KUNYU_TTS_ZIPVOICE_URL": value}):
                self.assertEqual(zipvoice.sidecar_url(), "")
        with mock.patch.dict(os.environ, {"KUNYU_TTS_ZIPVOICE_URL": "http://127.0.0.1:18920/"}):
            self.assertEqual(zipvoice.sidecar_url(), "http://127.0.0.1:18920")

    def test_mixed_latin_skipped_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("KUNYU_TTS_ZIPVOICE_ALLOW_ENGLISH", None)
            self.assertTrue(zipvoice.can_handle("中文台词，中文为主"))
            self.assertFalse(zipvoice.can_handle("这里提到 KPI 和 SDK"))
        with mock.patch.dict(os.environ, {"KUNYU_TTS_ZIPVOICE_ALLOW_ENGLISH": "1"}):
            self.assertTrue(zipvoice.can_handle("这里提到 KPI 和 SDK"))


class SpeakTest(unittest.TestCase):
    LONG_TEXT = "第一句话再长一点吧。第二句话也要足够长。"
    LONG_PARTS = ["第一句话再长一点吧。", "第二句话也要足够长。"]

    def _speak(self, parent, parts, *, fetch, state_ok=None, text=LONG_TEXT):
        import numpy as np
        chunk = 16
        samples = [
            (np.arange(chunk * 2, dtype=np.float32) + i * 1000) / 1000.0
            for i in range(len(parts))
        ]
        calls = []

        def fake_fetch(url, part, timeout):
            calls.append((url, part, timeout))
            value = fetch(len(calls) - 1, part)
            if isinstance(value, Exception):
                raise value
            return samples[len(calls) - 1]

        with mock.patch.object(zipvoice, "_fetch_sentence", side_effect=fake_fetch):
            outcome = zipvoice.speak(
                parent, (text, {"kind": "next"}),
                state_ok=state_ok or (lambda: True),
                chunk=chunk, sample_rate=16000,
                url="http://zv.invalid", timeout=5.0,
            )
        return outcome, calls, samples

    def test_streams_all_sentences_with_one_start_and_end(self):
        parent = FakeParent()
        outcome, calls, samples = self._speak(
            parent, self.LONG_PARTS, fetch=lambda i, part: None)
        self.assertEqual(outcome, "done")
        self.assertEqual([c[1] for c in calls], self.LONG_PARTS)
        statuses = [ep.get("status") for _, ep in parent.frames]
        self.assertEqual(statuses[0], "start")
        self.assertEqual(statuses[-1], "end")
        self.assertEqual(statuses.count("start"), 1)
        self.assertEqual(statuses.count("end"), 1)
        audio = [f for f, ep in parent.frames if ep.get("status") != "end"]
        got_len = sum(f.shape[0] for f in audio)
        self.assertEqual(got_len, sum(s.shape[0] for s in samples))
        # start event carries full line + downstream metadata; audio frames are 20ms.
        self.assertEqual(parent.frames[0][1].get("kind"), "next")
        self.assertTrue(all(f.shape[0] == 16 for f, _ in parent.frames))

    def test_first_sentence_failure_before_audio_is_unavailable(self):
        parent = FakeParent()
        outcome, _, _ = self._speak(
            parent, self.LONG_PARTS,
            fetch=lambda i, part: RuntimeError("connect refused"))
        self.assertEqual(outcome, "unavailable")
        self.assertEqual(parent.frames, [])

    def test_failure_after_audio_is_partial_and_sends_end(self):
        parent = FakeParent()
        outcome, _, _ = self._speak(
            parent, self.LONG_PARTS,
            fetch=lambda i, part: None if i == 0 else RuntimeError("sidecar died"))
        self.assertEqual(outcome, "partial")
        self.assertGreater(len(parent.frames), 2)
        self.assertEqual(parent.frames[-1][1].get("status"), "end")

    def test_interrupt_before_second_sentence(self):
        parent = FakeParent()
        state = {"ok": True}
        calls = {"n": 0}

        def fake_fetch(url, part, timeout):
            calls["n"] += 1
            if calls["n"] == 1:
                state["ok"] = False
            import numpy as np
            return np.ones(16, dtype=np.float32)

        with mock.patch.object(zipvoice, "_fetch_sentence", side_effect=fake_fetch):
            outcome = zipvoice.speak(
                parent, (self.LONG_TEXT, {}),
                state_ok=lambda: state["ok"],
                chunk=16, url="http://zv.invalid", timeout=5.0,
            )
        self.assertEqual(outcome, "interrupted")
        self.assertNotIn("end", [ep.get("status") for _, ep in parent.frames])
        self.assertEqual(calls["n"], 1)

    def test_no_url_returns_unavailable_without_network(self):
        parent = FakeParent()
        with mock.patch.object(zipvoice, "_fetch_sentence") as fetch:
            outcome = zipvoice.speak(
                parent, ("中文台词。", {}), state_ok=lambda: True, url="")
        self.assertEqual(outcome, "unavailable")
        fetch.assert_not_called()
        self.assertEqual(parent.frames, [])


if __name__ == "__main__":
    unittest.main()
