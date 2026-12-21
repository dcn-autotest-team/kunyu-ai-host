"""Smart Turn v3.2 detector tests.

The 8.3 MB ONNX weights are not committed. Copy them from the Pipecat wheel
before running the model assertions::

    models/smart-turn-v3.2-cpu.onnx

onnxruntime is intentionally NOT installed in the shared venv. Run the tests
with the temporary numpy+onnxruntime environment::

    PYTHONPATH=C:/Users/54191/AppData/Local/Temp/turnenv \
        python -m unittest tests.test_turn_detector

Without onnxruntime the model tests skip with an explicit message; the
unavailable-fallback and KuntaiASR switch tests still run.
"""
import json
import os
import statistics
import unittest
import wave
from pathlib import Path

import numpy as np

from host.kuntai_asr import (
    SILENCE_FRAMES,
    SMART_TURN_EXTRA_SILENCE_FRAMES,
    SMART_TURN_MIN_SPEECH_FRAMES,
    KuntaiASR,
)
from host.turn_detector import TurnDetector

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
MODEL_PATH = ROOT / "models" / "smart-turn-v3.2-cpu.onnx"
FRAME_BYTES = 16000 * 2 // 10  # 100 ms, matches host.kuntai_asr

try:
    import onnxruntime  # noqa: F401
    HAS_ONNXRUNTIME = True
except Exception:
    HAS_ONNXRUNTIME = False


def _load_wav(name):
    with wave.open(str(FIXTURES / name), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise AssertionError(f"{name} must be mono int16")
        return w.readframes(w.getnframes()), w.getframerate()


def _json(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _append_silence(pcm, sample_rate, seconds=0.6):
    """Match the live path: flush happens after 6 x 100 ms silence frames."""
    return pcm + b"\x00" * int(round(sample_rate * seconds)) * 2


def main_slice(index, fraction=1.0, tail_silence=0.6):
    """PCM ending at ``fraction`` of meeting_main segment ``index``."""
    pcm, sample_rate = _load_wav("meeting_main.wav")
    seg = _json("meeting_main.json")["segments"][index]
    end = seg["start"] + (seg["end"] - seg["start"]) * fraction
    cut = int(end * sample_rate) * 2
    return _append_silence(pcm[:cut], sample_rate, tail_silence), sample_rate


def real_slice(seg_id, fraction=1.0, tail_silence=0.6, lead_silence=20.0, gap=0.4):
    """PCM ending at ``fraction`` of meeting_real_short segment ``seg_id``."""
    pcm, sample_rate = _load_wav("meeting_real_short.wav")
    start = lead_silence
    for seg in _json("meeting_real_short.json")["segments"]:
        duration = seg["samples"] / sample_rate
        if seg["seg"] == seg_id:
            end = start + duration * fraction
            cut = int(end * sample_rate) * 2
            return _append_silence(pcm[:cut], sample_rate, tail_silence), sample_rate
        start += duration + gap
    raise KeyError(seg_id)


class FakeDetector:
    """Stand-in for TurnDetector in KuntaiASR gating tests."""

    threshold = 0.85

    def __init__(self, complete):
        self.complete = complete
        self.calls = 0
        self.last_probability = 0.99 if complete else 0.01
        self.last_inference_ms = 1.0

    def is_complete(self, pcm_bytes, sample_rate=16000):
        self.calls += 1
        return self.complete


class SmartTurnModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not HAS_ONNXRUNTIME:
            raise unittest.SkipTest(
                "onnxruntime 未安装（共享 venv 故意不装）；"
                "请用 PYTHONPATH=C:/Users/54191/AppData/Local/Temp/turnenv 运行"
            )
        if not MODEL_PATH.is_file():
            raise unittest.SkipTest(
                f"缺少模型 {MODEL_PATH}；从 pipecat wheel 的 "
                "audio/turn/smart_turn/data/ 复制，模型不提交 git"
            )
        cls.detector = TurnDetector(model_path=str(MODEL_PATH))
        if not cls.detector.available():
            raise unittest.SkipTest(f"模型不可用: {cls.detector.last_error}")
        # Warm the ONNX graph once so latency assertions measure steady state.
        main_slice(6)
        cls.detector.is_complete(main_slice(6)[0])

    def assert_prob(self, pcm, sample_rate, threshold, above=True):
        complete = self.detector.is_complete(pcm, sample_rate)
        prob = self.detector.last_probability
        self.assertIsNotNone(prob, "detector did not record a probability")
        if above:
            self.assertGreater(prob, threshold, f"prob={prob:.4f}")
        else:
            self.assertLess(prob, 0.3, f"prob={prob:.4f}")
        self.assertEqual(complete, above)
        return prob

    def test_complete_sentence_end_meeting_main(self):
        for index in (1, 6):
            pcm, sr = main_slice(index)
            prob = self.assert_prob(pcm, sr, 0.85, above=True)
            print(f"\nmeeting_main seg {index} end prob={prob:.4f}")

    def test_complete_sentence_end_real_short(self):
        for seg_id in ("000000009", "000000019"):
            pcm, sr = real_slice(seg_id)
            prob = self.assert_prob(pcm, sr, 0.85, above=True)
            print(f"\nmeeting_real_short {seg_id} end prob={prob:.4f}")

    def test_obvious_half_sentence_is_incomplete(self):
        cases = [
            ("meeting_main seg 6 half", main_slice(6, fraction=0.5)),
            ("meeting_real_short 000000019 .6", real_slice("000000019", fraction=0.6)),
        ]
        for label, (pcm, sr) in cases:
            prob = self.assert_prob(pcm, sr, 0.3, above=False)
            print(f"\n{label} prob={prob:.4f}")

    def test_unavailable_model_returns_true(self):
        missing = TurnDetector(model_path=str(ROOT / "models" / "does-not-exist.onnx"))
        self.assertFalse(missing.available())
        pcm, sr = main_slice(6, fraction=0.5)
        self.assertTrue(missing.is_complete(pcm, sr))
        self.assertIsNone(missing.last_probability)

    def test_inference_error_returns_true(self):
        pcm, sr = main_slice(6, fraction=0.5)

        class BrokenSession:
            def run(self, *args, **kwargs):
                raise RuntimeError("synthetic onnx failure")

        original = self.detector._session
        self.detector._session = BrokenSession()
        try:
            self.assertTrue(self.detector.is_complete(pcm, sr))
        finally:
            self.detector._session = original
        self.assertIsNone(self.detector.last_probability)

    def test_inference_latency(self):
        pcm, sr = main_slice(6)
        samples = []
        for _ in range(5):
            self.detector.is_complete(pcm, sr)
            samples.append(self.detector.last_inference_ms)
        median = statistics.median(samples)
        self.assertLess(median, 500.0, f"median inference {median:.1f}ms")
        print("\nlatency ms:", ", ".join(f"{x:.1f}" for x in samples))


class KuntaiSmartTurnGateTest(unittest.TestCase):
    def _make_asr(self, enabled):
        old = os.environ.get("HOST_SMART_TURN")
        os.environ["HOST_SMART_TURN"] = "1" if enabled else "0"
        try:
            asr = KuntaiASR(on_final=lambda text: None)
        finally:
            if old is None:
                os.environ.pop("HOST_SMART_TURN", None)
            else:
                os.environ["HOST_SMART_TURN"] = old
        asr.connected = True
        return asr

    @staticmethod
    def _feed(asr, speech_frames, silence_frames=0):
        speech = np.full(FRAME_BYTES // 2, int(0.1 * 32767), dtype=np.int16).tobytes()
        silence = b"\x00" * FRAME_BYTES
        for _ in range(speech_frames):
            asr.send_pcm(speech)
        for _ in range(silence_frames):
            asr.send_pcm(silence)

    def test_switch_off_does_not_construct_detector(self):
        asr = self._make_asr(enabled=False)
        self.assertIsNone(asr._smart_turn)
        self._feed(asr, 30, SILENCE_FRAMES)
        self.assertEqual(asr.sent, 1)
        self.assertFalse(asr._smart_turn_waiting)

    def test_switch_on_complete_flushes_at_six_frames(self):
        asr = self._make_asr(enabled=True)
        fake = FakeDetector(complete=True)
        asr._smart_turn = fake
        self._feed(asr, SMART_TURN_MIN_SPEECH_FRAMES, SILENCE_FRAMES)
        self.assertEqual(fake.calls, 1)
        self.assertEqual(asr.sent, 1)

    def test_switch_on_incomplete_waits_twelve_frames(self):
        asr = self._make_asr(enabled=True)
        fake = FakeDetector(complete=False)
        asr._smart_turn = fake
        self._feed(asr, SMART_TURN_MIN_SPEECH_FRAMES, SILENCE_FRAMES)
        self.assertEqual(fake.calls, 1)
        self.assertTrue(asr._smart_turn_waiting)
        self.assertEqual(asr.sent, 0)
        self._feed(asr, 0, SMART_TURN_EXTRA_SILENCE_FRAMES)
        self.assertEqual(asr.sent, 1)
        self.assertFalse(asr._smart_turn_waiting)

    def test_new_speech_during_wait_continues_utterance(self):
        asr = self._make_asr(enabled=True)
        fake = FakeDetector(complete=False)
        asr._smart_turn = fake
        self._feed(asr, SMART_TURN_MIN_SPEECH_FRAMES, SILENCE_FRAMES)
        self.assertEqual(fake.calls, 1)
        self._feed(asr, 5)
        self.assertFalse(asr._smart_turn_waiting)
        self.assertEqual(asr._silence_frames, 0)
        self._feed(asr, 0, SILENCE_FRAMES)
        self.assertEqual(fake.calls, 2)
        self.assertTrue(asr._smart_turn_waiting)
        self._feed(asr, 0, SMART_TURN_EXTRA_SILENCE_FRAMES)
        self.assertEqual(asr.sent, 1)

    def test_short_command_never_calls_detector(self):
        asr = self._make_asr(enabled=True)
        fake = FakeDetector(complete=False)
        asr._smart_turn = fake
        self._feed(asr, 10, SILENCE_FRAMES)  # "下一项 / 散会" territory
        self.assertEqual(fake.calls, 0)
        self.assertEqual(asr.sent, 1)

    def test_default_on_when_env_unset(self):
        from host.kuntai_asr import _smart_turn_enabled
        old = os.environ.pop("HOST_SMART_TURN", None)
        try:
            self.assertTrue(_smart_turn_enabled())   # 默认开
            for value in ("0", "false", "off", "no"):
                os.environ["HOST_SMART_TURN"] = value
                self.assertFalse(_smart_turn_enabled())
            os.environ["HOST_SMART_TURN"] = "1"
            self.assertTrue(_smart_turn_enabled())
        finally:
            if old is None:
                os.environ.pop("HOST_SMART_TURN", None)
            else:
                os.environ["HOST_SMART_TURN"] = old


if __name__ == "__main__":
    unittest.main()
