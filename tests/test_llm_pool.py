"""Unit tests for the LLM endpoint pool (host/llm_pool.py).

These tests are fully offline: the clock and the HTTP client are injected, so
breaker timing and endpoint ordering are deterministic.
"""
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from host.llm_pool import Endpoint, LLMPool, endpoints_from_env  # noqa: E402


class Boom(Exception):
    """Transport-ish failure (retryable by name)."""


class APIStatusError(Exception):
    def __init__(self, status_code, message="status error"):
        super().__init__(message)
        self.status_code = status_code


class FakeClock:
    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeCompletions:
    def __init__(self, endpoint_name, log):
        self.endpoint_name = endpoint_name
        self.log = log

    def create(self, **kwargs):
        self.log.append((self.endpoint_name, kwargs.get("model")))
        return {"endpoint": self.endpoint_name, "model": kwargs.get("model")}


class FakeClient:
    def __init__(self, endpoint_name, log):
        self.chat = type("Chat", (), {})()
        self.chat.completions = FakeCompletions(endpoint_name, log)


class PoolHarness:
    """Pool whose endpoints fail on demand."""

    def __init__(self, failures=None, cooldown=30.0, max_failures=2):
        self.clock = FakeClock()
        self.log = []
        # failures: {endpoint_name: [exception or None, ...]} consumed per call
        self.failures = {k: list(v) for k, v in (failures or {}).items()}
        self.timeouts = []
        self.pool = LLMPool(
            [
                Endpoint("primary", "http://127.0.0.1:18010/v1", "qwen4-35b",
                         max_failures=max_failures, cooldown=cooldown),
                Endpoint("secondary", "http://127.0.0.1:3425/v1",
                         "npu/deepseek-v41-flash-1214-w4a8",
                         max_failures=max_failures, cooldown=cooldown),
            ],
            client_factory=self._client_factory,
            clock=self.clock,
            attempt_timeout=8.0,
        )

    def _client_factory(self, endpoint, timeout):
        self.timeouts.append((endpoint.name, timeout))
        log = self.log
        endpoint_name = endpoint.name
        queue = self.failures.get(endpoint_name)
        if queue:
            nxt = queue[0]
            if nxt is not None:
                queue.pop(0)
                raise nxt
        return FakeClient(endpoint_name, log)

    def fail_next(self, name, exc):
        self.failures.setdefault(name, []).append(exc)


class LLMPoolTest(unittest.TestCase):
    def test_prefers_primary_when_healthy(self):
        h = PoolHarness()
        resp = h.pool.create(messages=[{"role": "user", "content": "hi"}], timeout=20)
        self.assertEqual(resp["endpoint"], "primary")
        self.assertEqual(resp["model"], "qwen4-35b")
        self.assertEqual(h.pool.status()["preferred"], "primary")

    def test_fails_over_inside_the_same_call(self):
        h = PoolHarness()
        h.fail_next("primary", Boom("connection refused"))
        resp = h.pool.create(messages=[{"role": "user", "content": "hi"}], timeout=20)
        self.assertEqual(resp["endpoint"], "secondary")
        self.assertEqual(resp["model"], "npu/deepseek-v41-flash-1214-w4a8")

    def test_breaker_opens_after_max_failures_then_skips_endpoint(self):
        h = PoolHarness(max_failures=2)
        for _ in range(2):
            h.fail_next("primary", Boom("refused"))
            h.pool.create(messages=[], timeout=20)
        snapshot = {e["name"]: e for e in h.pool.status()["endpoints"]}
        self.assertTrue(snapshot["primary"]["open"])
        self.assertEqual(h.pool.status()["preferred"], "secondary")

        # While open, the primary must not be attempted at all.
        before = sum(1 for name, _ in h.log if name == "primary")
        h.pool.create(messages=[], timeout=20)
        after = sum(1 for name, _ in h.log if name == "primary")
        self.assertEqual(before, after, "open breaker must not be probed before cooldown")

    def test_lazy_probe_restores_primary_after_cooldown(self):
        h = PoolHarness(max_failures=2, cooldown=30.0)
        for _ in range(2):
            h.fail_next("primary", Boom("refused"))
            h.pool.create(messages=[], timeout=20)
        self.assertTrue({e["name"]: e for e in h.pool.status()["endpoints"]}["primary"]["open"])

        h.clock.advance(31.0)
        self.assertEqual(h.pool.status()["preferred"], "primary")
        resp = h.pool.create(messages=[], timeout=20)
        self.assertEqual(resp["endpoint"], "primary")
        snapshot = {e["name"]: e for e in h.pool.status()["endpoints"]}
        self.assertFalse(snapshot["primary"]["open"])
        self.assertEqual(snapshot["primary"]["failures"], 0)

    def test_fatal_4xx_does_not_trip_the_breaker(self):
        h = PoolHarness()
        h.fail_next("primary", APIStatusError(404, 'unknown model "qwen4-35b"'))
        with self.assertRaises(APIStatusError):
            h.pool.create(messages=[], timeout=20)
        snapshot = {e["name"]: e for e in h.pool.status()["endpoints"]}
        self.assertFalse(snapshot["primary"]["open"])
        self.assertEqual(snapshot["primary"]["failures"], 0)
        self.assertEqual(h.pool.status()["preferred"], "primary")

    def test_rate_limit_and_5xx_are_retryable(self):
        for status in (429, 500, 503):
            h = PoolHarness()
            h.fail_next("primary", APIStatusError(status))
            resp = h.pool.create(messages=[], timeout=20)
            self.assertEqual(resp["endpoint"], "secondary", f"status {status}")

    def test_attempt_timeout_caps_single_attempt(self):
        h = PoolHarness()
        h.pool.create(messages=[], timeout=20)
        self.assertEqual(h.timeouts[0], ("primary", 8.0))

        h2 = PoolHarness()
        h2.pool.create(messages=[], timeout=3)
        self.assertEqual(h2.timeouts[0], ("primary", 3.0))

        # No caller timeout (minutes generation): no cap.
        h3 = PoolHarness()
        h3.pool.create(messages=[])
        self.assertIsNone(h3.timeouts[0][1])

    def test_all_endpoints_down_raises_last_error(self):
        h = PoolHarness()
        h.fail_next("primary", Boom("primary down"))
        h.fail_next("secondary", Boom("secondary down"))
        with self.assertRaises(Boom) as ctx:
            h.pool.create(messages=[], timeout=20)
        self.assertIn("secondary down", str(ctx.exception))

    def test_reset_closes_all_breakers(self):
        h = PoolHarness(max_failures=1)
        h.fail_next("primary", Boom("refused"))
        h.pool.create(messages=[], timeout=20)
        self.assertTrue({e["name"]: e for e in h.pool.status()["endpoints"]}["primary"]["open"])
        h.pool.reset()
        self.assertEqual(h.pool.status()["preferred"], "primary")

    def test_secondary_equal_to_primary_is_dropped(self):
        import os
        saved = {k: os.environ.get(k) for k in (
            "HOST_LLM_PRIMARY_BASE", "HOST_LLM_SECONDARY_BASE",
            "HOST_LLM_PRIMARY_MODEL", "HOST_LLM_SECONDARY_MODEL",
        )}
        try:
            os.environ["HOST_LLM_PRIMARY_BASE"] = "http://127.0.0.1:18010/v1"
            os.environ["HOST_LLM_SECONDARY_BASE"] = "http://127.0.0.1:18010/v1"
            eps = endpoints_from_env()
            self.assertEqual(len(eps), 1)
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_endpoints_from_env_defaults(self):
        import os
        saved = {k: os.environ.get(k) for k in (
            "HOST_LLM_PRIMARY_BASE", "HOST_LLM_SECONDARY_BASE",
            "HOST_LLM_PRIMARY_MODEL", "HOST_LLM_SECONDARY_MODEL",
            "MAGPIE_BASE_URL", "HOST_LLM_MODEL",
        )}
        try:
            for key in saved:
                os.environ.pop(key, None)
            eps = endpoints_from_env()
            self.assertEqual([e.name for e in eps], ["primary", "secondary"])
            self.assertEqual(eps[0].base_url, "http://127.0.0.1:18010/v1")
            self.assertEqual(eps[0].model, "qwen4-35b")
            self.assertEqual(eps[1].base_url, "http://127.0.0.1:3425/v1")
            self.assertEqual(eps[1].model, "npu/deepseek-v41-flash-1214-w4a8")
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
