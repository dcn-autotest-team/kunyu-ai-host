"""Tests for one-way-downgrade recovery in the ASR wrappers.

Covers:
* ``HybridASR`` switching back to Qwen3 when 8001 answers again;
* ``FailoverASR`` switching back to the 150 SenseVoice service;
* the probe staying out of the way while the preferred backend is still down;
* ``HOST_ASR_RECOVER_SECONDS=0`` restoring the old one-way behavior.
"""
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from host.failover_asr import FailoverASR  # noqa: E402
from host.hybrid_asr import HybridASR  # noqa: E402
from host.recovery_probe import RecoveryProbe  # noqa: E402


class FakeBackend:
    """Minimal ASR backend with switchable health."""

    def __init__(self, name, connected=True, error=None):
        self.name = name
        self._connected = connected
        self.error = error
        self.started = False
        self.closed = False
        self.frames = 0
        self.recovery_stopped = False

    def start(self):
        self.started = True

    @property
    def connected(self):
        return self._connected

    @property
    def backend(self):
        return self.name

    def set_health(self, connected, error=None):
        self._connected = connected
        self.error = error

    def send_pcm(self, pcm):
        self.frames += 1

    def finish(self):
        pass

    def close(self):
        self.closed = True

    def stop_recovery(self):
        self.recovery_stopped = True


class Factory:
    """Returns a scripted sequence of fake backends."""

    def __init__(self, *backends):
        self.backends = list(backends)
        self.created = []

    def __call__(self, **kwargs):
        backend = self.backends.pop(0) if self.backends else FakeBackend("exhausted", False)
        self.created.append(backend)
        return backend


class HybridRecoveryTest(unittest.TestCase):
    def _hybrid(self, qwen_factory, failover_factory, recover_seconds=30.0):
        return HybridASR(
            on_final=lambda text: None,
            qwen_factory=qwen_factory,
            failover_factory=failover_factory,
            recover_seconds=recover_seconds,
        )

    def test_switches_back_to_qwen3_when_it_returns(self):
        down = FakeBackend("qwen3", connected=False, error="connect refused")
        up = FakeBackend("qwen3", connected=True)
        qwen = Factory(down, up)
        fallback_backend = FakeBackend("sensetime", connected=True)
        hybrid = self._hybrid(qwen, Factory(fallback_backend))

        hybrid.start()
        self.assertIs(hybrid.active, hybrid.fallback)
        self.assertEqual(hybrid.effective_backend, "sensetime")

        self.assertTrue(hybrid._probe.probe_once())
        self.assertIs(hybrid.active, hybrid.primary)
        self.assertEqual(hybrid.backend, "qwen3")
        self.assertEqual(hybrid.effective_backend, "qwen3")
        self.assertTrue(down.closed)
        self.assertTrue(fallback_backend.closed)
        self.assertTrue(fallback_backend.recovery_stopped)

    def test_probe_leaves_degraded_chain_alone_while_primary_is_still_down(self):
        down = FakeBackend("qwen3", connected=False)
        still_down = FakeBackend("qwen3", connected=False, error="still refused")
        hybrid = self._hybrid(
            Factory(down, still_down),
            Factory(FakeBackend("local", connected=True)),
        )
        hybrid.start()
        active_before = hybrid.active

        self.assertFalse(hybrid._probe.probe_once())
        self.assertIs(hybrid.active, active_before)
        self.assertEqual(hybrid.effective_backend, "local")
        self.assertTrue(still_down.closed)

    def test_zero_interval_disables_recovery(self):
        hybrid = self._hybrid(
            Factory(FakeBackend("qwen3", connected=False)),
            Factory(FakeBackend("local", connected=True)),
            recover_seconds=0,
        )
        hybrid.start()
        self.assertFalse(hybrid._probe.running)
        self.assertEqual(hybrid._probe.interval, 0.0)

    def test_send_pcm_follows_the_active_backend(self):
        down = FakeBackend("qwen3", connected=False)
        up = FakeBackend("qwen3", connected=True)
        fallback_backend = FakeBackend("sensetime", connected=True)
        hybrid = self._hybrid(Factory(down, up), Factory(fallback_backend))
        hybrid.start()

        hybrid.send_pcm(b"\x00\x01")
        self.assertEqual(fallback_backend.frames, 1)

        hybrid._probe.probe_once()
        hybrid.send_pcm(b"\x00\x01")
        self.assertEqual(up.frames, 1)
        self.assertEqual(fallback_backend.frames, 1)


class FailoverRecoveryTest(unittest.TestCase):
    def _failover(self, primary_factory, secondary_factory, recover_seconds=30.0):
        return FailoverASR(
            on_final=lambda text: None,
            primary_factory=primary_factory,
            secondary_factory=secondary_factory,
            tertiary_factory=Factory(FakeBackend("local", connected=True)),
            recover_seconds=recover_seconds,
        )

    def test_switches_back_to_150_when_it_returns(self):
        down = FakeBackend("kuntai", connected=False, error="18800 down")
        up = FakeBackend("kuntai", connected=True)
        cloud = FakeBackend("sensetime", connected=True)
        chain = self._failover(Factory(down, up), Factory(cloud))

        chain.start()
        self.assertEqual(chain.backend, "sensetime")

        self.assertTrue(chain._probe.probe_once())
        self.assertIs(chain.active, chain.primary)
        self.assertEqual(chain.backend, "kuntai")
        self.assertTrue(down.closed)
        self.assertTrue(cloud.closed)

    def test_probe_skips_when_primary_already_active(self):
        healthy = FakeBackend("kuntai", connected=True)
        chain = self._failover(Factory(healthy), Factory(FakeBackend("sensetime")))
        chain.start()
        self.assertIs(chain.active, chain.primary)
        self.assertTrue(chain._probe.probe_once())
        self.assertEqual(chain._probe.attempts, 1)

    def test_stop_recovery_is_idempotent(self):
        chain = self._failover(
            Factory(FakeBackend("kuntai", connected=False)),
            Factory(FakeBackend("sensetime", connected=True)),
        )
        chain.start()
        chain.stop_recovery()
        chain.close()


class RecoveryProbeTest(unittest.TestCase):
    def test_probe_swallows_exceptions(self):
        def boom():
            raise RuntimeError("network down")

        probe = RecoveryProbe("x", boom, 30)
        self.assertFalse(probe.probe_once())
        self.assertEqual(probe.attempts, 1)
        self.assertEqual(probe.recoveries, 0)

    def test_counts_recoveries(self):
        probe = RecoveryProbe("x", lambda: True, 30)
        self.assertTrue(probe.probe_once())
        self.assertEqual(probe.recoveries, 1)


if __name__ == "__main__":
    unittest.main()
