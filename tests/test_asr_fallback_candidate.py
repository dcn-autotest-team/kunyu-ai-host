"""Focused offline tests for the isolated Qwen->SenseVoice fallback candidate.

These tests use the real segmented QwenASR/KuntaiASR workers and synthetic
16 kHz PCM.  All HTTP is mocked in-process: no localhost service, no network,
and no production host is contacted.  They verify the candidate contract:
- one segmented worker survives a failed utterance;
- the exact failed WAV is retried once on local SenseVoice with a bounded timeout;
- recovered finals preserve utterance order and split-overlap de-duplication;
- the existing two-error promotion still happens, after the recovered final;
- shutdown is stop-safe and never joins the worker from its own callback thread.
"""
import io
import json
import os
import socket
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

# Keep logs inside the candidate directory: never touch the shared runtime log.
os.environ["KUNYU_LOG_DIR"] = str(
    Path(__file__).resolve().parents[1] / "evidence" / "logs"
)

import requests

_NETWORK_PATCH = None


def setUpModule():
    """Fail the test if any code path opens a real network socket."""
    global _NETWORK_PATCH
    _NETWORK_PATCH = patch.object(
        socket.socket, "connect",
        side_effect=AssertionError("network forbidden in candidate tests"),
    )
    _NETWORK_PATCH.start()


def tearDownModule():
    if _NETWORK_PATCH is not None:
        _NETWORK_PATCH.stop()

import host.qwen_asr as qwen_asr
from host.hybrid_asr import HybridASR
from host.kuntai_asr import (
    FRAME_BYTES,
    MAX_SPEECH_FRAMES,
    MIN_SPEECH_FRAMES,
    SILENCE_FRAMES,
    SPLIT_OVERLAP_FRAMES,
)


def _speech_frame(marker=0):
    # 100 ms of int16 speech-like samples, distinct per utterance marker.
    return ((4000 + marker).to_bytes(2, 'little', signed=True) * (FRAME_BYTES // 2))


def _silence(frames=SILENCE_FRAMES):
    return bytes(FRAME_BYTES * frames)


def _turn(marker, *, speech_frames=MIN_SPEECH_FRAMES, tail=SILENCE_FRAMES):
    return _speech_frame(marker) * speech_frames + _silence(tail)


def _response(status=200, body=None):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(body if body is not None else {}).encode()
    return result


def _wav_marker(wav):
    with wave.open(io.BytesIO(wav), 'rb') as reader:
        samples = reader.readframes(reader.getnframes())
    for offset in range(0, len(samples), 2):
        value = int.from_bytes(samples[offset:offset + 2], 'little', signed=True)
        if value:
            return value - 4000
    return None


def _wait(event, timeout=3.0):
    if not event.wait(timeout):
        raise AssertionError('synthetic test barrier timed out')


class _FallbackStub:
    def __init__(self, on_final, on_delta=None, on_error=None):
        self.on_final = on_final
        self.on_delta = on_delta
        self.on_error = on_error
        self.connected = True
        self.error = None
        self.backend = 'kuntai'
        self.finals = []

    def start(self):
        pass

    def send_pcm(self, pcm):
        pass

    def finish(self):
        pass

    def close(self):
        self.connected = False


class QwenFallbackCandidateTest(unittest.TestCase):
    def setUp(self):
        self.finals = []
        self.errors = []
        self.qwen_wavs = []
        self.retry_wavs = []
        self.retry_urls = []
        self.retry_kwargs = []
        self.self_joins = []
        self._original_join = threading.Thread.join

    def _health(self, url, **kwargs):
        if url.endswith('/v1/models'):
            return _response(200, {'data': [{'id': 'candidate-qwen'}]})
        raise AssertionError('unexpected health URL: %s' % url)

    def _record_join(self, worker, *args, **kwargs):
        try:
            return self._original_join(worker, *args, **kwargs)
        except RuntimeError as exc:
            self.self_joins.append((worker.name, str(exc)))
            raise

    def _start_qwen(self):
        asr = qwen_asr.QwenASR(on_final=self.finals.append,
                               on_error=self.errors.append)
        return asr

    def _patch_http(self, qwen_handler, sense_handler, *, health=None):
        def post(url, **kwargs):
            if url.endswith('/v1/audio/transcriptions'):
                wav = kwargs['files']['file'][1]
                self.qwen_wavs.append(wav)
                return qwen_handler(wav)
            if url.endswith('/asr'):
                wav = kwargs['files']['file'][1]
                self.retry_wavs.append(wav)
                self.retry_urls.append(url)
                self.retry_kwargs.append(dict(kwargs))
                return sense_handler(wav)
            raise AssertionError('unexpected POST URL: %s' % url)

        return patch.multiple(
            qwen_asr.requests,
            get=Mock(side_effect=health or self._health),
            post=Mock(side_effect=post),
        )

    def _drain(self, asr):
        asr.finish()
        asr.close()

    def test_exact_failed_wav_is_retried_once_and_order_is_preserved(self):
        def qwen(wav):
            if _wav_marker(wav) == 1:
                raise requests.Timeout('candidate-qwen timeout')
            return _response(200, {'text': '第二句'})

        def sense(wav):
            self.assertEqual(_wav_marker(wav), 1)
            return _response(200, {'text': '第一句恢复'})

        with self._patch_http(qwen, sense):
            asr = self._start_qwen()
            asr.start()
            asr.send_pcm(_turn(1))
            asr.send_pcm(_turn(2))
            self._drain(asr)

        self.assertEqual(self.finals, ['第一句恢复', '第二句'])
        self.assertEqual(len(self.qwen_wavs), 2)
        self.assertEqual(len(self.retry_wavs), 1)
        self.assertEqual(self.qwen_wavs[0], self.retry_wavs[0],
                         'SenseVoice must receive the exact failed WAV bytes')
        self.assertTrue(self.retry_urls[0].endswith('/asr'))
        self.assertEqual(
            self.retry_kwargs[0]['timeout'],
            (2, qwen_asr.SENSEVOICE_RETRY_TIMEOUT),
        )
        diag = asr.diagnostics()
        self.assertEqual(diag['qwen_errors'], 1)
        self.assertEqual(diag['sensevoice_recoveries'], 1)
        # The last delivered transcript was the second Qwen success; the
        # recovered first transcript is still counted separately.
        self.assertEqual(diag['last_transcript_backend'], 'qwen3')
        self.assertFalse(diag['last_transcript_recovered'])
        self.assertEqual(diag['preferred_backend'], 'qwen3')
        self.assertFalse(diag['worker_alive'])

    def test_hybrid_diagnostics_report_qwen3_while_primary(self):
        def qwen(wav):
            return _response(200, {'text': '正常 Qwen'})

        with self._patch_http(qwen, lambda wav: _response(200, {'text': 'unused'})):
            asr = HybridASR(on_final=self.finals.append)
            asr.start()
            asr.send_pcm(_turn(2))
            asr.finish()

            self.assertEqual(self.finals, ['正常 Qwen'])
            self.assertEqual(asr.backend, 'qwen3')
            self.assertEqual(asr.effective_backend, 'qwen3')
            self.assertEqual(asr.diagnostics()['preferred_backend'], 'qwen3')
            self.assertEqual(asr.diagnostics()['effective_backend'], 'qwen3')
            self.assertEqual(asr.diagnostics()['qwen_failures'], 0)
            self.assertFalse(asr.diagnostics()['primary']['last_transcript_recovered'])
            asr.close()

    def test_forced_split_overlap_is_recovered_without_duplicate_prefix(self):
        def qwen(wav):
            raise requests.Timeout('candidate-qwen timeout')

        retry_text = iter(['必须来', '必须来我们社区'])
        sense_calls = []

        def sense(wav):
            marker = _wav_marker(wav)
            sense_calls.append(marker)
            return _response(200, {'text': next(retry_text)})

        with self._patch_http(qwen, sense):
            asr = self._start_qwen()
            asr.start()
            for _ in range(2 * MAX_SPEECH_FRAMES):
                asr.send_pcm(_speech_frame(3))
            self._drain(asr)

        self.assertEqual(self.finals, ['必须来', '我们社区'])
        self.assertEqual(len(sense_calls), 2)
        self.assertEqual(self.qwen_wavs[0], self.retry_wavs[0])
        self.assertEqual(self.qwen_wavs[1], self.retry_wavs[1])
        self.assertTrue(SPLIT_OVERLAP_FRAMES)
        self.assertTrue(asr.diagnostics()['last_transcript_recovered'])

    def test_two_recovered_failures_promote_after_delivering_both_finals(self):
        retry_text = iter(['恢复甲', '恢复乙'])

        def qwen(wav):
            raise requests.Timeout('candidate-qwen timeout')

        def sense(wav):
            return _response(200, {'text': next(retry_text)})

        fallback = _FallbackStub(on_final=self.finals.append)

        with self._patch_http(qwen, sense), \
                patch('host.hybrid_asr.FailoverASR', return_value=fallback), \
                patch.object(threading.Thread, 'join', new=self._record_join):
            asr = HybridASR(on_final=self.finals.append, on_error=self.errors.append)
            asr.start()
            asr.send_pcm(_turn(4))
            asr.send_pcm(_turn(5))
            asr.finish()

            self.assertEqual(self.finals, ['恢复甲', '恢复乙'])
            self.assertIs(asr.active, fallback)
            self.assertEqual(asr.backend, 'kuntai')
            self.assertEqual(asr.effective_backend, 'kuntai')
            self.assertEqual(asr.diagnostics()['qwen_failures'], 2)
            self.assertEqual(asr.diagnostics()['preferred_backend'], 'kuntai')
            self.assertEqual(self.self_joins, [],
                             'close() must not join the worker from its own thread')
            self.assertFalse(asr.primary.connected)
            self.assertTrue(asr.primary._closing)
            asr.close()

        self.assertFalse(asr.primary._worker.is_alive())

    def test_retry_failure_does_not_fake_a_final_and_still_promotes(self):
        def qwen(wav):
            raise requests.Timeout('candidate-qwen timeout')

        def sense(wav):
            return _response(503, {'error': 'candidate-sense down'})

        fallback = _FallbackStub(on_final=self.finals.append)

        with self._patch_http(qwen, sense), \
                patch('host.hybrid_asr.FailoverASR', return_value=fallback):
            asr = HybridASR(on_final=self.finals.append, on_error=self.errors.append)
            asr.start()
            asr.send_pcm(_turn(6))
            asr.send_pcm(_turn(7))
            asr.finish()

            self.assertEqual(self.finals, [])
            self.assertIs(asr.active, fallback)
            self.assertEqual(asr.diagnostics()['qwen_failures'], 2)
            self.assertGreaterEqual(
                asr.diagnostics()['primary']['sensevoice_retry_errors'], 2,
            )
            self.assertTrue('503' in asr.primary.error or 'candidate-sense down' in asr.primary.error)
            asr.close()

    def test_invalid_sensevoice_payload_is_rejected(self):
        def qwen(wav):
            raise requests.Timeout('candidate-qwen timeout')

        def sense(wav):
            return _response(200, {'error': 'missing text'})

        with self._patch_http(qwen, sense):
            asr = self._start_qwen()
            asr.start()
            asr.send_pcm(_turn(8))
            self._drain(asr)

        self.assertEqual(self.finals, [])
        self.assertEqual(asr.diagnostics()['sensevoice_retry_errors'], 1)
        self.assertTrue(any('missing string text' in e for e in self.errors))

    def test_no_final_after_close_during_inflight_sensevoice_retry(self):
        retry_entered = threading.Event()
        release_retry = threading.Event()

        def qwen(wav):
            raise requests.Timeout('candidate-qwen timeout')

        def sense(wav):
            retry_entered.set()
            _wait(release_retry)
            return _response(200, {'text': '迟到恢复'})

        with self._patch_http(qwen, sense):
            asr = self._start_qwen()
            asr._stop_grace = 3.0
            asr.start()
            asr.send_pcm(_turn(9))
            _wait(retry_entered)

            closer = threading.Thread(target=asr.close, daemon=True)
            closer.start()
            for _ in range(100):
                if asr._closing:
                    break
                threading.Event().wait(0.01)
            self.assertTrue(asr._closing)
            release_retry.set()
            closer.join(timeout=4)
            self.assertFalse(closer.is_alive())

        asr.send_pcm(_turn(12))
        self.assertEqual(self.finals, [])
        self.assertFalse(asr.connected)
        self.assertFalse(asr._worker.is_alive())
        self.assertEqual(asr._queue.unfinished_tasks, 0)
        self.assertGreater(asr.dropped, 0, 'PCM after close must be dropped')

    def test_callbacks_are_suppressed_when_worker_close_races_delivery(self):
        # The second recovered failure makes HybridASR close the Qwen worker
        # from inside its callback. Both recovered finals must already be out,
        # and no RuntimeError/self-join may escape.
        retry_text = iter(['恢复一', '恢复二'])

        def qwen(wav):
            raise requests.Timeout('candidate-qwen timeout')

        def sense(wav):
            return _response(200, {'text': next(retry_text)})

        fallback = _FallbackStub(on_final=self.finals.append)

        with self._patch_http(qwen, sense), \
                patch('host.hybrid_asr.FailoverASR', return_value=fallback), \
                patch.object(threading.Thread, 'join', new=self._record_join):
            asr = HybridASR(on_final=self.finals.append, on_error=self.errors.append)
            asr.start()
            asr.send_pcm(_turn(10))
            asr.send_pcm(_turn(11))
            asr.finish()
            self.assertTrue(asr.primary._closing,
                            'the second recovered failure must close the Qwen worker')
            asr.close()

        self.assertEqual(self.finals, ['恢复一', '恢复二'])
        self.assertEqual(self.self_joins, [])
        self.assertEqual(asr.diagnostics()['qwen_failures'], 2)


if __name__ == '__main__':
    unittest.main()
