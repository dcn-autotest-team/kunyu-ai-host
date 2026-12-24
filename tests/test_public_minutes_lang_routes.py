"""公开分享纪要译文路由契约测试（#328）。

覆盖：
- 无 ``lang``：与基线 app（只装 host_routes）同请求正文 sha256 逐字节一致；
- ``lang=en``：200、``data.md``/``data.markdown`` 为译文、
  ``translation_unavailable=false``、公开信封（meeting）保留；
- ``lang=zh``：原文直出、零翻译调用、不占配额；
- ``lang=zh-Hans`` / ``lang=zh-Hant`` / ``lang=xx``：400 ``unsupported_lang``
  + ``allowed``，零翻译调用、零计数；
- 失效（过期）token → 404 ``invalid_token``「链接无效或已过期」；已撤销 →
  410 ``share_revoked``「链接已失效，请联系主持人重新获取」；均与无 ``lang``
  的同请求状态码/文案一致，且不翻译、不计数；
- 限次：同 token 同场第 11 次 cache-miss 请求 429 + ``retry_after_seconds``
  + ``Retry-After``；推进时钟或换 token 恢复 200；
- 缓存命中：全部命中翻译缓存的请求不计配额（连打 >10 次仍 200）；
- 失败请求（400/404）不消耗配额（计数查询证明）；
- 翻译不可达：200 + 原文 + ``translation_unavailable=true``，原因只进日志。

Run: python -m unittest tests.test_public_minutes_lang_routes -v
"""
import asyncio
import hashlib
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.minutes.store import connect, init_db
from server import host_routes, minutes_lang_routes, share_registry, share_token
from server import public_minutes_lang_routes as routes
from server.auth_middleware import control_auth_middleware

MEET = "meet-lang-328-001"
MEET_OTHER = "meet-lang-328-002"
SHARE_KEY = "unit-test-public-lang-key"
MD = """# 会议纪要 2026-12-15 10:00

## 结论
- 本次会议确认公开分享的译文由服务端生成。

## 待办
- 张伟负责补充公开路由的降级说明。
"""


def _clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in (
        "KUNYU_CONTROL_TOKEN", "EVENT_CONTROL_TOKEN",
        "KUNYU_MINUTES_SHARE_KEY", "KUNYU_MINUTES_SHARE_TTL_SEC",
        "KUNYU_PUBLIC_BASE_URL", "KUNYU_SHARE_REGISTRY_DB",
    )}
    env.update(extra)
    return env


def _seed(db, meeting_key, meeting_id, markdown):
    conn = connect(db)
    try:
        conn.execute(
            "INSERT INTO meetings (meeting_key, meeting_id, title, status, "
            "started_at, ended_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (meeting_key, meeting_id, "客户会议", "closed",
             "2026-12-15T10:00:00", "2026-12-15T10:30:00",
             "2026-12-15T10:05:00"),
        )
        conn.execute(
            "INSERT INTO minutes_docs (meeting_key, doc_json, markdown, md_name, "
            "generated_at) VALUES (?,?,?,?,?)",
            (meeting_key, json.dumps({"meeting_id": meeting_id}), markdown,
             f"{meeting_key}.md", "2026-12-15T10:05:00"),
        )
    finally:
        conn.close()


class FakeEngine:
    """确定性引擎替身；``cached=True`` 模拟全部命中 translator 缓存。"""

    concurrency = 2

    def __init__(self, cached=False, fail=False):
        self.calls = []
        self.cached = cached
        self.fail = fail

    def translate(self, text, lang, *, meeting_id=None, context=None, final=True):
        self.calls.append(text)
        if self.fail:
            return {"original": text, "translation": "", "lang": lang,
                    "translation_unavailable": True, "cached": False,
                    "reason": "timeout"}
        return {"original": text, "translation": f"[{lang}] {text}",
                "lang": lang, "translation_unavailable": False,
                "cached": self.cached, "reason": ""}

    def peek_cached(self, text, lang, *, meeting_id=None):
        if not self.cached or self.fail:
            return None
        return {"original": text, "translation": f"[{lang}] {text}",
                "lang": lang, "translation_unavailable": False,
                "cached": True, "reason": ""}


class FailingLLM:
    def __init__(self):
        self.calls = 0

    def __call__(self, messages, timeout):
        self.calls += 1
        raise TimeoutError("connect timeout")


class CacheOnlyEngine:
    """Cache-only engine: translate() must never be called."""

    concurrency = 1

    def __init__(self):
        self.translate_calls = 0
        self.peek_calls = 0

    def translate(self, text, lang, *, meeting_id=None, context=None, final=True):
        self.translate_calls += 1
        raise AssertionError("translate must not run for a pure cache hit")

    def peek_cached(self, text, lang, *, meeting_id=None):
        self.peek_calls += 1
        return {"original": text, "translation": f"[{lang}] {text}",
                "lang": lang, "translation_unavailable": False,
                "cached": True, "reason": ""}


class BlockingEngine:
    """Thread-blocking engine used to probe the single public job slot."""

    concurrency = 1

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self._lock = threading.Lock()

    def translate(self, text, lang, *, meeting_id=None, context=None, final=True):
        with self._lock:
            self.calls.append(meeting_id or "")
        self.started.set()
        self.release.wait(5.0)
        return {"original": text, "translation": f"[{lang}] {text}",
                "lang": lang, "translation_unavailable": False,
                "cached": False, "reason": ""}


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class _Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="public-lang-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.db = root / "meetings.db"
        init_db(self.db)
        self._prev = {}
        for key, value in (
            ("MEETING_DB", str(self.db)),
            ("KUNYU_SHARE_REGISTRY_DB", str(root / "share_links.db")),
            ("VOCAB_DIR", str(root / "vocab")),
        ):
            self._prev[key] = os.environ.get(key)
            os.environ[key] = value
        Path(os.environ["VOCAB_DIR"]).mkdir(parents=True)
        self.addCleanup(self._restore)
        _seed(self.db, "k-lang", MEET, MD)
        _seed(self.db, "k-other", MEET_OTHER, "# 另一场\n\n正文")
        self.clock = FakeClock()
        self.limiter = routes.RateLimiter(clock=self.clock)
        self.engine = FakeEngine()
        self.app = web.Application(middlewares=[control_auth_middleware])
        host_routes.setup_host_routes(self.app)
        routes.setup_public_minutes_lang_routes(
            self.app, engine=self.engine, limiter=self.limiter)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    def _restore(self):
        for key, value in self._prev.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    async def asyncTearDown(self):
        await self.client.close()

    def token(self, meeting_id=MEET, **kw):
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            return share_token.mint_share_token(meeting_id, **kw)

    async def get(self, path):
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            return await self.client.get(path)

    async def swap_engine(self, engine):
        """替换翻译引擎：重建 app/TestServer（保留同一个进程内计数器）。"""
        await self.client.close()
        self.app = web.Application(middlewares=[control_auth_middleware])
        host_routes.setup_host_routes(self.app)
        routes.setup_public_minutes_lang_routes(
            self.app, engine=engine, limiter=self.limiter)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()


class PublicMinutesLangTestCase(_Base):
    async def test_lang_en_translates_and_keeps_public_envelope(self):
        token = self.token()
        resp = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(resp.status, 200)
        payload = await resp.json()
        data = payload["data"]
        self.assertIs(payload["ok"], True)
        self.assertEqual(data["meeting"]["id"], MEET)
        self.assertEqual(data["meeting"]["title"], "客户会议")
        self.assertEqual(data["lang"], "en")
        self.assertFalse(data["translation_unavailable"])
        self.assertEqual(data["md"], data["markdown"])
        self.assertIn("[en] 会议纪要", data["md"])
        self.assertIn("[en] 本次会议确认公开分享的译文由服务端生成。", data["md"])
        self.assertNotEqual(data["md"], MD)
        self.assertGreater(len(self.engine.calls), 0)
        self.assertEqual(data["attempted"], data["total"])
        self.assertEqual(self.limiter.misses_total, 1)
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        self.assertEqual(resp.headers.get("Referrer-Policy"), "no-referrer")

    async def test_lang_zh_returns_source_without_translation_or_quota(self):
        token = self.token()
        resp = await self.get(f"/api/public/minutes/{token}?lang=zh")
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertEqual(data["lang"], "zh")
        self.assertEqual(data["md"], MD)
        self.assertEqual(data["markdown"], MD)
        self.assertFalse(data["translation_unavailable"])
        self.assertEqual(self.engine.calls, [])
        self.assertEqual(self.limiter.misses_total, 0)
        self.assertEqual(self.limiter.usage(self._key(token)), {"minute": 0, "hour": 0})

    async def test_hans_hant_and_unknown_lang_are_400_with_zero_translation(self):
        token = self.token()
        for lang in ("zh-Hans", "zh-Hant", "zh-CN", "xx", "english"):
            with self.subTest(lang=lang):
                resp = await self.get(f"/api/public/minutes/{token}?lang={lang}")
                self.assertEqual(resp.status, 400)
                body = await resp.json()
                self.assertEqual(body["code"], "unsupported_lang")
                self.assertEqual(body["allowed"], ["en", "ja", "ko", "zh"])
        self.assertEqual(self.engine.calls, [])
        self.assertEqual(self.limiter.misses_total, 0)
        self.assertEqual(self.limiter.limited_total, 0)

    async def test_expired_token_matches_existing_semantics(self):
        token = self.token(now=1_000_000_000.0, ttl_sec=1)
        bare = await self.get(f"/api/public/minutes/{token}")
        with_lang = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(bare.status, 404)
        self.assertEqual(with_lang.status, 404)
        base = await bare.json()
        body = await with_lang.json()
        self.assertEqual(body["message"], "链接无效或已过期")
        self.assertEqual(body["error"]["code"], "invalid_token")
        self.assertEqual(body["message"], base["message"])
        self.assertEqual(body["error"]["code"], base["error"]["code"])
        self.assertEqual(with_lang.headers.get("Cache-Control"), "no-store")
        self.assertEqual(self.engine.calls, [])
        self.assertEqual(self.limiter.misses_total, 0)

    async def test_revoked_token_matches_existing_semantics(self):
        token = self.token()
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            record = share_registry.register(token, MEET, 9_999_999_999_999)
            share_registry.revoke(record["share_id"], MEET)
        bare = await self.get(f"/api/public/minutes/{token}")
        with_lang = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(bare.status, 410)
        self.assertEqual(with_lang.status, 410)
        base = await bare.json()
        body = await with_lang.json()
        self.assertEqual(body["message"], "链接已失效，请联系主持人重新获取")
        self.assertEqual(body["error"]["code"], "share_revoked")
        self.assertEqual(body["message"], base["message"])
        self.assertEqual(body["error"]["code"], base["error"]["code"])
        self.assertEqual(self.engine.calls, [])
        self.assertEqual(self.limiter.misses_total, 0)

    async def test_no_lang_body_is_byte_identical_to_baseline_app(self):
        baseline_app = web.Application(middlewares=[control_auth_middleware])
        host_routes.setup_host_routes(baseline_app)
        baseline = TestClient(TestServer(baseline_app))
        await baseline.start_server()
        self.addAsyncCleanup(baseline.close)
        token = self.token()
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            first = await self.client.get(f"/api/public/minutes/{token}")
            second = await baseline.get(f"/api/public/minutes/{token}")
        body_a = await first.read()
        body_b = await second.read()
        self.assertEqual(hashlib.sha256(body_a).hexdigest(),
                         hashlib.sha256(body_b).hexdigest())
        self.assertEqual(body_a, body_b)
        self.assertEqual(first.status, second.status)

    async def test_lang_on_sibling_public_route_passes_through(self):
        token = self.token()
        bare = await self.get(f"/api/public/minutes/{token}/recording")
        with_lang = await self.get(
            f"/api/public/minutes/{token}/recording?lang=en")
        self.assertEqual(bare.status, with_lang.status)
        self.assertEqual(await bare.read(), await with_lang.read())
        self.assertEqual(self.engine.calls, [])

    def _key(self, token, meeting_id=MEET):
        return "%s\x00%s" % (token, meeting_id)

    async def _wait_until(self, predicate, timeout=3.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not predicate():
            if loop.time() > deadline:
                self.fail("condition was not met in time")
            await asyncio.sleep(0.01)

    async def test_rate_limit_eleventh_miss_is_429_then_recovers(self):
        token = self.token()
        for attempt in range(1, 11):
            with self.subTest(attempt=attempt):
                resp = await self.get(f"/api/public/minutes/{token}?lang=en")
                self.assertEqual(resp.status, 200)
        self.assertEqual(self.limiter.usage(self._key(token))["minute"], 10)

        before_calls = len(self.engine.calls)
        limited = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(limited.status, 429)
        # Over-quota cache-miss must be rejected BEFORE calling the translator.
        self.assertEqual(len(self.engine.calls), before_calls)
        body = await limited.json()
        self.assertEqual(body["code"], "rate_limited")
        retry = body["retry_after_seconds"]
        self.assertIsInstance(retry, int)
        self.assertGreaterEqual(retry, 1)
        self.assertEqual(limited.headers.get("Retry-After"), str(retry))
        self.assertEqual(limited.headers.get("Cache-Control"), "no-store")
        self.assertEqual(self.limiter.misses_total, 10)
        self.assertEqual(self.limiter.limited_total, 1)
        self.assertNotIn(token, await limited.text())

        # 时间推进到新的分钟窗口：同 token 恢复 200（小时计数仍未超）。
        self.clock.advance(61)
        recovered = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(recovered.status, 200)
        self.assertEqual(self.limiter.usage(self._key(token))["minute"], 1)

        # 换一条 token（同会议）：新键，立即 200。
        other = self.token(ttl_sec=7200)
        fresh = await self.get(f"/api/public/minutes/{other}?lang=en")
        self.assertEqual(fresh.status, 200)
        self.assertEqual(self.limiter.usage(self._key(other))["minute"], 1)

    async def test_cache_hits_do_not_consume_quota(self):
        token = self.token()
        for _ in range(10):
            resp = await self.get(f"/api/public/minutes/{token}?lang=en")
            self.assertEqual(resp.status, 200)
        self.assertEqual(self.limiter.misses_total, 10)

        # 全部命中缓存：11 次以上仍 200，不再吃分钟/小时配额。
        await self.swap_engine(FakeEngine(cached=True))
        for _ in range(12):
            hit = await self.get(f"/api/public/minutes/{token}?lang=en")
            self.assertEqual(hit.status, 200)
            data = (await hit.json())["data"]
            self.assertEqual(data["cached"], data["attempted"])
        self.assertEqual(self.limiter.cache_hits_total, 12)
        self.assertEqual(self.limiter.misses_total, 10)
        self.assertEqual(self.limiter.limited_total, 0)
        self.assertEqual(self.limiter.usage(self._key(token)), {"minute": 10, "hour": 10})

    async def test_failed_requests_do_not_consume_quota(self):
        # 15 次无效 token：全部 404，不翻译也不进计数。
        for _ in range(15):
            resp = await self.get("/api/public/minutes/garbage?lang=en")
            self.assertEqual(resp.status, 404)
        self.assertEqual(self.engine.calls, [])
        self.assertEqual(self.limiter.misses_total, 0)

        # 15 次非法 lang：400，同样不占配额。
        token = self.token()
        for _ in range(15):
            resp = await self.get(f"/api/public/minutes/{token}?lang=xx")
            self.assertEqual(resp.status, 400)
        self.assertEqual(self.limiter.misses_total, 0)
        self.assertEqual(self.limiter.limited_total, 0)
        self.assertEqual(self.limiter.usage(self._key(token)),
                         {"minute": 0, "hour": 0})

        # 紧接着的合法请求仍是第 1 次，200。
        resp = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(resp.status, 200)
        self.assertEqual(self.limiter.usage(self._key(token))["minute"], 1)

    async def test_pure_cache_snapshot_over_quota_never_calls_translate(self):
        token = self.token()
        self.limiter.consume(self._key(token))  # quota already exhausted
        engine = CacheOnlyEngine()
        await self.swap_engine(engine)
        resp = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertFalse(data["translation_unavailable"])
        self.assertGreater(data["attempted"], 0)
        self.assertEqual(data["cached"], data["attempted"])
        self.assertEqual(engine.translate_calls, 0)
        self.assertEqual(engine.peek_calls, data["attempted"])
        self.assertEqual(self.limiter.usage(self._key(token)),
                         {"minute": 1, "hour": 1})
        self.assertEqual(self.limiter.cache_hits_total, 1)

    async def test_cache_clear_after_snapshot_costs_no_llm_or_quota(self):
        from host import translate
        llm_calls = []

        def llm(messages, timeout):
            llm_calls.append(1)
            return "Translated sentence."

        engine = translate.Translator(
            llm=llm, vocab_terms=lambda meeting: [], timeout=1.0, concurrency=1)
        await self.swap_engine(engine)
        token = self.token()
        warm = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(warm.status, 200)
        calls_after_warm = len(llm_calls)
        self.assertGreater(calls_after_warm, 0)
        for _ in range(self.limiter.per_minute - 1):
            self.limiter.consume(self._key(token))
        self.assertEqual(self.limiter.usage(self._key(token))["minute"],
                         self.limiter.per_minute)

        # Simulate a legitimate cache clear after the batch snapshot was read.
        original_peek = engine.peek_cached
        total_units = len(minutes_lang_routes._allowed_units(MD)[1])
        seen = {"count": 0}

        def peek_then_clear(text, lang, *, meeting_id=None):
            hit = original_peek(text, lang, meeting_id=meeting_id)
            seen["count"] += 1
            if seen["count"] == total_units:
                engine.clear_cache()
            return hit

        engine.peek_cached = peek_then_clear
        resp = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertFalse(data["translation_unavailable"])
        self.assertEqual(data["cached"], data["attempted"])
        self.assertEqual(len(llm_calls), calls_after_warm)
        self.assertEqual(self.limiter.usage(self._key(token))["minute"],
                         self.limiter.per_minute)
        self.assertEqual(self.limiter.cache_hits_total, 1)

    async def test_partial_cache_hit_is_429_when_quota_exhausted(self):
        class PartialCacheEngine:
            concurrency = 1

            def __init__(self):
                self.translate_calls = 0
                self.peeks = 0

            def translate(self, text, lang, *, meeting_id=None, context=None,
                          final=True):
                self.translate_calls += 1
                raise AssertionError("over-quota request must not translate")

            def peek_cached(self, text, lang, *, meeting_id=None):
                self.peeks += 1
                if self.peeks > 1:
                    return None
                return {"original": text, "translation": f"[{lang}] {text}",
                        "lang": lang, "translation_unavailable": False,
                        "cached": True, "reason": ""}

        token = self.token()
        for _ in range(self.limiter.per_minute):
            self.limiter.consume(self._key(token))
        engine = PartialCacheEngine()
        await self.swap_engine(engine)
        resp = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(resp.status, 429)
        self.assertEqual(engine.translate_calls, 0)

    async def test_single_public_job_slot_serializes_cross_key_requests(self):
        engine = BlockingEngine()
        await self.swap_engine(engine)
        self.addCleanup(engine.release.set)
        token_a = self.token()
        token_b = self.token(MEET_OTHER, ttl_sec=7200)
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            task_a = asyncio.create_task(
                self.client.get(f"/api/public/minutes/{token_a}?lang=en"))
            await self._wait_until(engine.started.is_set)
            self.assertEqual(minutes_lang_routes._JOB_POOL._work_queue.qsize(), 0)
            task_b = asyncio.create_task(
                self.client.get(f"/api/public/minutes/{token_b}?lang=en"))
            await self._wait_until(
                lambda: self.limiter.usage(
                    self._key(token_b, MEET_OTHER))["minute"] == 1)
            self.assertEqual(engine.calls.count(MEET_OTHER), 0)
            self.assertEqual(minutes_lang_routes._JOB_POOL._work_queue.qsize(), 0)
            engine.release.set()
            resp_a, resp_b = await asyncio.gather(task_a, task_b)
        self.assertEqual(resp_a.status, 200)
        self.assertEqual(resp_b.status, 200)
        self.assertGreater(engine.calls.count(MEET_OTHER), 0)

    async def test_cancel_queued_request_refunds_quota_without_running_job(self):
        engine = BlockingEngine()
        await self.swap_engine(engine)
        self.addCleanup(engine.release.set)
        token_a = self.token()
        token_b = self.token(MEET_OTHER, ttl_sec=7200)
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            task_a = asyncio.create_task(
                self.client.get(f"/api/public/minutes/{token_a}?lang=en"))
            await self._wait_until(engine.started.is_set)
            task_b = asyncio.create_task(
                self.client.get(f"/api/public/minutes/{token_b}?lang=en"))
            await self._wait_until(
                lambda: self.limiter.usage(
                    self._key(token_b, MEET_OTHER))["minute"] == 1)
            task_b.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task_b
            await self._wait_until(
                lambda: self.limiter.usage(
                    self._key(token_b, MEET_OTHER))["minute"] == 0)
            self.assertEqual(self.limiter.usage(
                self._key(token_b, MEET_OTHER)), {"minute": 0, "hour": 0})
            self.assertEqual(engine.calls.count(MEET_OTHER), 0)
            engine.release.set()
            resp_a = await asyncio.wait_for(task_a, timeout=5)
        self.assertEqual(resp_a.status, 200)

    async def test_cancel_running_request_holds_slot_until_physical_done(self):
        engine = BlockingEngine()
        await self.swap_engine(engine)
        self.addCleanup(engine.release.set)
        token_a = self.token()
        token_b = self.token(MEET_OTHER, ttl_sec=7200)
        with mock.patch.dict(os.environ, _clean_env(
                KUNYU_MINUTES_SHARE_KEY=SHARE_KEY), clear=True):
            task_a = asyncio.create_task(
                self.client.get(f"/api/public/minutes/{token_a}?lang=en"))
            await self._wait_until(engine.started.is_set)
            task_b = asyncio.create_task(
                self.client.get(f"/api/public/minutes/{token_b}?lang=en"))
            await self._wait_until(
                lambda: self.limiter.usage(
                    self._key(token_b, MEET_OTHER))["minute"] == 1)
            task_a.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task_a
            await asyncio.sleep(0.05)
            self.assertEqual(engine.calls.count(MEET_OTHER), 0)
            self.assertEqual(minutes_lang_routes._JOB_POOL._work_queue.qsize(), 0)
            self.assertEqual(self.limiter.usage(self._key(token_a))["minute"], 1)
            engine.release.set()
            resp_b = await asyncio.wait_for(task_b, timeout=5)
        self.assertEqual(resp_b.status, 200)
        self.assertGreater(engine.calls.count(MEET_OTHER), 0)

    async def test_submit_failure_refunds_quota_and_releases_slot(self):
        token = self.token()
        with mock.patch.object(
                minutes_lang_routes._JOB_POOL, "submit",
                side_effect=RuntimeError("pool down")):
            resp = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertTrue(data["translation_unavailable"])
        self.assertEqual(data["md"], MD)
        self.assertEqual(self.limiter.usage(self._key(token)),
                         {"minute": 0, "hour": 0})
        self.assertEqual(self.limiter.misses_total, 0)
        self.assertEqual(self.engine.calls, [])
        # Slot was released: the next normal request succeeds.
        self.engine.calls.clear()
        retry = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(retry.status, 200)
        self.assertGreater(len(self.engine.calls), 0)
        self.assertEqual(self.limiter.usage(self._key(token))["minute"], 1)

    async def test_job_timeout_keeps_slot_until_physical_job_finishes(self):
        engine = BlockingEngine()
        await self.swap_engine(engine)
        self.addCleanup(engine.release.set)
        token_a = self.token()
        token_b = self.token(MEET_OTHER, ttl_sec=7200)
        with mock.patch.object(
                routes, "PUBLIC_TRANSLATE_TIMEOUT_SEC", 0.05):
            resp_a = await self.get(f"/api/public/minutes/{token_a}?lang=en")
            self.assertEqual(resp_a.status, 200)
            data_a = (await resp_a.json())["data"]
            self.assertTrue(data_a["translation_unavailable"])
            self.assertEqual(data_a["md"], MD)
            self.assertEqual(engine.calls.count(MEET_OTHER), 0)
            # Physical future is still blocked, so the slot is still held.
            task_b = asyncio.create_task(
                self.get(f"/api/public/minutes/{token_b}?lang=en"))
            resp_b = await asyncio.wait_for(task_b, timeout=5)
            self.assertEqual(resp_b.status, 200)
            self.assertTrue((await resp_b.json())["data"]["translation_unavailable"])
            self.assertEqual(engine.calls.count(MEET_OTHER), 0)
            self.assertEqual(self.limiter.usage(
                self._key(token_b, MEET_OTHER)), {"minute": 0, "hour": 0})
        engine.release.set()
        # After the physical future ends, the slot is released for a new job.
        resp = await self.get(f"/api/public/minutes/{token_b}?lang=en")
        self.assertEqual(resp.status, 200)
        self.assertFalse((await resp.json())["data"]["translation_unavailable"])
        self.assertGreater(engine.calls.count(MEET_OTHER), 0)

    async def test_unreachable_engine_is_200_original_with_logged_reason(self):
        llm = FailingLLM()
        from host import translate
        engine = translate.Translator(
            llm=llm, timeout=3.0, concurrency=2, max_per_meeting=200,
            failure_threshold=3, cache_size=1000)
        await self.swap_engine(engine)
        token = self.token()
        with self.assertLogs("utils.logger", level="WARNING") as logs:
            resp = await self.get(f"/api/public/minutes/{token}?lang=en")
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertTrue(data["translation_unavailable"])
        self.assertEqual(data["translated"], 0)
        self.assertEqual(data["md"], MD)
        self.assertEqual(data["lang"], "en")
        self.assertNotIn("reason", data)
        self.assertTrue(any("首位原因=timeout" in line for line in logs.output))
        # 失败降级仍真正触发了翻译（cache miss），按契约计入配额且保持 200。
        self.assertEqual(self.limiter.misses_total, 1)


class RateLimiterTest(unittest.TestCase):
    def test_hour_limit_uses_the_long_window(self):
        clock = FakeClock()
        limiter = routes.RateLimiter(per_hour=12, clock=clock)
        for _ in range(10):
            self.assertEqual(limiter.consume("k"), 0)
        clock.advance(61)
        for _ in range(2):
            self.assertEqual(limiter.consume("k"), 0)
        self.assertEqual(limiter.usage("k")["hour"], 12)
        clock.advance(61)
        retry = limiter.consume("k")
        self.assertGreaterEqual(retry, 3000)
        self.assertEqual(limiter.limited_total, 1)
        self.assertEqual(limiter.usage("k")["hour"], 12)

    def test_default_thresholds_are_fixed(self):
        limiter = routes.RateLimiter()
        self.assertEqual((limiter.per_minute, limiter.per_hour), (10, 100))


if __name__ == "__main__":
    unittest.main()
