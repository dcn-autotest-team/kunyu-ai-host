"""Regression tests for #896: standby recovery after primary + fallback outages.

These tests use the real ``HybridASR`` / ``FailoverASR`` / ``RecoveryProbe``
classes with scripted in-process backends.  No sockets, models or production
ports are touched.
"""
import socket
import threading
import time
import unittest
from unittest.mock import patch

from host.failover_asr import FailoverASR
from host.hybrid_asr import HybridASR

_NETWORK_PATCH = None


def setUpModule():
    global _NETWORK_PATCH
    _NETWORK_PATCH = patch.object(
        socket.socket, "connect",
        side_effect=AssertionError("network forbidden in standby recovery tests"),
    )
    _NETWORK_PATCH.start()


def tearDownModule():
    if _NETWORK_PATCH is not None:
        _NETWORK_PATCH.stop()


def _wait_until(predicate, timeout=3.0, interval=0.01):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class LeafASR:
    """Minimal backend bound to the wrapper callbacks."""

    def __init__(self, name, connected=True, error=None, backend=None):
        self.name = name
        self.connected = connected
        self.error = error
        self.backend = backend or name
        self.started = False
        self.closed = False
        self.close_calls = 0
        self.frames = 0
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
        pass

    def emit_final(self, text):
        if self.on_final is not None:
            return self.on_final(text)
        return None

    def emit_delta(self, text):
        if self.on_delta is not None:
            return self.on_delta(text)
        return None

    def emit_error(self, message):
        if self.on_error is not None:
            return self.on_error(message)
        return None


class ScriptedFactory:
    def __init__(self, *backends):
        self.pending = list(backends)
        self.created = []

    def __call__(self, **kwargs):
        if not self.pending:
            raise AssertionError("unexpected backend creation")
        backend = self.pending.pop(0)
        backend.bind(kwargs)
        self.created.append(backend)
        return backend


class HealthFactory:
    """Creates a fresh leaf reflecting the shared health map at start time."""

    def __init__(self, name, health, backend=None):
        self.name = name
        self.health = health
        self.backend = backend
        self.created = []

    def __call__(self, **kwargs):
        leaf = LeafASR(
            self.name,
            connected=bool(self.health.get(self.name, False)),
            backend=self.backend,
        )
        leaf.bind(kwargs)
        self.created.append(leaf)
        return leaf


def _failover_factory(primary_factory, secondary_factory, tertiary_factory,
                      recover_seconds=30.0):
    def build(**kwargs):
        return FailoverASR(
            on_final=kwargs["on_final"],
            on_delta=kwargs.get("on_delta"),
            on_error=kwargs.get("on_error"),
            primary_factory=primary_factory,
            secondary_factory=secondary_factory,
            tertiary_factory=tertiary_factory,
            recover_seconds=recover_seconds,
        )
    return build


class HybridStandbyRecoveryTest(unittest.TestCase):
    def test_primary_healthy_input_delivered_once(self):
        finals = []
        primary = LeafASR("qwen3", connected=True, backend="qwen3")

        def no_fallback(**kwargs):
            raise AssertionError("fallback must not be created while Qwen3 is healthy")

        hybrid = HybridASR(
            on_final=finals.append,
            qwen_factory=ScriptedFactory(primary),
            failover_factory=no_fallback,
            recover_seconds=30,
        )
        hybrid.start()
        self.assertIs(hybrid.active, primary)
        self.assertEqual(hybrid.backend, "qwen3")
        self.assertTrue(hybrid.connected)

        hybrid.send_pcm(b"\x01" * 3200)
        primary.emit_final("主一")
        self.assertEqual(primary.frames, 1)
        self.assertEqual(hybrid.sent, 1)
        self.assertEqual(hybrid.dropped, 0)
        self.assertEqual(finals, ["主一"])
        hybrid.close()

    def _both_down_hybrid(self, *, inner_primary_candidates,
                          secondary_candidates, tertiary_candidates,
                          qwen_candidates=None, on_final=None):
        inner_primary = ScriptedFactory(*inner_primary_candidates)
        inner_secondary = ScriptedFactory(*secondary_candidates)
        inner_tertiary = ScriptedFactory(*tertiary_candidates)
        qwen = ScriptedFactory(*(qwen_candidates or []))
        hybrid = HybridASR(
            on_final=on_final or (lambda text: None),
            qwen_factory=qwen,
            failover_factory=_failover_factory(
                inner_primary, inner_secondary, inner_tertiary),
            recover_seconds=30,
        )
        return (hybrid, inner_primary, inner_secondary, inner_tertiary, qwen)

    def test_inner_primary_recovery_adopts_fallback_and_delivers_without_replay(self):
        finals = []
        q_down = LeafASR("qwen3", connected=False, error="qwen down")
        inner_down = LeafASR("kuntai", connected=False, error="150 down")
        inner_up = LeafASR("kuntai", connected=True, backend="kuntai")
        secondary_down = LeafASR("sensetime", connected=False, error="cloud down")
        tertiary_down = LeafASR("local", connected=False, error="local down")
        hybrid, _, _, _, _ = self._both_down_hybrid(
            inner_primary_candidates=[inner_down, inner_up],
            secondary_candidates=[secondary_down],
            tertiary_candidates=[tertiary_down],
            qwen_candidates=[q_down],
            on_final=finals.append,
        )
        hybrid.start()
        self.assertIsNone(hybrid.active)
        self.assertFalse(hybrid.connected)

        # Both sides really offline: two frames must be dropped, not queued.
        hybrid.send_pcm(b"\x01" * 3200)
        hybrid.send_pcm(b"\x02" * 3200)
        self.assertEqual(hybrid.dropped, 2)
        self.assertEqual(hybrid.sent, 0)
        for leaf in (q_down, inner_down, secondary_down, tertiary_down):
            self.assertEqual(leaf.frames, 0)

        fallback = hybrid.fallback
        self.assertIsNotNone(fallback)
        self.assertTrue(fallback._probe.probe_once())
        self.assertIs(fallback.active, inner_up)
        # Inner recovery must propagate to the outer hybrid wrapper.
        self.assertIs(hybrid.active, fallback)
        self.assertEqual(hybrid.backend, "kuntai")
        self.assertTrue(hybrid.connected)
        self.assertEqual(inner_up.frames, 0, "offline frames must not be replayed")

        for _ in range(10):
            hybrid.send_pcm(b"\x03" * 3200)
        self.assertEqual(inner_up.frames, 10)
        self.assertEqual(hybrid.sent, 10)
        self.assertEqual(hybrid.dropped, 2)
        inner_up.emit_final("备恢复")
        self.assertEqual(finals, ["备恢复"])
        hybrid.close()

    def test_secondary_backup_recovery_is_selected_without_primary_returning(self):
        finals = []
        q_down = LeafASR("qwen3", connected=False, error="qwen down")
        inner_down1 = LeafASR("kuntai", connected=False, error="150 down")
        inner_down2 = LeafASR("kuntai", connected=False, error="still down")
        secondary_down = LeafASR("sensetime", connected=False, error="cloud down")
        secondary_up = LeafASR("sensetime", connected=True, backend="sensetime")
        tertiary_down = LeafASR("local", connected=False, error="local down")
        hybrid, _, _, _, _ = self._both_down_hybrid(
            inner_primary_candidates=[inner_down1, inner_down2],
            secondary_candidates=[secondary_down, secondary_up],
            tertiary_candidates=[tertiary_down],
            qwen_candidates=[q_down],
            on_final=finals.append,
        )
        hybrid.start()
        self.assertIsNone(hybrid.active)

        fallback = hybrid.fallback
        self.assertTrue(fallback._probe.probe_once())
        self.assertIs(fallback.active, secondary_up)
        self.assertEqual(fallback.backend, "sensetime")
        self.assertIs(hybrid.active, fallback)
        self.assertEqual(hybrid.backend, "sensetime")
        self.assertTrue(hybrid.connected)

        for _ in range(10):
            hybrid.send_pcm(b"\x04" * 3200)
        self.assertEqual(secondary_up.frames, 10)
        self.assertEqual(inner_down2.frames, 0)
        self.assertEqual(tertiary_down.frames, 0)
        self.assertEqual(hybrid.sent, 10)
        secondary_up.emit_final("云备")
        self.assertEqual(finals, ["云备"])
        hybrid.close()

    def test_primary_recovery_closes_recovered_fallback_and_switches(self):
        finals = []
        q_down = LeafASR("qwen3", connected=False, error="qwen down")
        q_up = LeafASR("qwen3", connected=True, backend="qwen3")
        inner_down = LeafASR("kuntai", connected=False, error="150 down")
        inner_up = LeafASR("kuntai", connected=True, backend="kuntai")
        secondary_down = LeafASR("sensetime", connected=False, error="cloud down")
        tertiary_down = LeafASR("local", connected=False, error="local down")
        hybrid, _, _, _, _ = self._both_down_hybrid(
            inner_primary_candidates=[inner_down, inner_up],
            secondary_candidates=[secondary_down],
            tertiary_candidates=[tertiary_down],
            qwen_candidates=[q_down, q_up],
            on_final=finals.append,
        )
        hybrid.start()
        fallback = hybrid.fallback
        self.assertTrue(fallback._probe.probe_once())
        self.assertIs(hybrid.active, fallback)
        for _ in range(10):
            hybrid.send_pcm(b"\x05" * 3200)
        inner_up.emit_final("备一")
        self.assertEqual(finals, ["备一"])
        self.assertEqual(inner_up.frames, 10)

        self.assertTrue(hybrid._probe.probe_once())
        self.assertIs(hybrid.active, q_up)
        self.assertEqual(hybrid.backend, "qwen3")
        self.assertEqual(hybrid.effective_backend, "qwen3")
        self.assertTrue(inner_up.closed)
        self.assertEqual(inner_up.close_calls, 1)
        self.assertIsNone(fallback.active)
        self.assertFalse(fallback._probe.running)

        hybrid.send_pcm(b"\x06" * 3200)
        self.assertEqual(q_up.frames, 1)
        self.assertEqual(inner_up.frames, 10)
        q_up.emit_final("主二")
        inner_up.emit_final("旧备")
        self.assertEqual(finals, ["备一", "主二"])
        hybrid.close()

    def test_offline_frames_dropped_not_replayed_after_background_recovery(self):
        finals = []
        health = {"qwen3": False, "kuntai": False, "sensetime": False, "local": False}
        qwen_factory = HealthFactory("qwen3", health, backend="qwen3")
        primary_factory = HealthFactory("kuntai", health, backend="kuntai")
        secondary_factory = HealthFactory("sensetime", health, backend="sensetime")
        tertiary_factory = HealthFactory("local", health, backend="local")
        hybrid = HybridASR(
            on_final=finals.append,
            qwen_factory=qwen_factory,
            failover_factory=_failover_factory(
                primary_factory, secondary_factory, tertiary_factory,
                recover_seconds=0.02),
            recover_seconds=0.02,
        )
        try:
            hybrid.start()
            self.assertIsNone(hybrid.active)
            hybrid.send_pcm(b"\x01" * 3200)
            hybrid.send_pcm(b"\x02" * 3200)
            self.assertEqual(hybrid.dropped, 2)
            self.assertEqual(hybrid.sent, 0)

            health["kuntai"] = True
            self.assertTrue(_wait_until(
                lambda: hybrid.active is hybrid.fallback and hybrid.connected))
            self.assertEqual(hybrid.backend, "kuntai")
            fallback = hybrid.fallback
            recovered = fallback.active
            self.assertIsNotNone(recovered)
            self.assertEqual(recovered.frames, 0)

            for _ in range(10):
                hybrid.send_pcm(b"\x03" * 3200)
            self.assertEqual(recovered.frames, 10)
            self.assertEqual(hybrid.dropped, 2)
            self.assertEqual(hybrid.sent, 10)
            recovered.emit_final("备一")
            self.assertEqual(finals, ["备一"])

            health["qwen3"] = True
            self.assertTrue(_wait_until(
                lambda: hybrid.active is not None
                and hybrid.active is not fallback))
            self.assertIs(hybrid.active, hybrid.primary)
            self.assertEqual(hybrid.backend, "qwen3")
            self.assertTrue(_wait_until(lambda: recovered.closed))
            hybrid.send_pcm(b"\x04" * 3200)
            self.assertEqual(hybrid.primary.frames, 1)
            self.assertEqual(recovered.frames, 10)
            hybrid.primary.emit_final("主二")
            self.assertEqual(finals, ["备一", "主二"])
        finally:
            hybrid.close()

    def test_runtime_sequence_keeps_transcripts_continuous_without_duplicates(self):
        finals = []
        qwen1 = LeafASR("qwen3", connected=True, backend="qwen3")
        qwen2 = LeafASR("qwen3", connected=True, backend="qwen3")
        inner_down = LeafASR("kuntai", connected=False, error="150 down")
        inner_up = LeafASR("kuntai", connected=True, backend="kuntai")
        secondary_down = LeafASR("sensetime", connected=False, error="cloud down")
        tertiary_down = LeafASR("local", connected=False, error="local down")
        qwen_factory = ScriptedFactory(qwen1, qwen2)
        inner_primary = ScriptedFactory(inner_down, inner_up)
        hybrid = HybridASR(
            on_final=finals.append,
            qwen_factory=qwen_factory,
            failover_factory=_failover_factory(
                inner_primary,
                ScriptedFactory(secondary_down),
                ScriptedFactory(tertiary_down)),
            recover_seconds=30,
        )
        hybrid.start()
        self.assertIs(hybrid.active, qwen1)
        hybrid.send_pcm(b"\x01" * 3200)
        qwen1.emit_final("主一")
        self.assertEqual(finals, ["主一"])

        # Both primary and every failover member go offline at runtime.
        hybrid._primary_error("e1")
        self.assertIs(hybrid.active, qwen1)
        hybrid._primary_error("e2")
        self.assertIsNone(hybrid.active)
        self.assertTrue(qwen1.closed)
        hybrid.send_pcm(b"\x02" * 3200)
        hybrid.send_pcm(b"\x03" * 3200)
        self.assertEqual(hybrid.dropped, 2)
        self.assertEqual(hybrid.sent, 1)

        fallback = hybrid.fallback
        self.assertTrue(fallback._probe.probe_once())
        self.assertIs(hybrid.active, fallback)
        self.assertEqual(hybrid.backend, "kuntai")
        for _ in range(10):
            hybrid.send_pcm(b"\x04" * 3200)
        self.assertEqual(inner_up.frames, 10)
        inner_up.emit_final("备一")
        self.assertEqual(finals, ["主一", "备一"])

        self.assertTrue(hybrid._probe.probe_once())
        self.assertIs(hybrid.active, qwen2)
        self.assertTrue(inner_up.closed)
        hybrid.send_pcm(b"\x05" * 3200)
        qwen2.emit_final("主二")
        inner_up.emit_final("重复旧备")
        qwen1.emit_final("重复旧主")
        self.assertEqual(finals, ["主一", "备一", "主二"])
        self.assertEqual(qwen1.frames, 1)
        self.assertEqual(inner_up.frames, 10)
        self.assertEqual(qwen2.frames, 1)
        self.assertEqual(hybrid.sent, 12)
        self.assertEqual(hybrid.dropped, 2)
        hybrid.close()

    def test_failed_primary_probe_does_not_lose_backup_recovered_during_handoff(self):
        entered, release = threading.Event(), threading.Event()
        q_down = LeafASR("qwen3", connected=False, error="qwen down")
        q_probe = LeafASR("qwen3", connected=False, error="still down")
        q_probe.start_entered, q_probe.start_release = entered, release
        inner_down = LeafASR("kuntai", connected=False, error="150 down")
        inner_up = LeafASR("kuntai", connected=True, backend="kuntai")
        hybrid, _, _, _, _ = self._both_down_hybrid(
            inner_primary_candidates=[inner_down, inner_up],
            secondary_candidates=[LeafASR("sensetime", connected=False)],
            tertiary_candidates=[LeafASR("local", connected=False)],
            qwen_candidates=[q_down, q_probe],
        )
        hybrid.start()
        fallback = hybrid.fallback
        probe_thread = threading.Thread(target=hybrid._probe.probe_once, daemon=True)
        probe_thread.start()
        self.assertTrue(entered.wait(2))

        # Backup recovers while the outer primary probe is mid-handoff.
        self.assertTrue(fallback._probe.probe_once())
        release.set()
        probe_thread.join(3)
        self.assertFalse(probe_thread.is_alive())

        self.assertIs(hybrid.active, fallback)
        self.assertEqual(hybrid.backend, "kuntai")
        self.assertTrue(hybrid.connected)
        hybrid.send_pcm(b"\x01" * 3200)
        self.assertEqual(inner_up.frames, 1)
        self.assertEqual(q_probe.frames, 0)
        hybrid.close()

    def test_close_during_recovery_still_closes_detached_fallback_once(self):
        stop_entered, stop_release = threading.Event(), threading.Event()

        class StallFailover(FailoverASR):
            def stop_recovery(self):
                stop_entered.set()
                stop_release.wait(3)
                super().stop_recovery()

        q_down = LeafASR("qwen3", connected=False, error="qwen down")
        q_up = LeafASR("qwen3", connected=True, backend="qwen3")
        inner_up = LeafASR("kuntai", connected=True, backend="kuntai")
        inner_factory = ScriptedFactory(inner_up)
        secondary = ScriptedFactory(LeafASR("sensetime", connected=False))
        tertiary = ScriptedFactory(LeafASR("local", connected=False))

        def failover_factory(**kwargs):
            return StallFailover(
                on_final=kwargs["on_final"],
                on_delta=kwargs.get("on_delta"),
                on_error=kwargs.get("on_error"),
                primary_factory=inner_factory,
                secondary_factory=secondary,
                tertiary_factory=tertiary,
                recover_seconds=30,
            )

        hybrid = HybridASR(
            on_final=lambda text: None,
            qwen_factory=ScriptedFactory(q_down, q_up),
            failover_factory=failover_factory,
            recover_seconds=30,
        )
        hybrid.start()
        fallback = hybrid.fallback
        self.assertIs(hybrid.active, fallback)

        probe_thread = threading.Thread(target=hybrid._probe.probe_once, daemon=True)
        probe_thread.start()
        self.assertTrue(stop_entered.wait(2))
        # Recovery already swapped in the new primary and detached the old chain.
        self.assertIs(hybrid.primary, q_up)
        self.assertIs(hybrid.active, q_up)
        self.assertIsNone(hybrid.fallback)

        hybrid.close()
        stop_release.set()
        probe_thread.join(3)
        self.assertFalse(probe_thread.is_alive())

        for leaf, name in ((q_down, "q_down"), (q_up, "q_up"), (inner_up, "fallback leaf")):
            self.assertTrue(leaf.closed, name)
            self.assertEqual(leaf.close_calls, 1, name)
        self.assertTrue(fallback._closed)
        self.assertEqual(fallback._probe.running, False)
        self.assertFalse(inner_up.emit_final("迟到回调"))

    def test_successful_primary_handoff_cannot_be_overwritten_by_stale_fallback(self):
        entered, release = threading.Event(), threading.Event()
        q_down = LeafASR("qwen3", connected=False, error="qwen down")
        q_up = LeafASR("qwen3", connected=True, backend="qwen3")
        q_up.start_entered, q_up.start_release = entered, release
        inner_down = LeafASR("kuntai", connected=False, error="150 down")
        inner_up = LeafASR("kuntai", connected=True, backend="kuntai")
        finals = []
        hybrid, _, _, _, _ = self._both_down_hybrid(
            inner_primary_candidates=[inner_down, inner_up],
            secondary_candidates=[LeafASR("sensetime", connected=False)],
            tertiary_candidates=[LeafASR("local", connected=False)],
            qwen_candidates=[q_down, q_up],
            on_final=finals.append,
        )
        hybrid.start()
        fallback = hybrid.fallback
        probe_thread = threading.Thread(target=hybrid._probe.probe_once, daemon=True)
        probe_thread.start()
        self.assertTrue(entered.wait(2))

        self.assertTrue(fallback._probe.probe_once())
        release.set()
        probe_thread.join(3)
        self.assertFalse(probe_thread.is_alive())

        self.assertIs(hybrid.active, q_up)
        self.assertEqual(hybrid.backend, "qwen3")
        self.assertTrue(inner_up.closed)
        self.assertIsNone(fallback.active)
        hybrid.send_pcm(b"\x01" * 3200)
        self.assertEqual(q_up.frames, 1)
        self.assertEqual(inner_up.frames, 0)
        inner_up.emit_final("旧备")
        q_up.emit_final("主恢复")
        self.assertEqual(finals, ["主恢复"])
        hybrid.close()

    def test_close_after_backup_recovery_is_terminal(self):
        q_down = LeafASR("qwen3", connected=False, error="qwen down")
        inner_down = LeafASR("kuntai", connected=False, error="150 down")
        inner_up = LeafASR("kuntai", connected=True, backend="kuntai")
        hybrid, _, _, _, _ = self._both_down_hybrid(
            inner_primary_candidates=[inner_down, inner_up],
            secondary_candidates=[LeafASR("sensetime", connected=False)],
            tertiary_candidates=[LeafASR("local", connected=False)],
            qwen_candidates=[q_down],
        )
        hybrid.start()
        fallback = hybrid.fallback
        self.assertTrue(fallback._probe.probe_once())
        self.assertIs(hybrid.active, fallback)

        hybrid.close()
        self.assertIsNone(hybrid.active)
        self.assertFalse(hybrid.connected)
        self.assertFalse(hybrid._probe.running)
        self.assertFalse(fallback._probe.running)
        self.assertTrue(inner_up.closed)
        self.assertIsNone(fallback.active)
        self.assertFalse(inner_up.emit_final("迟到"))
        hybrid.send_pcm(b"\x01" * 3200)
        self.assertGreater(hybrid.dropped, 0)


class FailoverStandbyRecoveryTest(unittest.TestCase):
    def test_secondary_recovery_then_primary_upgrade(self):
        finals = []
        p_down1 = LeafASR("kuntai", connected=False, error="150 down")
        p_down2 = LeafASR("kuntai", connected=False, error="150 still down")
        p_up = LeafASR("kuntai", connected=True, backend="kuntai")
        s_down = LeafASR("sensetime", connected=False, error="cloud down")
        s_up = LeafASR("sensetime", connected=True, backend="sensetime")
        t_down = LeafASR("local", connected=False, error="local down")
        chain = FailoverASR(
            on_final=finals.append,
            primary_factory=ScriptedFactory(p_down1, p_down2, p_up),
            secondary_factory=ScriptedFactory(s_down, s_up),
            tertiary_factory=ScriptedFactory(t_down),
            recover_seconds=30,
        )
        chain.start()
        self.assertIsNone(chain.active)
        chain.send_pcm(b"\x01" * 3200)
        chain.send_pcm(b"\x02" * 3200)
        self.assertEqual(chain.dropped, 2)

        self.assertTrue(chain._probe.probe_once())
        self.assertIs(chain.active, s_up)
        self.assertEqual(chain.backend, "sensetime")
        chain.send_pcm(b"\x03" * 3200)
        self.assertEqual(s_up.frames, 1)
        s_up.emit_final("云备")

        self.assertTrue(chain._probe.probe_once())
        self.assertIs(chain.active, p_up)
        self.assertEqual(chain.backend, "kuntai")
        self.assertTrue(s_up.closed)
        chain.send_pcm(b"\x04" * 3200)
        self.assertEqual(p_up.frames, 1)
        self.assertEqual(s_up.frames, 1)
        p_up.emit_final("主回")
        s_up.emit_final("旧云")
        self.assertEqual(finals, ["云备", "主回"])
        self.assertEqual(chain.dropped, 2)
        self.assertEqual(chain.sent, 2)
        chain.close()

    def test_tertiary_recovery_when_primary_and_secondary_stay_down(self):
        finals = []
        p1 = LeafASR("kuntai", connected=False, error="150 down")
        p2 = LeafASR("kuntai", connected=False, error="150 still down")
        s1 = LeafASR("sensetime", connected=False, error="cloud down")
        s2 = LeafASR("sensetime", connected=False, error="cloud still down")
        t1 = LeafASR("local", connected=False, error="local down")
        t2 = LeafASR("local", connected=True, backend="local")
        chain = FailoverASR(
            on_final=finals.append,
            primary_factory=ScriptedFactory(p1, p2),
            secondary_factory=ScriptedFactory(s1, s2),
            tertiary_factory=ScriptedFactory(t1, t2),
            recover_seconds=30,
        )
        chain.start()
        self.assertIsNone(chain.active)
        chain.send_pcm(b"\x01" * 3200)
        self.assertEqual(chain.dropped, 1)

        self.assertTrue(chain._probe.probe_once())
        self.assertIs(chain.active, t2)
        self.assertEqual(chain.backend, "local")
        chain.send_pcm(b"\x02" * 3200)
        chain.send_pcm(b"\x03" * 3200)
        self.assertEqual(t2.frames, 2)
        t2.emit_final("本地恢复")
        self.assertEqual(finals, ["本地恢复"])
        self.assertEqual(chain.dropped, 1)
        self.assertEqual(chain.sent, 2)
        chain.close()

    def test_background_probe_stays_alive_after_backup_recovery_until_primary_returns(self):
        health = {"kuntai": False, "sensetime": False, "local": False}
        primary_factory = HealthFactory("kuntai", health, backend="kuntai")
        secondary_factory = HealthFactory("sensetime", health, backend="sensetime")
        tertiary_factory = HealthFactory("local", health, backend="local")
        chain = FailoverASR(
            on_final=lambda text: None,
            primary_factory=primary_factory,
            secondary_factory=secondary_factory,
            tertiary_factory=tertiary_factory,
            recover_seconds=0.02,
        )
        try:
            chain.start()
            self.assertIsNone(chain.active)
            health["sensetime"] = True
            self.assertTrue(_wait_until(lambda: chain.backend == "sensetime"))
            backup = chain.active
            self.assertTrue(chain._probe.running)

            health["kuntai"] = True
            self.assertTrue(_wait_until(lambda: chain.backend == "kuntai"))
            self.assertTrue(_wait_until(lambda: not chain._probe.running))
            self.assertTrue(backup.closed)
            chain.send_pcm(b"\x01" * 3200)
            self.assertEqual(chain.active.frames, 1)
        finally:
            chain.close()


if __name__ == "__main__":
    unittest.main()
