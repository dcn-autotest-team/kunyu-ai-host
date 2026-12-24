"""Incremental bilingual captions: one final ASR line -> target-language text.

There is no dedicated MT service in this deployment. The existing
OpenAI-compatible endpoint (``MAGPIE_BASE_URL``; the same one the host brain,
KB answers and minutes extraction already use) is reused, so no new vendor or
credential is added.

Failure policy
--------------
Every failure is contained per line: the caller always gets the original text
plus ``translation_unavailable`` and a reason; nothing raises past the API and
one bad line never blocks another. Three consecutive failures open a 60 s
circuit; while open no request is sent. State is exported by
``circuit_status()`` (``/api/host/status`` -> ``translation_circuit``), not only
written to logs. Only *final* lines are translated; partials are rejected
before spending a request.

Glossary (#324 vocabulary)
--------------------------
The effective global + meeting vocabulary supplies locked renderings: an entry
may carry ``translations: {"en": "Kunyu", ...}``. A line containing the term or
one of its synonyms is sent with that exact rendering and the result is checked
for it. The check is data, not prompt trust: a missing rendering marks the line
``terms_enforced=false`` (after one stricter retry), never a silent success.

Cache
-----
Key = normalized text + canonical target language + vocabulary version. The
version is a SHA-256 over the effective vocabulary, so editing any term
invalidates the previous generation: old entries are never reused by a new
glossary. Identical concurrent calls share one request.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from hashlib import sha256
from typing import Any, Callable, Dict, List, Optional

import requests

from host import vocab
from utils.llm_compat import thinking_off_extra_body
from utils.logger import logger

DEFAULT_BASE = "http://127.0.0.1:3425/v1"
DEFAULT_MODEL = "npu/deepseek-v41-flash-1214-w4a8"

# The canonical tags are the API contract; aliases only smooth page input.
LANGUAGES = {
    "en": "English",
    "ja": "Japanese",
    "ko": "Korean",
    "zh-Hans": "Simplified Chinese",
    "zh-Hant": "Traditional Chinese",
}
_CANONICAL = {tag.lower(): tag for tag in LANGUAGES}
_LANG_ALIASES = {
    "zh": "zh-Hans",
    "zh-cn": "zh-Hans",
    "zh-sg": "zh-Hans",
    "zh-tw": "zh-Hant",
    "zh-hk": "zh-Hant",
}

MAX_TEXT_CHARS = 1200
MAX_CONTEXT_LINES = 3
MAX_MEETING_CHARS = 64
MAX_MEETINGS_TRACKED = 64


class InvalidLanguage(ValueError):
    """The requested target language is outside the API contract."""


def canonical_lang(raw) -> str:
    """Return a canonical tag from ``LANGUAGES`` or raise ``InvalidLanguage``."""
    value = str(raw or "").strip().replace("_", "-").lower()
    if value in _CANONICAL:
        return _CANONICAL[value]
    if value in _LANG_ALIASES:
        return _LANG_ALIASES[value]
    raise InvalidLanguage(
        "lang 必须是 %s 之一" % "/".join(sorted(LANGUAGES)))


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


def _env_on(name: str, default: bool = True) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "off", "no")


def _clean_text(value) -> str:
    value = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", " ", value).strip()


def _clean_context(raw) -> List[str]:
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    for item in raw[-MAX_CONTEXT_LINES:]:
        if isinstance(item, str):
            text = _clean_text(item)[:MAX_TEXT_CHARS]
            if text:
                out.append(text)
    return out


def _vocab_version(terms: List[Dict]) -> str:
    """Content digest of the effective glossary; schema ``version`` is static."""
    payload = json.dumps(
        [
            {
                "term": entry.get("term") or "",
                "type": entry.get("type") or "",
                "reading": entry.get("reading") or "",
                "synonyms": list(entry.get("synonyms") or []),
                "translations": dict(entry.get("translations") or {}),
            }
            for entry in terms
        ],
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return sha256(payload.encode("utf-8")).hexdigest()[:16]


def _cache_key(text: str, lang: str, version: str) -> str:
    body = "\x1f".join((lang, version, text))
    return sha256(body.encode("utf-8")).hexdigest()


def match_terms(text: str, terms: List[Dict], lang: str) -> List[Dict[str, str]]:
    """Terms whose canonical word or synonym occurs in ``text`` and are locked."""
    folded = vocab.fold_term(text)
    matches: List[Dict[str, str]] = []
    seen = set()
    for entry in terms:
        rendering = str((entry.get("translations") or {}).get(lang) or "").strip()
        if not rendering:
            continue
        candidates = [entry.get("term") or "", *(entry.get("synonyms") or [])]
        for candidate in sorted(candidates, key=len, reverse=True):
            key = vocab.fold_term(candidate)
            if not key or key not in folded or key in seen:
                continue
            seen.add(key)
            matches.append({
                "source": candidate,
                "term": entry.get("term") or candidate,
                "translation": rendering,
            })
            break
    return matches


def _messages(text: str, lang: str, context: List[str],
              matches: List[Dict[str, str]], strict: bool = False) -> List[Dict]:
    system = (
        "你是实时会议字幕翻译引擎。把用户给出的字幕原文翻译成%s。"
        "只输出译文本身：不要解释、不要加引号、不要重复原文。"
        "凡术语表列出的词，必须逐字使用给定译法，不得另译或改写。"
        "上下文句子只用于理解指代和语气，不要翻译它们。"
        % LANGUAGES[lang]
    )
    body: Dict[str, Any] = {"text": text}
    if context:
        body["previous_lines_for_context_only"] = context
    if matches:
        body["glossary"] = [
            {"spoken": item["source"], "must_translate_as": item["translation"]}
            for item in matches
        ]
    if strict and matches:
        body["hard_requirement"] = "译文必须原样包含：" + "；".join(
            item["translation"] for item in matches)
    return [{"role": "system", "content": system},
            {"role": "user", "content": json.dumps(body, ensure_ascii=False)}]


def _strip_model_output(raw) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if "</think>" in text:
        text = text.split("</think>")[-1].strip()
    fenced = re.match(r"```(?:json|text)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            for key in ("translation", "text", "output"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    text = value.strip()
                    break
    if text.startswith(("\"", "'")) and text.endswith(("\"", "'")) and len(text) > 1:
        text = text[1:-1].strip()
    if text.lower().startswith("translation:"):
        text = text.split(":", 1)[1].strip()
    return text


def _rendering_present(rendering: str, translation: str) -> bool:
    if not rendering:
        return True
    return rendering.casefold() in translation.casefold()


def _unavailable(original: str, lang: str, reason: str, **extra) -> Dict[str, Any]:
    result = {
        "original": original,
        "translation": "",
        "lang": lang,
        "target_language": LANGUAGES.get(lang, ""),
        "terms": [],
        "terms_enforced": False,
        "cached": False,
        "translation_unavailable": True,
        "reason": reason,
        "elapsed_ms": 0.0,
        "vocab_version": "",
        "meeting_id": "",
    }
    result.update(extra)
    return result


def _display(result: Dict[str, Any], raw: str) -> Dict[str, Any]:
    """Keep the caller's exact text on display; dedupe still uses normalized text."""
    result = dict(result)
    result["original"] = raw
    return result


class _Flight:
    """One in-flight upstream request and its same-generation result.

    Waiters must read ``result`` from the flight they joined instead of
    re-reading the cache after waking: a later retry may already have cached
    a newer generation while an older failed flight's waiter is still waking.
    """

    __slots__ = ("event", "generation", "result")

    def __init__(self, generation: int) -> None:
        self.event = threading.Event()
        self.generation = generation
        self.result: Optional[Dict[str, Any]] = None


class Translator:
    """Thread-safe translation service with cache, cap, timeout and breaker."""

    def __init__(
        self,
        *,
        llm: Optional[Callable[[List[Dict], float], str]] = None,
        vocab_terms: Optional[Callable[[Optional[str]], List[Dict]]] = None,
        clock: Optional[Callable[[], float]] = None,
        timeout: Optional[float] = None,
        concurrency: Optional[int] = None,
        max_per_meeting: Optional[int] = None,
        failure_threshold: Optional[int] = None,
        cooldown: Optional[float] = None,
        cache_size: Optional[int] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        enabled: Optional[bool] = None,
    ) -> None:
        self.timeout = float(timeout if timeout is not None else
                             _env_float("CAPTION_TRANSLATE_TIMEOUT", 3.0))
        self.concurrency = max(1, int(concurrency if concurrency is not None else
                                       _env_int("CAPTION_TRANSLATE_CONCURRENCY", 2)))
        self.max_per_meeting = max(1, int(
            max_per_meeting if max_per_meeting is not None else
            _env_int("CAPTION_TRANSLATE_MAX_PER_MEETING", 200)))
        self.failure_threshold = max(1, int(
            failure_threshold if failure_threshold is not None else
            _env_int("CAPTION_TRANSLATE_CIRCUIT_FAILURES", 3)))
        self.cooldown = float(cooldown if cooldown is not None else
                              _env_float("CAPTION_TRANSLATE_CIRCUIT_COOLDOWN", 60.0))
        self.cache_size = max(1, int(cache_size if cache_size is not None else
                                     _env_int("CAPTION_TRANSLATE_CACHE_SIZE", 1000)))
        self.base_url = (base_url or os.getenv("CAPTION_TRANSLATE_BASE_URL")
                         or os.getenv("MAGPIE_BASE_URL") or DEFAULT_BASE).rstrip("/")
        self.model = (model or os.getenv("CAPTION_TRANSLATE_MODEL")
                      or os.getenv("HOST_LLM_MODEL") or DEFAULT_MODEL)
        self.enabled = bool(enabled) if enabled is not None else _env_on(
            "CAPTION_TRANSLATE_ENABLED", True)
        self._llm = llm
        self._vocab_terms = vocab_terms or vocab.effective
        self._clock = clock or time.time
        self._semaphore = threading.BoundedSemaphore(self.concurrency)

        self._lock = threading.RLock()
        self._cache: "OrderedDict[str, Dict]" = OrderedDict()
        self._cache_generation = 0
        self._inflight: Dict[str, _Flight] = {}
        self._hits = 0
        self._misses = 0
        self._requests = 0
        self._failures = 0
        self._opened_at: Optional[float] = None
        self._open_count = 0
        self._last_error = ""
        self._capped_total = 0
        self._meetings: "OrderedDict[str, Dict[str, int]]" = OrderedDict()

    # ─── public API ─────────────────────────────────────────────────
    def translate(self, text, lang, *, meeting_id: Optional[str] = None,
                  context: Optional[List[str]] = None,
                  final: bool = True) -> Dict[str, Any]:
        raw = str(text or "").strip()
        original = _clean_text(raw)
        if not original:
            raise ValueError("text 不能为空")
        if len(original) > MAX_TEXT_CHARS:
            raise ValueError("text 超过 %d 字" % MAX_TEXT_CHARS)
        target = canonical_lang(lang)
        meeting = str(meeting_id or vocab.active_meeting() or "").strip()[:MAX_MEETING_CHARS]
        if not final:
            return _display(_unavailable(original, target, "partial_skipped",
                                         meeting_id=meeting, final=False), raw)
        if not self.enabled:
            return _display(_unavailable(original, target, "translation_disabled",
                                         meeting_id=meeting), raw)
        context = _clean_context(context)

        terms = self._load_terms(meeting or None)
        version = _vocab_version(terms)
        matches = match_terms(original, terms, target)
        key = _cache_key(original, target, version)

        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._hits += 1
                self._cache.move_to_end(key)
                result = dict(hit)
                result["cached"] = True
                result["elapsed_ms"] = 0.0
                return _display(result, raw)
            flight = self._inflight.get(key)
            if flight is not None and flight.generation != self._cache_generation:
                flight = None
            if flight is None:
                self._misses += 1
                flight = _Flight(self._cache_generation)
                self._inflight[key] = flight
                leader = True
            else:
                leader = False

        if not leader:
            flight.event.wait(self.timeout + 1.0)
            shared = flight.result
            if shared is not None:
                result = dict(shared)
                result["cached"] = not bool(
                    result.get("translation_unavailable"))
                result["elapsed_ms"] = 0.0
                return _display(result, raw)
            return _display(_unavailable(original, target, "busy", meeting_id=meeting,
                                         vocab_version=version, terms=matches), raw)

        started = self._clock()
        flight_generation = flight.generation
        try:
            result = self._run(original, target, meeting, matches, context, version)
        except Exception as exc:  # containment: an API call must never 500
            logger.exception("[TRANSLATE] unexpected failure")
            result = _unavailable(original, target, "internal_error",
                                  meeting_id=meeting, vocab_version=version,
                                  terms=matches)
            result["reason"] = "internal_error: %s" % type(exc).__name__
        result["elapsed_ms"] = round((self._clock() - started) * 1000.0, 1)
        with self._lock:
            # Failures (timeout/busy/circuit_open/meeting_cap) are transient:
            # caching them would pin the same line to the failure until LRU
            # eviction, so retry must still reach _run().
            if (not result.get("translation_unavailable")
                    and flight_generation == self._cache_generation):
                self._cache[key] = dict(result)
                while len(self._cache) > self.cache_size:
                    self._cache.popitem(last=False)
            flight.result = dict(result)
            if self._inflight.get(key) is flight:
                self._inflight.pop(key, None)
            flight.event.set()
        return _display(result, raw)

    def peek_cached(self, text, lang, *, meeting_id: Optional[str] = None):
        """Return a cached successful translation without touching the LLM."""
        try:
            raw = str(text or "").strip()
            original = _clean_text(raw)
            if not original or len(original) > MAX_TEXT_CHARS or not self.enabled:
                return None
            target = canonical_lang(lang)
            meeting = str(meeting_id or vocab.active_meeting() or "").strip()[:MAX_MEETING_CHARS]
            terms = self._load_terms(meeting or None)
            version = _vocab_version(terms)
            key = _cache_key(original, target, version)
            with self._lock:
                hit = self._cache.get(key)
                if hit is None:
                    return None
                self._cache.move_to_end(key)
                result = dict(hit)
            result["cached"] = True
            result["elapsed_ms"] = 0.0
            return _display(result, raw)
        except Exception:
            return None

    def peek_cached_batch(self, texts, lang, *, meeting_id: Optional[str] = None):
        """Snapshot a whole batch from cache under one lock, or return None.

        Every unit is read through ``peek_cached`` (kept as the compatibility
        seam for tests and engine wrappers) while the engine lock is held, so
        the batch reflects one vocabulary generation and never mixes entries
        from different generations.
        """
        try:
            items = list(texts)
        except Exception:
            return None
        if not items:
            return []
        try:
            with self._lock:
                results = []
                versions = set()
                for text in items:
                    hit = self.peek_cached(text, lang, meeting_id=meeting_id)
                    if (not isinstance(hit, dict)
                            or hit.get("translation_unavailable")
                            or not str(hit.get("translation") or "").strip()):
                        return None
                    version = hit.get("vocab_version")
                    if version:
                        versions.add(str(version))
                    results.append(hit)
                if len(versions) > 1:
                    return None
                return results
        except Exception:
            return None

    def clear_cache(self) -> int:
        with self._lock:
            dropped = len(self._cache)
            self._cache.clear()
            self._cache_generation += 1
            return dropped

    def reset(self) -> None:
        """Test/ops hook: forget cache, breaker, counters and meeting caps."""
        with self._lock:
            self._cache.clear()
            self._cache_generation += 1
            flights = list(self._inflight.values())
            self._inflight.clear()
            self._hits = 0
            self._misses = 0
            self._requests = 0
            self._failures = 0
            self._opened_at = None
            self._open_count = 0
            self._last_error = ""
            self._capped_total = 0
            self._meetings.clear()
        for flight in flights:
            flight.event.set()

    def circuit_status(self) -> Dict[str, Any]:
        with self._lock:
            now = self._clock()
            if not self.enabled:
                state = "disabled"
            elif self._opened_at is None:
                state = "closed"
            elif now - self._opened_at < self.cooldown:
                state = "open"
            else:
                state = "probe"
            return {
                "state": state,
                "opened_at": self._opened_at,
                "open_for_s": (round(now - self._opened_at, 1)
                               if self._opened_at is not None else 0.0),
                "failures": self._failures,
                "threshold": self.failure_threshold,
                "cooldown_s": self.cooldown,
                "open_count": self._open_count,
                "last_error": self._last_error,
                "requests": self._requests,
                "timeout_s": self.timeout,
                "max_per_meeting": self.max_per_meeting,
                "capped_meetings": self._capped_total,
                "cache": {"entries": len(self._cache), "hits": self._hits,
                          "misses": self._misses},
            }

    # ─── internals ──────────────────────────────────────────────────
    def _load_terms(self, meeting: Optional[str]) -> List[Dict]:
        try:
            return list(self._vocab_terms(meeting) or [])
        except Exception:
            logger.exception("[TRANSLATE] vocabulary read failed; glossary skipped")
            return []

    def _admit(self, meeting: str) -> Optional[str]:
        """Check the breaker and the per-meeting sentence cap before a request."""
        with self._lock:
            now = self._clock()
            if (self._opened_at is not None
                    and now - self._opened_at < self.cooldown):
                return "circuit_open"
            bucket = self._meetings.get(meeting)
            if bucket is None:
                bucket = {"calls": 0, "capped": 0}
                self._meetings[meeting] = bucket
                while len(self._meetings) > MAX_MEETINGS_TRACKED:
                    self._meetings.popitem(last=False)
            if bucket["calls"] >= self.max_per_meeting:
                bucket["capped"] += 1
                self._capped_total += 1
                return "meeting_cap"
            bucket["calls"] += 1
            return None

    def _run(self, original: str, target: str, meeting: str,
             matches: List[Dict[str, str]], context: List[str],
             version: str) -> Dict[str, Any]:
        admitted = self._admit(meeting)
        if admitted:
            return _unavailable(original, target, admitted,
                                meeting_id=meeting, vocab_version=version,
                                terms=matches)
        if not self._semaphore.acquire(timeout=self.timeout):
            return _unavailable(original, target, "busy",
                                meeting_id=meeting, vocab_version=version,
                                terms=matches)
        try:
            translation, error = self._ask(original, target, context, matches)
            if error:
                self._record_failure(error)
                return _unavailable(original, target, error,
                                    meeting_id=meeting, vocab_version=version,
                                    terms=matches)
            enforced = all(_rendering_present(item["translation"], translation)
                           for item in matches)
            if matches and not enforced:
                retry, retry_error = self._ask(original, target, context, matches,
                                               strict=True)
                if not retry_error and retry:
                    translation = retry
                    enforced = all(_rendering_present(item["translation"], translation)
                                   for item in matches)
            self._record_success()
            return {
                "original": original,
                "translation": translation,
                "lang": target,
                "target_language": LANGUAGES[target],
                "terms": matches,
                "terms_enforced": enforced,
                "cached": False,
                "translation_unavailable": False,
                "reason": "" if enforced else "term_not_enforced",
                "elapsed_ms": 0.0,
                "vocab_version": version,
                "meeting_id": meeting,
            }
        finally:
            self._semaphore.release()

    def _ask(self, original: str, target: str, context: List[str],
             matches: List[Dict[str, str]], strict: bool = False):
        messages = _messages(original, target, context, matches, strict)
        with self._lock:
            self._requests += 1
        try:
            raw = self._llm(messages, self.timeout) if self._llm else self._http_llm(
                messages, self.timeout)
        except Exception as exc:
            reason = "timeout" if "timeout" in type(exc).__name__.lower() else (
                "llm_error: %s" % type(exc).__name__)
            return "", reason
        translation = _strip_model_output(raw)
        if not translation:
            return "", "empty_translation"
        return translation, ""

    def _record_failure(self, reason: str) -> None:
        with self._lock:
            self._failures += 1
            self._last_error = reason
            if self._failures >= self.failure_threshold:
                self._opened_at = self._clock()
                self._open_count += 1

    def _record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None

    def _http_llm(self, messages: List[Dict], timeout: float) -> str:
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": 512,
            "temperature": 0,
        }
        extra = thinking_off_extra_body()
        if extra:
            payload.update(extra)
        headers = {"Content-Type": "application/json"}
        key = (os.getenv("MAGPIE_API_KEY") or "").strip()
        if key:
            headers["Authorization"] = "Bearer " + key
        response = requests.post(self.base_url + "/chat/completions",
                                 json=payload, headers=headers, timeout=timeout)
        if response.status_code != 200:
            raise ValueError("HTTP %s" % response.status_code)
        data = response.json()
        return data["choices"][0]["message"]["content"]


_ENGINE: Optional[Translator] = None
_ENGINE_LOCK = threading.Lock()


def get_engine() -> Translator:
    global _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is None:
            _ENGINE = Translator()
        return _ENGINE


def set_engine(engine: Optional[Translator]) -> Optional[Translator]:
    """Replace the process singleton (tests and an operator hot-swap)."""
    global _ENGINE
    with _ENGINE_LOCK:
        _ENGINE = engine
    return _ENGINE
