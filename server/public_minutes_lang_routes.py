"""公开分享纪要的译文路由：``GET /api/public/minutes/{token}?lang=``（#328）.

契约（协调方 2026-12-15 定稿）
-----------------------------
* **只在公开单场路由上加参数**：路径选择
  ``GET /api/public/minutes/{token}?lang=en|ja|ko|zh``。现有公开 handler 与
  URL 结构不动（页面/二维码里已发出去的链接保持原样）；新模块只在最内层
  追加一个中间件，本文件不改 ``server/host_routes.py``。
* **token 校验完全沿用现有分享登记**：实现里直接调用现有 handler（
  ``host_routes.public_minutes``），所以「失效/过期 → 404 ``invalid_token``
  ``链接无效或已过期``」「已撤销 → 410 ``share_revoked``
  ``链接已失效，请联系主持人重新获取``」「注册表故障 → 503」与原路由逐字
  一致；绝不读 ``KUNYU_CONTROL_TOKEN``（它只属于控制面）。带 ``lang`` 的
  错误请求原样返回 handler 的响应，不翻译、不计数。
* **翻译复用一个实现**：语言解析/400/降级/切分/翻译全部调用
  ``server/minutes_lang_routes.py``（``resolve_lang``、``_unsupported``、
  ``_translate_markdown``、``_engine``），本文件不复制第二套翻译。
  仅支持 ``en|ja|ko|zh``；``zh`` 原文直出；``zh-Hans/zh-Hant`` 一律 400
  ``unsupported_lang`` 并带 ``allowed``；翻译不可用/超时 → 200 + 原文 +
  ``translation_unavailable=true``，原因只进日志。
* **无 ``lang`` 零改动**：中间件在 ``"lang" not in request.query`` 时直接
  ``return await handler(request)``，同请求正文与 ``origin/main`` 逐字节一致。
* **响应字段**：保留公开路由原有 ``ok/code/data.meeting/markdown/...`` 信封，
  ``data.md`` 与 ``data.markdown`` 都是本次语言的正文（``data.md`` 与
  ``/api/host/minutes?lang=`` 同名），并补 ``lang``、``translation_unavailable``、
  ``translated/total/attempted/truncated/cached/elapsed_ms``；缓存命中累计只在
  进程内计数与 ``[PUBLIC-MINUTES-LANG] cache hit`` 日志里，不进公开响应。

防刷（阈值写死，不读环境变量）
------------------------------
* 键：``token + "\\x00" + meeting_id``（同一条分享链接的同一场会议）；
* 每分钟 ≤10 次、每小时 ≤100 次（滑动窗口：最近 60s / 3600s 内已计入的
  cache-miss 请求数）；
* 超限 → 429，body 带 ``code="rate_limited"``、``retry_after_seconds``，同时
  发 ``Retry-After`` 头；
* **失败请求不计入**：400/404/403/410/503 与 token 无效/过期都在 200 之前
  返回，不会进计数器；
* **缓存命中不耗配额**：先按整批读取缓存快照；一次请求的全部翻译单元都
  命中 ``host/translate.py`` 的缓存（``attempted>0 且 cached>=attempted``）→
  直接用快照生成正文，只累加进程内 ``cache_hits_total`` 并写日志，不占
  分钟/小时配额；``lang=zh`` 或没有可翻译单元同样不计数；
* **先预占再翻译**：其它可能调用 LLM 的请求在排队/翻译之前原子预占一次
  配额，超限立即 429（不触 LLM、不占窗口）；翻译全命中缓存、无翻译单元、
  排队取消或提交任务失败会退还预占；
* **单公开任务槽**：跨 key 同一时间只允许一个公开翻译任务进入共享单线程
  ``_JOB_POOL``（其它请求在槽上等待，不向池内排队），并设整体超时；
  超时/断连后槽要等物理任务真正结束才释放；
* 只有「200 且至少一个单元真正走了翻译（cache miss，含失败降级）」的请求
  才消耗一次配额；
* 计数**不落盘**、纯进程内（``OrderedDict`` + ``deque``，键数上限
  ``MAX_KEYS`` 按 FIFO 淘汰）。8010 今天是单进程 ``kunyu-app.service``，
  这是可接受的；限制与前提写进 ``docs/PUBLIC-MINUTES-LANG.md``：
  **多实例部署会各自计数**、**进程重启后配额重置**。将来出现多副本/多机
  部署，或需要跨重启保持配额时，才把 ``RateLimiter`` 换成共享存储
  （Redis 等）；在那之前不引入外部依赖。

落点：``server/routes.py`` 只加 ``setup_public_minutes_lang_routes(app)``
注册；无 ``lang`` 的请求和所有其它路由都不经过本中间件的逻辑。
"""
from __future__ import annotations

import asyncio
import json
import math
import threading
import time
from collections import OrderedDict, deque

from aiohttp import web

from server import minutes_lang_routes
from utils.logger import logger

# 现有公开单场路由的 canonical 形式（aiohttp 路由资源上的稳定字符串）。
PUBLIC_MINUTES_PATH = "/api/public/minutes/{token}"

# 阈值写死：不提供环境变量开关，避免部署时被悄悄放宽或收紧。
PER_MINUTE = 10
PER_HOUR = 100
WINDOW_MINUTE_SEC = 60
WINDOW_HOUR_SEC = 3600

# 公开翻译任务整体超时（排队等待 + 实际翻译共用）；单个公开任务由
# ``JOB_SLOT`` 串行化，避免匿名请求把引擎/单线程任务池排满。
PUBLIC_TRANSLATE_TIMEOUT_SEC = 30.0

# 进程内计数器键数上限（每条分享链接一场会议一个键）；超出按最久未用淘汰。
MAX_KEYS = 4096

LANG_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
}


class RateLimiter:
    """进程内滑动窗口计数器：只记录「真正触发翻译的 200」请求。

    时钟可注入（测试把时间推进/回拨）；``clock`` 默认 ``time.monotonic``，
    与进程同生命周期，重启即清零（见模块 docstring 的限制说明）。
    """

    def __init__(self, *, per_minute=PER_MINUTE, per_hour=PER_HOUR,
                 clock=None, max_keys=MAX_KEYS):
        self.per_minute = max(1, int(per_minute))
        self.per_hour = max(1, int(per_hour))
        self.clock = clock or time.monotonic
        self.max_keys = max(1, int(max_keys))
        self._lock = threading.Lock()
        self._events = OrderedDict()
        self.cache_hits_total = 0
        self.misses_total = 0
        self.limited_total = 0

    def _bucket(self, key):
        bucket = self._events.get(key)
        if bucket is None:
            bucket = deque()
            self._events[key] = bucket
            while len(self._events) > self.max_keys:
                self._events.popitem(last=False)
        else:
            self._events.move_to_end(key)
        return bucket

    @staticmethod
    def _count_since(bucket, now, seconds):
        cutoff = now - seconds
        return sum(1 for stamp in bucket if stamp > cutoff)

    def _retry_after_locked(self, bucket, now):
        minute = self._count_since(bucket, now, WINDOW_MINUTE_SEC)
        hour = len(bucket)
        if minute < self.per_minute and hour < self.per_hour:
            return 0
        retry = 0
        if minute >= self.per_minute:
            oldest = bucket[-self.per_minute]
            retry = max(retry, int(math.ceil(
                WINDOW_MINUTE_SEC - (now - oldest))))
        if hour >= self.per_hour:
            oldest = bucket[-self.per_hour]
            retry = max(retry, int(math.ceil(
                WINDOW_HOUR_SEC - (now - oldest))))
        return max(1, retry)

    def reserve(self, key):
        """先预占一次翻译配额；返回 ``(retry_after, stamp)``。

        允许时 stamp 是本次占用的时间戳，完成翻译后若确认全命中缓存可
        :meth:`refund` 退还；超限时不占窗口只累计 ``limited_total``。
        """
        now = self.clock()
        with self._lock:
            bucket = self._bucket(key)
            while bucket and bucket[0] <= now - WINDOW_HOUR_SEC:
                bucket.popleft()
            retry = self._retry_after_locked(bucket, now)
            if retry > 0:
                self.limited_total += 1
                return retry, None
            bucket.append(now)
            self.misses_total += 1
            return 0, now

    def refund(self, key, stamp) -> None:
        """退还一次未产生上游成本的预占（全缓存命中 / 无可翻译单元）。"""
        if stamp is None:
            return
        with self._lock:
            bucket = self._events.get(key)
            if not bucket:
                return
            for index, value in enumerate(bucket):
                if value == stamp:
                    del bucket[index]
                    self.misses_total = max(0, self.misses_total - 1)
                    break

    def consume(self, key) -> int:
        """记一次翻译请求；允许返回 0，超限返回 ``retry_after_seconds``。

        超限时**不**把本次请求写进窗口（失败请求不占配额），只累加
        ``limited_total``。返回值至少 1 秒。
        """
        retry, _stamp = self.reserve(key)
        return retry

    def note_cache_hit(self) -> None:
        """全部命中缓存的请求：只累加观测计数，不占分钟/小时配额。"""
        with self._lock:
            self.cache_hits_total += 1

    def usage(self, key) -> dict:
        """只读计数查询（测试/排障）：当前窗口内已计入的请求数。"""
        now = self.clock()
        with self._lock:
            bucket = self._events.get(key)
            if bucket is None:
                return {"minute": 0, "hour": 0}
            while bucket and bucket[0] <= now - WINDOW_HOUR_SEC:
                bucket.popleft()
            return {
                "minute": self._count_since(bucket, now, WINDOW_MINUTE_SEC),
                "hour": len(bucket),
            }


LIMITER = web.AppKey("public_minutes_lang_limiter", RateLimiter)
JOB_SLOT = web.AppKey("public_minutes_lang_job_slot", asyncio.Semaphore)


def _limiter(request) -> RateLimiter:
    return request.app[LIMITER]


def _job_slot(request) -> asyncio.Semaphore:
    return request.app[JOB_SLOT]


def _rate_limited(retry_after: int) -> web.Response:
    body = {
        "ok": False,
        "code": "rate_limited",
        "message": "请求过于频繁，请稍后再试",
        "retry_after_seconds": retry_after,
        "error": {
            "code": "rate_limited",
            "message": "请求过于频繁，请稍后再试",
            "retry_after_seconds": retry_after,
        },
    }
    return web.json_response(
        body, status=429,
        headers={**LANG_HEADERS, "Retry-After": str(retry_after)})


def _is_public_minutes(request) -> bool:
    route = getattr(request.match_info, "route", None)
    resource = getattr(route, "resource", None)
    return getattr(resource, "canonical", "") == PUBLIC_MINUTES_PATH


def _zero_report(markdown: str) -> dict:
    """``lang=zh`` / 无可翻译单元：不调引擎，字段与翻译报告同形。"""
    return {
        "md": markdown,
        "translated": 0,
        "total": 0,
        "attempted": 0,
        "truncated": False,
        "translation_unavailable": False,
        "cached": 0,
        "paragraphs": 0,
        "elapsed_ms": 0.0,
    }


def _lang_payload(payload: dict, report: dict, lang: str) -> web.Response:
    """保留公开路由原有信封，替换/补齐正文与翻译字段。"""
    data = dict(payload.get("data") or {})
    data.update({
        "md": report["md"],
        "markdown": report["md"],
        "lang": lang,
        "translation_unavailable": bool(report["translation_unavailable"]),
        "translated": report["translated"],
        "total": report["total"],
        "attempted": report["attempted"],
        "truncated": bool(report["truncated"]),
        "cached": report["cached"],
        "paragraphs": report["paragraphs"],
        "elapsed_ms": report["elapsed_ms"],
    })
    payload = dict(payload)
    payload["data"] = data
    return web.Response(
        text=json.dumps(payload, ensure_ascii=False),
        content_type="application/json",
        headers=LANG_HEADERS)


def _normalize_cached_hit(unit, hit):
    if not isinstance(hit, dict) or hit.get("translation_unavailable"):
        return None
    if not str(hit.get("translation") or "").strip():
        return None
    result = dict(hit)
    result.setdefault("original", unit.body)
    result["cached"] = True
    result["elapsed_ms"] = 0.0
    return result


def _cached_batch_snapshot(engine, markdown, lang, meeting_id):
    """Return ``(status, results)`` for a whole-batch cache-only snapshot.

    ``status=True`` carries the list of cached results for every allowed unit,
    so callers can render the response without ever invoking ``translate``.
    ``status=False`` means at least one unit must reach the LLM; ``status=None``
    means the engine offers no cache peek.  All non-empty results must come
    from one vocabulary generation (no mixed old/new glossary).
    """
    batch_peek = getattr(engine, "peek_cached_batch", None)
    peek = getattr(engine, "peek_cached", None)
    if not callable(batch_peek) and not callable(peek):
        return None, None
    try:
        _units, allowed, _paragraphs = minutes_lang_routes._allowed_units(markdown)
    except Exception:
        return None, None
    if not allowed:
        return True, []
    if callable(batch_peek):
        try:
            hits = batch_peek(
                [unit.body for unit in allowed], lang,
                meeting_id=meeting_id or None)
        except Exception:
            if not callable(peek):
                return None, None
        else:
            if not isinstance(hits, (list, tuple)) or len(hits) != len(allowed):
                return False, None
            results = []
            for unit, hit in zip(allowed, hits):
                item = _normalize_cached_hit(unit, hit)
                if item is None:
                    return False, None
                results.append(item)
            return True, results
    results = []
    versions = set()
    for unit in allowed:
        try:
            hit = peek(unit.body, lang, meeting_id=meeting_id or None)
        except Exception:
            return None, None
        item = _normalize_cached_hit(unit, hit)
        if item is None:
            return False, None
        version = item.get("vocab_version")
        if version:
            versions.add(str(version))
        results.append(item)
    if len(versions) > 1:
        return False, None
    return True, results


def _all_units_cached(engine, markdown, lang, meeting_id):
    """True/False when the engine can answer from cache only; None if unknown."""
    status, _results = _cached_batch_snapshot(engine, markdown, lang, meeting_id)
    return status


def _fallback_report(markdown, started_at):
    """Original text with ``translation_unavailable=true`` (timeout/submit)."""
    try:
        units, allowed, paragraphs = minutes_lang_routes._allowed_units(markdown)
    except Exception:
        units, allowed, paragraphs = [], [], 0
    return {
        "md": markdown,
        "translated": 0,
        "total": len(units),
        "attempted": len(allowed),
        "truncated": len(allowed) < len(units),
        "translation_unavailable": bool(units),
        "cached": 0,
        "paragraphs": paragraphs,
        "elapsed_ms": round((time.perf_counter() - started_at) * 1000.0, 1),
    }


def _release_slot_threadsafe(loop, slot):
    """Release the public job slot only after the physical future finished."""
    try:
        loop.call_soon_threadsafe(slot.release)
    except RuntimeError:
        pass


@web.middleware
async def public_minutes_lang_middleware(request, handler):
    if request.method != "GET" or "lang" not in request.query:
        return await handler(request)
    if not _is_public_minutes(request):
        return await handler(request)

    raw = request.query.get("lang", "")
    try:
        lang = minutes_lang_routes.resolve_lang(raw)
    except minutes_lang_routes.UnsupportedLang as exc:
        # 与 /api/host/minutes?lang= 同一个 400 体（code + allowed），
        # 发生在 handler/引擎之前，零翻译调用、零计数。
        return minutes_lang_routes._unsupported(exc)

    response = await handler(request)
    if (response.status != 200 or not isinstance(response, web.Response)
            or response.body is None):
        # 404 invalid_token / 410 share_revoked / 503 / minutes_not_found
        # 等原有语义原样返回，不翻译、不计数。
        return response
    try:
        payload = json.loads(response.body)
    except (TypeError, ValueError):
        return response
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("markdown"), str):
        return response

    meeting = data.get("meeting") if isinstance(data.get("meeting"), dict) else {}
    meeting_id = str(meeting.get("id") or "").strip()
    engine = minutes_lang_routes._engine(request)
    limiter = _limiter(request)
    token = request.match_info.get("token", "")
    limit_key = "%s\x00%s" % (token, meeting_id)
    markdown = data["markdown"]
    if lang == "zh":
        report = _zero_report(markdown)
        return _lang_payload(payload, report, lang)

    units, allowed, paragraphs = minutes_lang_routes._allowed_units(markdown)
    if not allowed:
        report = await minutes_lang_routes._translate_markdown(
            markdown, lang, meeting_id or None, engine)
        return _lang_payload(payload, report, lang)

    # Whole-batch snapshot first: a pure cache hit is free and never touches
    # the LLM, and the snapshot results are served directly even if the cache
    # is cleared a moment later.
    _snapshot, cached_results = _cached_batch_snapshot(
        engine, markdown, lang, meeting_id or None)
    if cached_results is not None:
        report = minutes_lang_routes._report_from_results(
            markdown, units, allowed, paragraphs, cached_results, lang,
            meeting_id or None, time.perf_counter())
        limiter.note_cache_hit()
        logger.info(
            "[PUBLIC-MINUTES-LANG] cache hit meeting=%s lang=%s units=%s total=%s",
            meeting_id or "-", lang, len(cached_results),
            limiter.cache_hits_total)
        return _lang_payload(payload, report, lang)

    # Any request that might call the LLM must reserve quota BEFORE queueing
    # or translating; over-limit requests return 429 without touching either.
    retry, reservation = limiter.reserve(limit_key)
    if retry > 0:
        logger.warning(
            "[PUBLIC-MINUTES-LANG] 429 meeting=%s lang=%s retry_after=%ss (before translate)",
            meeting_id or "-", lang, retry)
        return _rate_limited(retry)

    settled = False

    def refund_reservation():
        nonlocal settled
        if not settled:
            settled = True
            limiter.refund(limit_key, reservation)

    def keep_reservation():
        nonlocal settled
        settled = True

    slot = _job_slot(request)
    loop = asyncio.get_running_loop()
    started_at = time.perf_counter()
    deadline = time.monotonic() + PUBLIC_TRANSLATE_TIMEOUT_SEC
    acquired = False
    submitted = False
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise asyncio.TimeoutError()
        await asyncio.wait_for(slot.acquire(), timeout=remaining)
        acquired = True
        # While this request waited for the slot, an earlier job may have
        # filled the cache; serve that pure hit without submitting a job.
        _snapshot, cached_now = _cached_batch_snapshot(
            engine, markdown, lang, meeting_id or None)
        if cached_now is not None:
            slot.release()
            acquired = False
            refund_reservation()
            report = minutes_lang_routes._report_from_results(
                markdown, units, allowed, paragraphs, cached_now, lang,
                meeting_id or None, started_at)
            limiter.note_cache_hit()
            logger.info(
                "[PUBLIC-MINUTES-LANG] cache hit meeting=%s lang=%s units=%s total=%s",
                meeting_id or "-", lang, len(cached_now),
                limiter.cache_hits_total)
            return _lang_payload(payload, report, lang)
        try:
            future = minutes_lang_routes._JOB_POOL.submit(
                minutes_lang_routes._run_batch, engine, allowed, lang,
                meeting_id or None)
        except Exception:
            slot.release()
            acquired = False
            refund_reservation()
            logger.warning(
                "[PUBLIC-MINUTES-LANG] submit failed meeting=%s lang=%s",
                meeting_id or "-", lang, exc_info=True)
            return _lang_payload(
                payload, _fallback_report(markdown, started_at), lang)
        acquired = False
        submitted = True
        future.add_done_callback(
            lambda _future: _release_slot_threadsafe(loop, slot))
        wrapped = asyncio.wrap_future(future, loop=loop)
        remaining = deadline - time.monotonic()
        try:
            if remaining <= 0:
                raise asyncio.TimeoutError()
            results = await asyncio.wait_for(
                asyncio.shield(wrapped), timeout=remaining)
        except asyncio.TimeoutError:
            if future.cancel():
                refund_reservation()
            else:
                keep_reservation()
            logger.warning(
                "[PUBLIC-MINUTES-LANG] translation timeout meeting=%s lang=%s",
                meeting_id or "-", lang)
            return _lang_payload(
                payload, _fallback_report(markdown, started_at), lang)
        except asyncio.CancelledError:
            if future.cancel():
                refund_reservation()
            else:
                keep_reservation()
            raise
        except Exception:
            logger.exception(
                "[PUBLIC-MINUTES-LANG] translation job failed meeting=%s lang=%s",
                meeting_id or "-", lang)
            keep_reservation()
            return _lang_payload(
                payload, _fallback_report(markdown, started_at), lang)
    except asyncio.TimeoutError:
        if acquired:
            slot.release()
        refund_reservation()
        logger.warning(
            "[PUBLIC-MINUTES-LANG] queue timeout meeting=%s lang=%s",
            meeting_id or "-", lang)
        return _lang_payload(
            payload, _fallback_report(markdown, started_at), lang)
    except asyncio.CancelledError:
        if acquired:
            slot.release()
        if not submitted:
            refund_reservation()
        else:
            keep_reservation()
        raise
    except Exception:
        if acquired:
            slot.release()
        if not submitted:
            refund_reservation()
        else:
            keep_reservation()
        raise

    report = minutes_lang_routes._report_from_results(
        markdown, units, allowed, paragraphs, results, lang,
        meeting_id or None, started_at)
    attempted = int(report.get("attempted") or 0)
    cached = int(report.get("cached") or 0)
    if attempted and cached >= attempted:
        # 全部命中缓存（例如等待任务槽期间被前一个请求填满）：零上游成本，退还配额。
        refund_reservation()
        limiter.note_cache_hit()
        logger.info(
            "[PUBLIC-MINUTES-LANG] cache hit meeting=%s lang=%s units=%s total=%s",
            meeting_id or "-", lang, attempted, limiter.cache_hits_total)
    elif attempted:
        keep_reservation()
    else:
        refund_reservation()
    return _lang_payload(payload, report, lang)


def setup_public_minutes_lang_routes(app, engine=None, limiter=None):
    """注册公开分享纪要的 ``lang`` 中间件；不改任何既有路由。

    ``engine``/``limiter`` 只给测试注入；生产用 ``minutes_lang_routes`` 的
    默认引擎（懒创建）与本模块的默认单进程计数器。
    """
    app[LIMITER] = limiter if limiter is not None else RateLimiter()
    app[JOB_SLOT] = asyncio.Semaphore(1)
    if engine is not None:
        app[minutes_lang_routes.ENGINE] = engine
    app.middlewares.append(public_minutes_lang_middleware)
    return app
