"""Pure-numpy tests for the external capture app's AEC / VAD / pipeline.

No sound card, no network, no server: synthetic far-end echo lets the NLMS
filter converge and the assertions measure real cancellation (ERLE),
double-talk protection (near-end speech survives) and VAD behaviour.
"""
import math
import sys
import unittest
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from capture_app.aec import (DelayEstimator, EchoCanceller, EnergyZcrVad,
                             zero_crossing_rate)
from capture_app.capture_app import (CapturePipeline, StreamResampler,
                                     build_ws_url)

SR = 16000


def _speech_like(seconds, seed=7):
    """Band-limited noise with a slow speech-like envelope (far-end ref)."""
    rng = np.random.default_rng(seed)
    n = int(SR * seconds)
    noise = rng.standard_normal(n).astype(np.float32)
    kernel = np.ones(5, dtype=np.float32) / 5.0
    ref = np.convolve(noise, kernel, mode="same")
    envelope = 0.15 + 0.85 * (0.5 + 0.5 * np.sin(
        2 * np.pi * 0.7 * np.arange(n) / SR))
    return (ref * envelope * 0.4).astype(np.float32)


def _echo_path(ref, delay=240, gain=0.35):
    echo = np.zeros_like(ref)
    echo[delay:] = gain * ref[:-delay]
    echo = np.convolve(echo, np.array([0.1, 0.2, 0.4, 0.2, 0.1],
                                      dtype=np.float32), mode="same")
    return echo.astype(np.float32)


class DelayEstimatorTest(unittest.TestCase):
    def test_estimates_positive_microphone_lag(self):
        ref = _speech_like(2.0)
        mic = _echo_path(ref, delay=240, gain=0.3)
        est = DelayEstimator(SR)
        lag = est.update(mic, ref)
        self.assertEqual(lag, 240)
        self.assertGreater(est.last_correlation, 0.5)

    def test_silence_keeps_previous_lag(self):
        est = DelayEstimator(SR)
        est.update(_echo_path(_speech_like(1.5), delay=160), _speech_like(1.5))
        self.assertEqual(est.lag_samples, 160)
        before = est.lag_samples
        est.update(np.zeros(1600, dtype=np.float32),
                   np.zeros(1600, dtype=np.float32))
        self.assertEqual(est.lag_samples, before)


class EchoCancellerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ref = _speech_like(16.0, seed=11)
        cls.echo = _echo_path(cls.ref, delay=240, gain=0.35)
        rng = np.random.default_rng(12)
        cls.mic = (cls.echo + 0.002 * rng.standard_normal(cls.ref.size)
                   ).astype(np.float32)
        cls.aec = EchoCanceller(SR, filter_ms=64, mu=0.6)
        cls.outputs = []
        for i in range(0, cls.mic.size - 1599, 1600):
            out, info = cls.aec.process(cls.mic[i:i + 1600],
                                        cls.ref[i:i + 1600])
            cls.outputs.append(out)
        cls.out = np.concatenate(cls.outputs)

    def test_erle_improves_and_filter_converges(self):
        # 用同一段麦克风信号计算收敛前/后的 ERLE（回声抑制量）。
        def segment_erle(seconds_from, seconds_to):
            a, b = seconds_from * SR, seconds_to * SR
            mic_pow = float(np.mean(self.mic[a:b].astype(np.float64) ** 2))
            out_pow = float(np.mean(self.out[a:b].astype(np.float64) ** 2))
            return 10 * np.log10(max(mic_pow, 1e-12) / max(out_pow, 1e-12))

        early = segment_erle(0, 2)
        late = segment_erle(11, 16)
        self.assertGreater(late, 12.0)
        self.assertGreater(late, early + 1.0)
        self.assertGreater(self.aec.erle_db, 10.0)
        self.assertTrue(self.aec.info()["converged"])
        self.assertEqual(self.aec.info()["double_talk_frames"], 0)

    def test_double_talk_keeps_near_end_speech(self):
        # 先只用回声收敛，然后再叠加近端语音：DTD 应冻结自适应，输出保留近端。
        aec = EchoCanceller(SR, filter_ms=64, mu=0.6)
        start = 12 * SR
        for i in range(0, start, 1600):
            aec.process(self.mic[i:i + 1600], self.ref[i:i + 1600])
        self.assertTrue(aec.info()["converged"])
        t = np.arange(self.ref.size) / SR
        near = (0.25 * np.sin(2 * np.pi * 330 * t)
                * (np.sin(2 * np.pi * 1.3 * t) > 0)).astype(np.float32)
        mixed = (self.mic + near).astype(np.float32)
        outs = []
        dt_frames = 0
        vad_frames = 0
        vad = EnergyZcrVad(threshold_db=-35.0, zcr_max=0.45)
        for i in range(start, mixed.size - 1599, 1600):
            out, info = aec.process(mixed[i:i + 1600], self.ref[i:i + 1600])
            outs.append(out)
            dt_frames += int(info["double_talk"])
            vad_frames += int(vad.analyze(out).is_speech)
        out = np.concatenate(outs)
        near_seg = near[start:start + out.size]
        self.assertGreater(dt_frames, 0)
        self.assertGreater(vad_frames, 0)
        self.assertGreater(np.corrcoef(out, near_seg)[0, 1], 0.5)
        self.assertGreater(float(np.sqrt(np.mean(out ** 2))), 0.05)
        self.assertGreater(aec.erle_db, 8.0)

    def test_double_talk_flag_never_set_without_near_end(self):
        aec = EchoCanceller(SR, filter_ms=64, mu=0.6)
        for i in range(0, 6 * SR, 1600):
            _, info = aec.process(self.mic[i:i + 1600], self.ref[i:i + 1600])
        self.assertFalse(aec.last_double_talk)


class VadTest(unittest.TestCase):
    def test_silence_tone_and_noise(self):
        vad = EnergyZcrVad(threshold_db=-35.0, zcr_max=0.45)
        self.assertFalse(vad.analyze(np.zeros(1600, dtype=np.float32)).is_speech)
        tone = 0.2 * np.sin(2 * np.pi * 440 * np.arange(1600) / SR)
        result = vad.analyze(tone.astype(np.float32))
        self.assertTrue(result.is_speech)
        self.assertLess(result.zcr, 0.1)
        rng = np.random.default_rng(3)
        noise = (0.2 * rng.standard_normal(1600)).astype(np.float32)
        self.assertGreater(zero_crossing_rate(noise), 0.4)
        self.assertFalse(vad.analyze(noise).is_speech)

    def test_threshold_is_configurable(self):
        soft = (0.005 * np.sin(2 * np.pi * 300 * np.arange(1600) / SR)
                ).astype(np.float32)
        self.assertFalse(EnergyZcrVad(threshold_db=-35.0).analyze(soft).is_speech)
        self.assertTrue(EnergyZcrVad(threshold_db=-50.0).analyze(soft).is_speech)


class PipelineTest(unittest.TestCase):
    def test_48k_to_16k_resampler(self):
        rate = 48000
        x = (0.3 * np.sin(2 * np.pi * 440 * np.arange(rate) / rate)
             ).astype(np.float32)
        rs = StreamResampler(rate)
        out = np.concatenate([rs.process(x[i:i + 960])
                              for i in range(0, rate, 960)])
        self.assertLessEqual(abs(out.size - SR), 16)
        zcr = zero_crossing_rate(out)
        self.assertLess(abs(zcr - 2 * 440 / SR), 0.01)

    def test_frames_are_100ms_pcm16(self):
        rate = 48000
        pipeline = CapturePipeline(rate, aec_enabled=False)
        x = (0.2 * np.sin(2 * np.pi * 300 * np.arange(rate * 2) / rate)
             ).astype(np.float32)
        frames = []
        for i in range(0, rate * 2, 960):
            frames.extend(pipeline.feed(x[i:i + 960], None))
        self.assertGreaterEqual(len(frames), 19)
        self.assertEqual(pipeline.status.frames, len(frames))
        for pcm in frames:
            self.assertEqual(len(pcm), 1600 * 2)
        self.assertTrue(any(pipeline.status.vad_speech for _ in frames[-3:]))

    def test_vad_gate_zeroes_silence(self):
        pipeline = CapturePipeline(48000, aec_enabled=False, vad_gate=True)
        zeros = np.zeros(960, dtype=np.float32)
        frames = []
        for _ in range(20):
            frames.extend(pipeline.feed(zeros, None))
        pcm = np.frombuffer(frames[-1], dtype=np.int16)
        self.assertEqual(int(np.max(np.abs(pcm))), 0)

    def test_ws_url_always_declares_app_source(self):
        self.assertEqual(
            build_ws_url("https://127.0.0.1:8010"),
            "wss://127.0.0.1:8010/api/host/audio?source=app",
        )
        self.assertIn("source=app",
                      build_ws_url("wss://host:8010/api/host/audio?token=x"))
        self.assertEqual(build_ws_url("wss://host:8010/x").count("source=app"), 1)


if __name__ == "__main__":
    unittest.main()
