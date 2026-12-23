"""LLM endpoint pool with a two-level breaker.

Why this exists
---------------
`host/brain.py` used one hard-coded OpenAI base URL. When that vLLM process
died mid-meeting the host could only answer with its canned line, so a single
process was a single point of failure for the whole session. This module turns
one endpoint into an ordered list of endpoints with a per-endpoint breaker, and
fails over **inside the same call**, so the meeting keeps getting answers.

Design rules
------------
1. Endpoints are ordered; the first healthy one is preferred.
2. One call walks the list: preferred endpoint first, then the next. Every
   attempt is a single request (`max_retries=0`) so the timing budget stays
   predictable — retrying is the pool's job, not the HTTP client's.
3. A *retryable* failure (transport error, timeout, 5xx, 408, 429) counts one
   strike. At ``max_failures`` consecutive strikes the breaker opens for
   ``cooldown`` seconds; while open the endpoint is skipped with no wait.
4. After the cooldown the endpoint is tried again on the next call (lazy
   probe). Success closes the breaker and restores the original preference
   order — that is what makes this a failover and not a one-way downgrade.
5. A *fatal* failure (4xx other than 408/429) is a configuration error: it is
   raised without reordering endpoints, because failing over would hide a
   wrong model name or a bad key. The exception is logged once per call.
6. Nothing here reads the clock directly and nothing builds an HTTP client
   directly: both are injected, so the breaker is unit-testable offline.

Configuration (all optional, defaults match the 150 deployment)
---------------------------------------------------------------
``HOST_LLM_PRIMARY_BASE`` / ``HOST_LLM_PRIMARY_MODEL``
    Primary endpoint. Defaults to ``MAGPIE_BASE_URL`` / ``HOST_LLM_MODEL``
    (kept for backward compatibility), then ``http://127.0.0.1:18010/v1`` and
    ``qwen4-35b``.
``HOST_LLM_SECONDARY_BASE`` / ``HOST_LLM_SECONDARY_MODEL``
    Fallback endpoint. Defaults to the local magpie gateway
    ``http://127.0.0.1:3425/v1`` and ``npu/deepseek-v41-flash-1214-w4a8``.
``HOST_LLM_FAILOVER_FAILURES`` (default 2)
    Consecutive retryable failures that open a breaker.
``HOST_LLM_FAILOVER_COOLDOWN`` (default 30 s)
    How long an open breaker stays open before the lazy probe.
``HOST_LLM_ATTEMPT_TIMEOUT`` (default 8 s)
    Cap for a single attempt when the caller passes an explicit ``timeout``.
    Callers that pass no ``timeout`` (e.g. minutes generation, which can be
    long) are not capped.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Iterable

from utils.logger import logger

DEFAULT_PRIMARY_BASE = "http://127.0.0.1:18010/v1"
DEFAULT_PRIMARY_MODEL = "qwen4-35b"
DEFAULT_SECONDARY_BASE = "http://127.0.0.1:3425/v1"
DEFAULT_SECONDARY_MODEL = "npu/deepseek-v41-flash-1214-w4a8"


def _env_str(name: str, default: str) -> str:
    value = (os.getenv(name) or "").strip()
    return value or default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


def _status_of(exc: BaseException):
    """HTTP status carried by an openai-style exception, or None."""
    for attr in ("status_code", "http_status", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def is_retryable(exc: BaseException) -> bool:
    """True when another endpoint could plausibly answer this request.

    Transport errors, timeouts, rate limits and 5xx are retryable; other 4xx
    are configuration mistakes and must surface instead of being hidden by a
    silent downgrade.
    """
    name = type(exc).__name__
    if name in {
        "APITimeoutError", "APIConnectionError", "RateLimitError",
        "InternalServerError", "ServiceUnavailableError",
        "ConnectionError", "Timeout", "ReadTimeout", "ConnectTimeout",
        "ConnectError", "ReadError",
    }:
        return True
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    status = _status_of(exc)
    if status is None:
        # Unknown exceptions from an unfamiliar client: treat as transient so
        # the meeting degrades instead of crashing, but they still count.
        return not isinstance(exc, (ValueError, TypeError, KeyError))
    return status in (408, 425, 429) or status >= 500


class Endpoint:
    """One chat-completions endpoint plus its breaker state."""

    __slots__ = (
        "name", "base_url", "model", "api_key", "max_failures", "cooldown",
        "_failures", "_open_until", "_lock", "_last_error",
    )

    def __init__(self, name: str, base_url: str, model: str, api_key: str = "not-needed",
                 max_failures: int = 2, cooldown: float = 30.0):
        self.name = name
        self.base_url = (base_url or "").rstrip("/")
        self.model = model
        self.api_key = api_key or "not-needed"
        self.max_failures = max(1, int(max_failures))
        self.cooldown = max(0.0, float(cooldown))
        self._failures = 0
        self._open_until = 0.0
        self._lock = threading.Lock()
        self._last_error = None

    # ── breaker ────────────────────────────────────────────────────────────
    def available(self, now: float) -> bool:
        with self._lock:
            return now >= self._open_until

    def mark_ok(self) -> None:
        with self._lock:
            if self._failures or self._open_until:
                logger.info("[LLM] endpoint %s recovered", self.name)
            self._failures = 0
            self._open_until = 0.0
            self._last_error = None

    def mark_failure(self, now: float, error: str) -> bool:
        """Count a strike. Returns True when this strike opened the breaker."""
        with self._lock:
            self._failures += 1
            self._last_error = error
            if self._failures >= self.max_failures and now >= self._open_until:
                self._open_until = now + self.cooldown
                logger.warning(
                    "[LLM] endpoint %s breaker open for %.0fs after %d failures: %s",
                    self.name, self.cooldown, self._failures, error,
                )
                return True
            logger.warning("[LLM] endpoint %s failure %d/%d: %s",
                           self.name, self._failures, self.max_failures, error)
            return False

    def snapshot(self, now: float) -> dict:
        with self._lock:
            return {
                "name": self.name,
                "base_url": self.base_url,
                "model": self.model,
                "failures": self._failures,
                "open": now < self._open_until,
                "open_for_s": round(max(0.0, self._open_until - now), 2),
                "last_error": self._last_error,
            }

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Endpoint {self.name} {self.base_url} {self.model}>"


def endpoints_from_env() -> list:
    """Build the ordered endpoint list from the deployment environment."""
    primary_base = _env_str(
        "HOST_LLM_PRIMARY_BASE",
        _env_str("MAGPIE_BASE_URL", DEFAULT_PRIMARY_BASE),
    )
    primary_model = _env_str(
        "HOST_LLM_PRIMARY_MODEL",
        _env_str("HOST_LLM_MODEL", DEFAULT_PRIMARY_MODEL),
    )
    secondary_base = _env_str("HOST_LLM_SECONDARY_BASE", DEFAULT_SECONDARY_BASE)
    secondary_model = _env_str("HOST_LLM_SECONDARY_MODEL", DEFAULT_SECONDARY_MODEL)
    failures = _env_int("HOST_LLM_FAILOVER_FAILURES", 2)
    cooldown = _env_float("HOST_LLM_FAILOVER_COOLDOWN", 30.0)

    specs = [("primary", primary_base, primary_model)]
    if secondary_base and secondary_base != primary_base:
        specs.append(("secondary", secondary_base, secondary_model))
    else:
        logger.warning("[LLM] secondary endpoint equals primary; failover disabled")

    return [
        Endpoint(name, base, model, api_key=os.getenv("MAGPIE_API_KEY") or "not-needed",
                 max_failures=failures, cooldown=cooldown)
        for name, base, model in specs
    ]


class _Completions:
    """openai-compatible ``chat.completions`` facade backed by the pool."""

    def __init__(self, pool: "LLMPool"):
        self._pool = pool

    def create(self, **kwargs: Any):
        return self._pool.create(**kwargs)


class _Chat:
    def __init__(self, pool: "LLMPool"):
        self.completions = _Completions(pool)


class LLMPool:
    """Ordered endpoints with per-endpoint breakers and in-call failover."""

    def __init__(
        self,
        endpoints: Iterable[Endpoint],
        *,
        client_factory: Callable[[Endpoint], Any] | None = None,
        clock: Callable[[], float] | None = None,
        attempt_timeout: float | None = None,
        retryable: Callable[[BaseException], bool] = is_retryable,
        logger_=logger,
    ):
        self._endpoints = list(endpoints)
        if not self._endpoints:
            raise ValueError("LLMPool needs at least one endpoint")
        self._client_factory = client_factory or _default_client_factory
        self._clients: dict = {}
        self._clients_lock = threading.Lock()
        self._clock = clock or time.monotonic
        self._attempt_timeout = (
            _env_float("HOST_LLM_ATTEMPT_TIMEOUT", 8.0)
            if attempt_timeout is None else attempt_timeout
        )
        self._retryable = retryable
        self._log = logger_
        self.chat = _Chat(self)

    # ── introspection ──────────────────────────────────────────────────────
    @property
    def endpoints(self) -> list:
        return list(self._endpoints)

    def order(self, now: float | None = None) -> list:
        """Healthy endpoints in preference order, then open ones as last resort."""
        now = self._clock() if now is None else now
        healthy = [ep for ep in self._endpoints if ep.available(now)]
        open_ = [ep for ep in self._endpoints if not ep.available(now)]
        return healthy + open_

    def preferred(self, now: float | None = None) -> Endpoint:
        return self.order(now)[0]

    def status(self) -> dict:
        now = self._clock()
        return {
            "preferred": self.preferred(now).name,
            "endpoints": [ep.snapshot(now) for ep in self._endpoints],
        }

    def reset(self) -> None:
        for ep in self._endpoints:
            ep.mark_ok()

    # ── calls ──────────────────────────────────────────────────────────────
    def create(self, *, messages, model=None, timeout=None, attempt_timeout=None,
               **kwargs: Any):
        """Run one chat completion, failing over across endpoints.

        ``model`` is accepted for openai compatibility and ignored: each
        endpoint owns its model name, which is the whole point of failover —
        a secondary provider never serves the same model id.
        """
        budget = None
        if timeout is not None:
            cap = self._attempt_timeout if attempt_timeout is None else attempt_timeout
            budget = float(timeout) if cap is None else min(float(timeout), float(cap))
        elif attempt_timeout is not None:
            budget = float(attempt_timeout)

        last_exc: BaseException | None = None
        tried = []
        order = self.order()
        for idx, ep in enumerate(order):
            tried.append(ep.name)
            try:
                resp = self._call_one(ep, messages=messages, timeout=budget, **kwargs)
            except BaseException as exc:  # noqa: BLE001 - classified below
                if not self._retryable(exc):
                    # A fatal 4xx on the preferred healthy endpoint still
                    # surfaces immediately (misconfigured model/key), but if
                    # we are already failing over and the only remaining
                    # endpoints are circuit-open last resorts, try them before
                    # giving up so a stale model alias on one endpoint does
                    # not hide a recovered primary.
                    later_open = any(
                        not later.available(self._clock())
                        for later in order[idx + 1:])
                    if later_open:
                        self._log.error(
                            "[LLM] %s rejected the request (%s); probing "
                            "circuit-open endpoint(s)", ep.name, _short(exc))
                        last_exc = exc
                        continue
                    self._log.error("[LLM] %s rejected the request (%s); not failing over",
                                    ep.name, _short(exc))
                    raise
                last_exc = exc
                opened = ep.mark_failure(self._clock(), _short(exc))
                if opened:
                    self._log.warning("[LLM] %s open; next call prefers %s",
                                      ep.name, self.order()[0].name)
                continue
            ep.mark_ok()
            if len(tried) > 1:
                self._log.warning("[LLM] answered by %s after failover from %s",
                                  ep.name, ",".join(tried[:-1]))
            return resp
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("no LLM endpoint could serve the request")

    def _call_one(self, ep: Endpoint, *, messages, timeout, **kwargs):
        client = self._client(ep, timeout)
        body = dict(kwargs)
        body.pop("model", None)
        return client.chat.completions.create(
            model=ep.model, messages=messages, **body,
        )

    def _client(self, ep: Endpoint, timeout):
        key = (ep.base_url, ep.api_key, timeout)
        with self._clients_lock:
            client = self._clients.get(key)
            if client is None:
                client = self._client_factory(ep, timeout)
                self._clients[key] = client
            return client


def _default_client_factory(ep: Endpoint, timeout):
    from openai import OpenAI

    return OpenAI(
        api_key=ep.api_key,
        base_url=ep.base_url,
        timeout=timeout if timeout is not None else 60.0,
        max_retries=0,  # the pool retries across endpoints, not the client
    )


def _short(exc: BaseException, limit: int = 180) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text[:limit]


_POOL = None
_POOL_LOCK = threading.Lock()


def get_pool() -> LLMPool:
    """Process-wide pool built from the environment on first use."""
    global _POOL
    if _POOL is not None:
        return _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = LLMPool(endpoints_from_env())
            status = _POOL.status()
            logger.info(
                "[LLM] pool ready: %s",
                " -> ".join(f"{e['name']}({e['model']} @ {e['base_url']})"
                            for e in status["endpoints"]),
            )
        return _POOL


def reset_pool_for_tests(pool: LLMPool | None = None) -> None:
    """Replace the process-wide pool (tests only)."""
    global _POOL
    _POOL = pool
