"""Local WAV contract regression: synthetic PCM only, no real speech or models."""
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock
import wave

import numpy as np

from host.minutes import wav_rehearsal as trial
from host.minutes.summarizer import render_minutes


def _wav(tones=(), *, rate=trial.RATE, channels=1, gaps=True):
    silence = np.zeros(9_600, dtype="<i2")
    pieces = [silence]
    spans = []
    offset = len(silence)
    for tone in tones:
        signal = np.ascontiguousarray(tone, dtype="<i2")
        spans.append((offset, offset + len(signal)))
        pieces.append(signal)
        offset += len(signal)
        if gaps:
            pieces.append(silence)
            offset += len(silence)
    samples = np.concatenate(pieces)
    audio = io.BytesIO()
    with wave.open(audio, "wb") as stream:
        stream.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(samples.tobytes())
    audio.seek(0)
    return audio, samples, spans


def _tone(sign, duration=2.4):
    return np.full(int(duration * trial.RATE), sign * 8000, dtype="<i2")


class _Stream:
    def accept_waveform(self, rate, pcm):
        if rate != trial.RATE:
            raise AssertionError("incorrect sample rate")
        self.pcm = np.array(pcm, copy=True)

    def input_finished(self):
        pass


class _Recognizer:
    def __init__(self, outputs=None):
        self.calls = []
        self.outputs = iter(outputs) if outputs is not None else None

    def create_stream(self):
        return _Stream()

    def decode_stream(self, stream):
        self.calls.append(stream.pcm)
        line = next(self.outputs) if self.outputs is not None else "请小李负责核对清单。"
        if isinstance(line, Exception):
            raise line
        stream.result = SimpleNamespace(text=line)


class _Speaker:
    dim = 192

    def __init__(self, config=None, *, fail_at=None):
        self.fail_at = fail_at
        self.count = 0

    def create_stream(self):
        return _Stream()

    def is_ready(self, stream):
        return len(stream.pcm) >= trial.RATE

    def compute(self, stream):
        self.count += 1
        if self.fail_at == self.count:
            raise RuntimeError("synthetic backend failure")
        label = 0 if float(stream.pcm.mean()) > 0 else 1
        return np.eye(192, dtype=np.float32)[label]


class LocalWavRehearsalTest(unittest.TestCase):
    def setUp(self):
        # File placeholders for adapter shape; constructor calls below are mocked.
        self.local = Path(__file__).resolve()
        self.models = trial.WavModels(self.local, self.local, self.local)

    def test_disabled_and_missing_models_do_not_read_source(self):
        source = mock.Mock()
        for args in ({}, {"authorized": "true", "models": self.models},
                     {"authorized": True, "models": None}):
            result = trial.run_wav_trial(source, **args)
            self.assertEqual(result.status, "disabled")
            self.assertIsNone(result.markdown())
        missing = trial.WavModels(Path("https://example.invalid/asr"), self.local)
        result = trial.run_wav_trial(source, authorized=True, models=missing)
        self.assertEqual(result.status, "asr_unavailable")
        self.assertEqual(source.mock_calls, [])

    def _run(self, source, recognizer=None, embeddings=None, models=None):
        recognizer = recognizer or _Recognizer()
        with mock.patch.object(trial, "_local_recognizer", return_value=recognizer), \
                mock.patch.object(trial, "_local_speaker_extractor",
                                  return_value=embeddings), \
                mock.patch("socket.socket") as network:
            result = trial.run_wav_trial(source, authorized=True,
                                         models=models or self.models)
        network.assert_not_called()
        return result, recognizer

    def test_exact_source_samples_bind_turns_and_shared_renderer(self):
        a, b = _tone(1), _tone(-1)
        mixed = np.concatenate([_tone(1, 1.2), _tone(-1, 1.2)])
        tones = [a, b] * 10 + [mixed]
        audio, samples, spans = _wav(tones)
        records = [f"测试第 {i} 段" for i in range(len(spans))]
        records[-1] = "风险未确认。\n<script>不会当成标记</script>"
        result, asr = self._run(audio, _Recognizer(records), _Speaker())
        self.assertEqual(result.status, "grouped")
        self.assertEqual([(t.start_sample, t.end_sample) for t in result.turns], spans)
        self.assertEqual([t.turn_id for t in result.turns], list(range(1, 22)))
        self.assertEqual([t.speaker for t in result.turns],
                         ["发言人 A", "发言人 B"] * 10 + [None])
        for (start, end), decoded in zip(spans, asr.calls, strict=True):
            np.testing.assert_array_equal(decoded, samples[start:end].astype(np.float32) / 32768)
        markdown = result.markdown()
        self.assertIn("00:00.600 发言人 A：测试第 0 段", markdown)
        self.assertIn("未标注：风险未确认。", markdown)
        self.assertNotIn("<script>", markdown)
        self.assertIn("分组不决定负责人", markdown)
        self.assertNotIn("负责人：发言人", markdown)
        self.assertFalse(audio.closed)

    def test_native_adapter_file_only_contract(self):
        a, b = _tone(1), _tone(-1)
        asr_factory = mock.Mock(return_value=_Recognizer())
        speaker_config = mock.Mock(return_value=SimpleNamespace(validate=lambda: True))
        binding = SimpleNamespace(
            OfflineRecognizer=SimpleNamespace(from_sense_voice=asr_factory),
            SpeakerEmbeddingExtractorConfig=speaker_config,
            SpeakerEmbeddingExtractor=_Speaker,
        )
        local = str(self.local)
        with mock.patch.dict(sys.modules, {"sherpa_onnx": binding}), \
                mock.patch("socket.socket") as network:
            result = trial.run_wav_trial(_wav([a, b] * 2)[0],
                                         models=self.models, authorized=True)
        self.assertEqual(result.status, "grouped")
        asr_factory.assert_called_once_with(model=local, tokens=local, num_threads=2,
                                           use_itn=True, language="zh", provider="cpu")
        speaker_config.assert_called_once_with(model=local, num_threads=2, provider="cpu")
        network.assert_not_called()

    def test_speaker_model_absent_or_fails_while_transcript_is_retained(self):
        a, b = _tone(1), _tone(-1)
        for speaker in (None, _Speaker(fail_at=10)):
            with self.subTest(speaker=speaker):
                result, _ = self._run(_wav([a, b] * 3)[0], embeddings=speaker)
                self.assertEqual(result.status, "speaker_unavailable")
                self.assertEqual(len(result.turns), 6)
                self.assertTrue(all(t.speaker is None for t in result.turns))
                self.assertIn("仍保留逐段转写", result.markdown())

    def test_one_group_and_a_forced_cut_are_not_labeled(self):
        a = _tone(1)
        result, _ = self._run(_wav([a, a])[0], embeddings=_Speaker())
        self.assertEqual(result.status, "unlabeled")
        self.assertEqual([t.speaker for t in result.turns], [None, None])
        b = _tone(-1)
        result, _ = self._run(_wav([a, b] * 2 + [_tone(1, 15)])[0],
                              embeddings=_Speaker())
        self.assertEqual(result.status, "grouped")
        self.assertEqual([t.speaker for t in result.turns],
                         ["发言人 A", "发言人 B"] * 2 + [None, None])
        self.assertEqual(result.turns[-2].end_sample, result.turns[-1].start_sample)

    def test_bad_or_truncated_wav_no_partial_labels(self):
        audio = _wav([_tone(1), _tone(-1)] * 3)[0]
        for bad in (_wav([_tone(1)], rate=8_000)[0],
                    _wav([_tone(1)], channels=2)[0],
                    io.BytesIO(audio.getvalue()[:-3]), "file:///some/path"):
            with self.subTest(bad=type(bad)):
                result, _ = self._run(bad, embeddings=_Speaker())
                self.assertEqual(result.status, "invalid_wav")
                self.assertEqual(result.turns, ())
                self.assertIsNone(result.markdown())

    def test_invalid_wav_rejected_before_native_models_start(self):
        damaged = io.BytesIO(_wav([_tone(1), _tone(-1)])[0].getvalue()[:-3])
        with mock.patch.object(trial, "_local_recognizer") as recognition, \
                mock.patch.object(trial, "_local_speaker_extractor") as grouping:
            result = trial.run_wav_trial(damaged, authorized=True, models=self.models)
        self.assertEqual(result.status, "invalid_wav")
        recognition.assert_not_called()
        grouping.assert_not_called()

    def test_failed_asr_does_not_present_partial_rehearsal_as_final(self):
        result, _ = self._run(_wav([_tone(1), _tone(-1)])[0],
                              _Recognizer(["有效", RuntimeError("not a real model")]),
                              _Speaker())
        self.assertEqual(result.status, "asr_failed")
        self.assertIsNone(result.markdown())

    def test_speakers_and_turn_ids_are_not_shared_across_trials(self):
        a, b = _tone(1), _tone(-1)
        first, _ = self._run(_wav([a, b] * 2)[0], embeddings=_Speaker())
        second, _ = self._run(_wav([b, a] * 2)[0], embeddings=_Speaker())
        self.assertNotEqual(first.trial_id, second.trial_id)
        for result in (first, second):
            self.assertEqual([t.turn_id for t in result.turns], [1, 2, 3, 4])
            self.assertEqual([t.speaker for t in result.turns],
                             ["发言人 A", "发言人 B"] * 2)

    def test_existing_renderer_default_is_unchanged(self):
        markdown = render_minutes({"title_time": "原有会议"}, [], [], {})
        self.assertIn("本场 ASR 未区分说话人，owner 仅在原文点名时保留", markdown)
        self.assertNotIn("WAV 试跑", markdown)
