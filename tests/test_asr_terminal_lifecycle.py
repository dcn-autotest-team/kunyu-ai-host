"""Regression tests for #855.

Covers the two P1 residuals on the ASR chain:

* HTTP 5xx / network / malformed 200 responses must count as failures and
  trigger failover, while a valid empty transcription stays valid.
* Closing HybridASR/FailoverASR must stop the probe and make late backend
  starts, recovery candidates, and old callbacks unable to publish into the
  active stream or reach the brain after close.

All network/model services are stubbed; real wrapper/worker threads and
NumPy VAD run locally with sockets disabled.
"""
import io
import json
import socket
import threading
import time
import unittest
import wave
from unittest.mock import patch

import requests

import host.kuntai_asr as kuntai_asr
from host.failover_asr import FailoverASR
from host.hybrid_asr import HybridASR
from host.kuntai_asr import FRAME_BYTES, KuntaiASR, SILENCE_FRAMES, MIN_SPEECH_FRAMES
from host.local_asr import LocalASR
from host.recovery_probe import RecoveryProbe

_NETWORK_PATCH = None


def setUpModule():
    """Fail the test if any code path opens a real network socket."""
    global _NETWORK_PATCH
    _NETWORK_PATCH = patch.object(
        socket.socket, "connect",
        side_effect=AssertionError("network forbidden in ASR lifecycle tests"),
    )
    _NETWORK_PATCH.start()


def tearDownModule():
    if _NETWORK_PATCH is not None:
        _NETWORK_PATCH.stop()


def _response(status=200, body=None, text=None):
    result = requests.Response()
    result.status_code = status
    if body is not None:
        result._content = json.dumps(body).encode()
    elif text is not None:
        result._content = text.encode()
    else:
        result._content = b""
    return result


def _speech_frame(marker=0):
    return ((4000 + marker).to_bytes(2, "little", signed=True) * (FRAME_BYTES // 2))


def _turn(marker, *, speech_frames=MIN_SPEECH_FRAMES, tail=SILENCE_FRAMES):
    return _speech_frame(marker) * speech_frames + bytes(FRAME_BYTES * tail)


def _wait_until(predicate, timeout=3.0, interval=0.01):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _wav_bytes(pcm=b"\x00\x00" * 320):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(16000)
        writer.writeframes(pcm)
    return buf.getvalue()


class FakeBackend:
    """Scriptable backend recording callbacks/close calls and optionally gating start()."""

    def __init__(self, name, connected=True, error=None, backend=None):
        self.name = name
        self.connected = connected
        self.error = error
        self.backend = backend or name
        self.started = False
        self.closed = False
        self.close_calls = 0
        self.frames = 0
        self.recovery_stopped = False
        self.on_final = None
        self.on_delta = None
        self.on_error = None
        self.start_entered = None
        self.start_release = None

    def bind(self, kwargs):
        self.on_final = kwargs.get("on_final")
        self.on_delta = kwargs.get("on_delta")
        self.on_error = kwargs.get("on_error")

    def start(self):
        self.started = True
        if self.start_entered is not None:
            self.start_entered.set()
        if self.start_release is not None:
            self.start_release.wait(5)

    def close(self):
        self.closed = True
        self.close_calls += 1
        self.connected = False

    def send_pcm(self, pcm):
        self.frames += 1

    def finish(self):
        pass

    def stop_recovery(self):
        self.recovery_stopped = True

    def emit_final(self, text):
        if self.on_final is not None:
            self.on_final(text)

    def emit_delta(self, text):
        if self.on_delta is not None:
            self.on_delta(text)

    def emit_error(self, message):
        if self.on_error is not None:
            self.on_error(message)


def _factory(*backends):
    pending = list(backends)
    created = []

    def make(**kwargs):
        if not pending:
            raise AssertionError("unexpected backend creation")
        backend = pending.pop(0)
        created.append(backend)
        backend.bind(kwargs)
        return backend

    make.created = created
    return make


class KuntaiMalformedPayloadTest(unittest.TestCase):
    def test_kuntai_rejects_http_errors_and_malformed_success(self):
        asr = KuntaiASR(on_final=lambda text: None)
        bad = [
            _response(500, {"error": "boom"}),
            _response(503, {"error": "busy"}),
            _response(429, {"error": "rate limited"}),
            _response(200, {}),
            _response(200, {"text": None}),
            _response(200, {"text": 123}),
            _response(200, {"error": "only error"}),
            _response(200, [{"text": "wrong shape"}]),
            _response(200, text="not-json"),
        ]
        for response in bad:
            with self.subTest(status=response.status_code, body=response.content[:60]):
                with patch.object(kuntai_asr.requests, "post", return_value=response):
                    with self.assertRaises(RuntimeError):
                        asr._transcribe(_wav_bytes())

        with patch.object(kuntai_asr.requests, "post", return_value=_response(200, {"text": ""})):
            self.assertEqual(asr._transcribe(_wav_bytes()), "")
        with patch.object(kuntai_asr.requests, "post",
                          return_value=_response(200, {"text": "  鲲宇  "})):
            self.assertEqual(asr._transcribe(_wav_bytes()), "鲲语")
        with patch.object(kuntai_asr.requests, "post",
                          side_effect=requests.ConnectionError("refused")):
            with self.assertRaises(requests.ConnectionError):
                asr._transcribe(_wav_bytes())

    def test_kuntai_5xx_worker_errors_promote_failover(self):
        health_calls = []
        post_calls = []

        def fake_get(url, **kwargs):
            health_calls.append(url)
            return _response(200, {"ok": True})

        def fake_post(url, **kwargs):
            post_calls.append(url)
            return _response(503, {"error": "busy"})

        secondary = FakeBackend("sensetime", connected=True)
        secondary_factory = _factory(secondary)
        primaries = []

        def primary_factory(**kwargs):
            backend = KuntaiASR(**kwargs)
            primaries.append(backend)
            return backend

        with patch.object(kuntai_asr.requests, "get", side_effect=fake_get), \
                patch.object(kuntai_asr.requests, "post", side_effect=fake_post):
            asr = FailoverASR(
                on_final=lambda text: None,
                primary_factory=primary_factory,
                secondary_factory=secondary_factory,
                tertiary_factory=_factory(FakeBackend("local")),
                recover_seconds=30,
            )
            asr.start()
            self.assertEqual(asr.backend, "kuntai")
            asr.send_pcm(_turn(1))
            asr.send_pcm(_turn(2))
            self.assertTrue(_wait_until(lambda: asr.backend == "sensetime"))
            asr.close()

        self.assertEqual(len(health_calls), 1)
        self.assertGreaterEqual(len(post_calls), 2)
        self.assertTrue(secondary.started)
        self.assertTrue(primaries)
        self.assertFalse(primaries[0].connected)
        self.assertTrue(primaries[0]._closing)
        self.assertFalse(asr.connected)
        self.assertIsNone(asr.active)


class LocalMalformedPayloadTest(unittest.TestCase):
    class _FakeWS:
        def __init__(self, message):
            self.message = message
            self.sent = []
            self.closed = False

        def send(self, data):
            self.sent.append(data)

        def recv(self, timeout=None):
            return self.message

        def close(self):
            self.closed = True

    def test_local_rejects_malformed_response_and_keeps_valid_empty(self):
        for payload in ({"error": "boom"}, {}, {"text": None}, {"text": 7}, ["x"]):
            with self.subTest(payload=payload):
                _asr, error = self._expect_error(payload)
                self.assertIsNotNone(error)
        asr = LocalASR(on_final=lambda text: None)
        asr._ws = self._FakeWS(json.dumps({"text": ""}))
        self.assertEqual(asr._transcribe(_wav_bytes()), "")

    def test_local_rejects_invalid_json(self):
        asr = LocalASR(on_final=lambda text: None)
        asr._ws = self._FakeWS("not-json")
        with self.assertRaises(RuntimeError):
            asr._transcribe(_wav_bytes())

    def _expect_error(self, payload):
        asr = LocalASR(on_final=lambda text: None)
        ws = self._FakeWS(json.dumps(payload))
        asr._ws = ws
        with self.assertRaises(RuntimeError) as caught:
            asr._transcribe(_wav_bytes())
        return asr, caught.exception


class HybridLifecycleTest(unittest.TestCase):
    def test_close_during_initial_start_does_not_publish_or_restart(self):
        entered, release = threading.Event(), threading.Event()
        primary = FakeBackend("qwen3", connected=True)
        primary.start_entered, primary.start_release = entered, release
        qwen = _factory(primary)
        fallback_created = []

        def fallback_factory(**kwargs):
            fallback_created.append(kwargs)
            raise AssertionError("fallback must not be built after close")

        asr = HybridASR(on_final=lambda text: None,
                        qwen_factory=qwen,
                        failover_factory=fallback_factory,
                        recover_seconds=30)
        starter = threading.Thread(target=asr.start, daemon=True)
        starter.start()
        self.assertTrue(entered.wait(2))
        asr.close()
        release.set()
        starter.join(3)
        self.assertFalse(starter.is_alive())
        self.assertIsNone(asr.active)
        self.assertIsNone(asr.backend)
        self.assertFalse(asr.connected)
        self.assertFalse(asr._probe.running)
        self.assertTrue(primary.closed)
        self.assertEqual(fallback_created, [])

        asr.start()  # closed instances must never restart
        self.assertEqual(len(qwen.created), 1)
        self.assertIsNone(asr.active)

    def test_close_during_recovery_does_not_publish_candidate(self):
        entered, release = threading.Event(), threading.Event()
        down = FakeBackend("qwen3", connected=False, error="down")
        up = FakeBackend("qwen3", connected=True)
        up.start_entered, up.start_release = entered, release
        fallback = FakeBackend("kuntai", connected=True, backend="kuntai")
        asr = HybridASR(on_final=lambda text: None,
                        qwen_factory=_factory(down, up),
                        failover_factory=_factory(fallback),
                        recover_seconds=30)
        asr.start()
        self.assertIs(asr.active, fallback)
        worker = threading.Thread(target=asr._recover_primary, daemon=True)
        worker.start()
        self.assertTrue(entered.wait(2))
        asr.close()
        release.set()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(asr.active)
        self.assertIsNone(asr.backend)
        self.assertFalse(asr._probe.running)
        self.assertTrue(up.closed)
        self.assertTrue(fallback.closed)

    def test_old_callbacks_are_ignored_after_switch_recovery_and_close(self):
        finals, deltas, errors = [], [], []
        primary = FakeBackend("qwen3", connected=True)
        rescued = FakeBackend("qwen3", connected=True)
        fallback = FakeBackend("kuntai", connected=True, backend="kuntai")
        asr = HybridASR(on_final=finals.append, on_delta=deltas.append, on_error=errors.append,
                        qwen_factory=_factory(primary, rescued),
                        failover_factory=_factory(fallback),
                        recover_seconds=30)
        asr.start()
        self.assertIs(asr.active, primary)
        primary.emit_final("甲")
        primary.emit_delta("d1")
        self.assertEqual(finals, ["甲"])
        self.assertEqual(deltas, ["d1"])

        primary.emit_error("e1")
        self.assertIs(asr.active, primary)
        primary.emit_error("e2")
        self.assertIs(asr.active, fallback)
        self.assertEqual(asr.backend, "kuntai")

        # Late callbacks from the retired primary must not leak.
        primary.emit_final("旧")
        primary.emit_delta("旧d")
        primary.emit_error("旧e")
        self.assertEqual(finals, ["甲"])
        self.assertEqual(deltas, ["d1"])
        self.assertEqual(errors, [])

        fallback.emit_final("乙")
        fallback.emit_delta("d2")
        fallback.emit_error("备错")
        self.assertEqual(finals, ["甲", "乙"])
        self.assertEqual(deltas, ["d1", "d2"])
        self.assertEqual(errors, ["备错"])

        self.assertTrue(asr._probe.probe_once())
        self.assertIs(asr.active, rescued)
        self.assertEqual(asr.backend, "qwen3")
        self.assertTrue(fallback.closed)
        self.assertTrue(fallback.recovery_stopped)

        # Late callbacks from the retired fallback chain must not leak.
        fallback.emit_final("旧备")
        fallback.emit_delta("旧备d")
        fallback.emit_error("旧备错")
        self.assertEqual(finals, ["甲", "乙"])
        self.assertEqual(deltas, ["d1", "d2"])
        self.assertEqual(errors, ["备错"])
        rescued.emit_final("丙")
        self.assertEqual(finals, ["甲", "乙", "丙"])

        asr.close()
        rescued.emit_final("迟到")
        rescued.emit_delta("迟到d")
        rescued.emit_error("迟到e")
        fallback.emit_final("再迟到")
        asr.send_pcm(b"x")
        self.assertEqual(finals, ["甲", "乙", "丙"])
        self.assertEqual(deltas, ["d1", "d2"])
        self.assertEqual(errors, ["备错"])
        self.assertGreater(asr.dropped, 0)


class FailoverLifecycleTest(unittest.TestCase):
    def test_close_during_initial_start_does_not_publish(self):
        entered, release = threading.Event(), threading.Event()
        primary = FakeBackend("kuntai", connected=True)
        primary.start_entered, primary.start_release = entered, release
        asr = FailoverASR(on_final=lambda text: None,
                          primary_factory=_factory(primary),
                          secondary_factory=_factory(FakeBackend("sensetime")),
                          tertiary_factory=_factory(FakeBackend("local")),
                          recover_seconds=30)
        starter = threading.Thread(target=asr.start, daemon=True)
        starter.start()
        self.assertTrue(entered.wait(2))
        asr.close()
        release.set()
        starter.join(3)
        self.assertFalse(starter.is_alive())
        self.assertIsNone(asr.active)
        self.assertIsNone(asr.backend)
        self.assertFalse(asr.connected)
        self.assertFalse(asr._probe.running)
        self.assertTrue(primary.closed)
        asr.start()
        self.assertIsNone(asr.active)

    def test_close_during_switch_does_not_publish_secondary(self):
        entered, release = threading.Event(), threading.Event()
        primary = FakeBackend("kuntai", connected=True)
        secondary = FakeBackend("sensetime", connected=True)
        secondary.start_entered, secondary.start_release = entered, release
        asr = FailoverASR(on_final=lambda text: None,
                          primary_factory=_factory(primary),
                          secondary_factory=_factory(secondary),
                          tertiary_factory=_factory(FakeBackend("local")),
                          recover_seconds=30)
        asr.start()
        self.assertIs(asr.active, primary)
        switcher = threading.Thread(target=lambda: (
            primary.emit_error("e1"), primary.emit_error("e2")), daemon=True)
        switcher.start()
        self.assertTrue(entered.wait(2))
        asr.close()
        release.set()
        switcher.join(3)
        self.assertFalse(switcher.is_alive())
        self.assertIsNone(asr.active)
        self.assertIsNone(asr.backend)
        self.assertFalse(asr._probe.running)
        self.assertTrue(primary.closed)
        self.assertTrue(secondary.closed)

    def test_close_during_recovery_does_not_publish_candidate(self):
        entered, release = threading.Event(), threading.Event()
        down = FakeBackend("kuntai", connected=False, error="down")
        up = FakeBackend("kuntai", connected=True)
        up.start_entered, up.start_release = entered, release
        secondary = FakeBackend("sensetime", connected=True)
        asr = FailoverASR(on_final=lambda text: None,
                          primary_factory=_factory(down, up),
                          secondary_factory=_factory(secondary),
                          tertiary_factory=_factory(FakeBackend("local")),
                          recover_seconds=30)
        asr.start()
        self.assertIs(asr.active, secondary)
        worker = threading.Thread(target=asr._recover_primary, daemon=True)
        worker.start()
        self.assertTrue(entered.wait(2))
        asr.close()
        release.set()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(asr.active)
        self.assertIsNone(asr.backend)
        self.assertFalse(asr._probe.running)
        self.assertTrue(up.closed)
        self.assertTrue(secondary.closed)

    def test_old_callbacks_are_ignored_after_switch_recovery_and_close(self):
        finals, deltas, errors = [], [], []
        primary = FakeBackend("kuntai", connected=True)
        recovered_primary = FakeBackend("kuntai", connected=True)
        secondary = FakeBackend("sensetime", connected=True)
        tertiary = FakeBackend("local", connected=True)
        asr = FailoverASR(on_final=finals.append, on_delta=deltas.append,
                          on_error=errors.append,
                          primary_factory=_factory(primary, recovered_primary),
                          secondary_factory=_factory(secondary),
                          tertiary_factory=_factory(tertiary),
                          recover_seconds=30)
        asr.start()
        primary.emit_final("一")
        primary.emit_delta("p1")
        self.assertEqual(finals, ["一"])
        self.assertEqual(deltas, ["p1"])

        primary.emit_error("e1")
        self.assertIs(asr.active, primary)
        primary.emit_error("e2")
        self.assertIs(asr.active, secondary)
        self.assertEqual(asr.backend, "sensetime")

        primary.emit_final("旧一")
        primary.emit_delta("旧p")
        primary.emit_error("旧e")
        self.assertEqual(finals, ["一"])
        self.assertEqual(deltas, ["p1"])

        secondary.emit_final("鲲宇")
        secondary.emit_delta("s1")
        self.assertEqual(finals, ["一", "鲲语"])
        self.assertEqual(deltas, ["p1", "s1"])

        secondary.emit_error("s-down")
        self.assertIs(asr.active, tertiary)
        self.assertEqual(asr.backend, "local")
        secondary.emit_final("旧二")
        secondary.emit_delta("旧s")
        secondary.emit_error("旧se")
        self.assertEqual(finals, ["一", "鲲语"])

        tertiary.emit_final("三")
        tertiary.emit_error("t-down")
        self.assertEqual(finals, ["一", "鲲语", "三"])
        self.assertEqual(errors, ["t-down"])

        self.assertTrue(asr._probe.probe_once())
        self.assertIs(asr.active, recovered_primary)
        self.assertEqual(asr.backend, "kuntai")
        tertiary.emit_final("旧三")
        tertiary.emit_error("旧te")
        secondary.emit_final("旧二再")
        self.assertEqual(finals, ["一", "鲲语", "三"])
        self.assertEqual(errors, ["t-down"])
        recovered_primary.emit_final("四")
        self.assertEqual(finals, ["一", "鲲语", "三", "四"])

        asr.close()
        recovered_primary.emit_final("迟到")
        recovered_primary.emit_delta("迟到d")
        recovered_primary.emit_error("迟到e")
        tertiary.emit_final("再迟到")
        asr.send_pcm(b"x")
        self.assertEqual(finals, ["一", "鲲语", "三", "四"])
        self.assertEqual(deltas, ["p1", "s1"])
        self.assertEqual(errors, ["t-down"])
        self.assertGreater(asr.dropped, 0)

    def test_nested_failover_inside_hybrid_closes_during_slow_secondary_start(self):
        entered, release = threading.Event(), threading.Event()
        nested_primary = FakeBackend("kuntai", connected=False, error="down")
        nested_secondary = FakeBackend("sensetime", connected=True)
        nested_secondary.start_entered, nested_secondary.start_release = entered, release
        nested_tertiary = FakeBackend("local", connected=True)
        hybrid_primary = FakeBackend("qwen3", connected=False, error="down")

        def failover_factory(**kwargs):
            return FailoverASR(
                on_final=kwargs["on_final"],
                on_delta=kwargs.get("on_delta"),
                on_error=kwargs.get("on_error"),
                primary_factory=_factory(nested_primary),
                secondary_factory=_factory(nested_secondary),
                tertiary_factory=_factory(nested_tertiary),
                recover_seconds=30,
            )

        asr = HybridASR(on_final=lambda text: None,
                        qwen_factory=_factory(hybrid_primary),
                        failover_factory=failover_factory,
                        recover_seconds=30)
        starter = threading.Thread(target=asr.start, daemon=True)
        starter.start()
        self.assertTrue(entered.wait(2))
        asr.close()
        release.set()
        starter.join(3)
        self.assertFalse(starter.is_alive())
        self.assertIsNone(asr.active)
        self.assertIsNone(asr.backend)
        self.assertFalse(asr._probe.running)
        self.assertTrue(nested_secondary.closed)
        self.assertFalse(nested_secondary.on_final("ignored"))


class RecoveryProbeGenerationTest(unittest.TestCase):
    def test_stale_success_after_stop_is_not_counted(self):
        entered, release = threading.Event(), threading.Event()
        calls = []

        def attempt():
            calls.append(1)
            entered.set()
            release.wait(3)
            return True

        probe = RecoveryProbe("stale", attempt, 0.01)
        probe.start()
        self.assertTrue(entered.wait(2))
        old_thread = probe._thread
        probe.stop()
        self.assertFalse(probe.running)
        release.set()
        old_thread.join(2)
        self.assertFalse(old_thread.is_alive())
        self.assertEqual(calls, [1])
        self.assertEqual(probe.attempts, 1)
        self.assertEqual(probe.recoveries, 0)

    def test_stop_restart_serializes_physical_attempts_and_old_success(self):
        entered, release = threading.Event(), threading.Event()
        calls = []
        active = []
        max_active = [0]

        def attempt():
            calls.append(1)
            number = len(calls)
            active.append(number)
            max_active[0] = max(max_active[0], len(active))
            try:
                if number == 1:
                    entered.set()
                    release.wait(3)
                    return True
                return False
            finally:
                active.remove(number)

        probe = RecoveryProbe("gen", attempt, 0.02)
        probe.start()
        self.assertTrue(entered.wait(2))
        old_thread = probe._thread
        probe.stop()
        self.assertFalse(probe.running)
        probe.start()
        # The replacement thread must not start a second physical attempt
        # while the blocked attempt from the stopped generation is in flight.
        time.sleep(0.1)
        self.assertEqual(calls, [1])
        self.assertEqual(max_active[0], 1)
        release.set()
        self.assertTrue(_wait_until(lambda: len(calls) >= 2))
        self.assertEqual(max_active[0], 1)
        probe.stop()
        old_thread.join(2)
        self.assertFalse(old_thread.is_alive())
        self.assertFalse(probe.running)
        self.assertEqual(probe.recoveries, 0)  # stale True was discarded


if __name__ == "__main__":
    unittest.main()
