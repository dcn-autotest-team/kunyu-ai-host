"""会后双语纪要：GET /api/host/minutes?lang= (#328 后半).

契约（协调方 2026-12-15 定稿，本模块只做这些）：

* **不传 `lang`**：请求原样交给现有 `server.host_routes.minutes`，响应对象
  不经手，正文与修前逐字节一致；
* **`lang=zh`**：返回原文，`data.lang="zh"`、`translation_unavailable=false`，
  不发起任何翻译；
* **`lang=en` / `ja` / `ko`**：复用 ``host/translate.py`` 的增量翻译引擎
  （只翻 final、单次 3s 超时、并发 2、200 句/场、3 次失败熔断），按行翻译
  纪要 Markdown 后返回 ``data.md``；
* **`lang=zh-Hans` / `zh-Hant`**：仓库没有可信的简繁映射数据表，字形转换
  **不允许**由 LLM 冒充，直接 400 ``unsupported_lang`` 并带 ``allowed``；
* 其它值同样 400 ``unsupported_lang``；翻译不可用/超时一律 200 + 原文 +
  ``translation_unavailable=true``，失败原因只写日志、不写响应。

实现落点：本模块只追加一个**最内层**中间件（在统一鉴权之后），拦截
``/api/host/minutes`` 上带 ``lang`` 的 GET，先调用现有 handler 取到与无参请求
完全相同的正文/来源头，再翻译并包成 JSON；因此不复制 file/meeting_id/default/
磁盘回退等解析逻辑，也不改 ``server/host_routes.py``。无 ``lang`` 时中间件直接
``return await handler(request)``，响应对象原样放行。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from aiohttp import web

from host import translate
from utils.logger import logger

MINUTES_PATH = "/api/host/minutes"

# 语言契约：只有这四个值可用；zh 就是原文。zh-Hans/zh-Hant 及 zh-CN/zh-TW
# 之类的别名在没有字表前都属于 unsupported_lang。
ALLOWED_LANGS = ("en", "ja", "ko", "zh")
_TRANSLATE_LANGS = ("en", "ja", "ko")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


# 换算口径（写进 docs/MINUTES-LANG.md）：字幕的“200 句/场”按中文纪要每段
# 约 4 句折算成 50 段；单行正文（或 >1200 字时按句切开的块）是调用单元，
# 每次调用沿用 3s 超时 / 并发 2 / 3 次失败熔断。最坏墙钟 200×3s÷2 = 300s，
# 与字幕一致。
MAX_PARAGRAPHS = _env_int("MINUTES_TRANSLATE_MAX_PARAGRAPHS", 50)
MAX_UNITS = _env_int("MINUTES_TRANSLATE_MAX_UNITS", 200)

_HEADING = re.compile(r"^\s*#{1,6}\s+")
_LINE = re.compile(r"^(\s*(?:(?:#{1,6}|>|[-*+]|\d{1,3}\.)\s+)?)(.*)$")
_BLANK_BODY = re.compile(r"[\W_]+$")

ENGINE = web.AppKey("minutes_lang_engine", translate.Translator)

# 一次只跑一个纪要翻译任务：内层线程池大小 = 引擎并发数，避免引擎信号量
# 排队超过 3s 被记成 busy。并发请求在单线程任务池里排队，不占默认执行器。
_JOB_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="minutes-lang-job")
_ENGINE_LOCK = threading.Lock()
_DEFAULT_ENGINE = None


def _default_engine() -> translate.Translator:
    global _DEFAULT_ENGINE
    with _ENGINE_LOCK:
        if _DEFAULT_ENGINE is None:
            _DEFAULT_ENGINE = translate.Translator(max_per_meeting=MAX_UNITS)
        return _DEFAULT_ENGINE


def _engine(request) -> translate.Translator:
    return request.app.get(ENGINE) or _default_engine()


class UnsupportedLang(ValueError):
    """Requested ``lang`` is outside the minutes contract."""


def resolve_lang(raw) -> str:
    """``zh`` stays literal; en/ja/ko are canonical; everything else is 400."""
    value = str(raw or "").strip().replace("_", "-").lower()
    if value == "zh":
        return "zh"
    if value in _TRANSLATE_LANGS:
        return value
    raise UnsupportedLang(
        "lang 只支持 %s；zh-Hans/zh-Hant 需先落地可信简繁字表"
        % "/".join(ALLOWED_LANGS))


def _unsupported(message) -> web.Response:
    return web.json_response(
        {"code": "unsupported_lang", "message": str(message),
         "allowed": list(ALLOWED_LANGS)},
        status=400, headers={"Cache-Control": "no-store"})


# ─── Markdown 切分与翻译 ────────────────────────────────────────────

class _Unit:
    __slots__ = ("line", "prefix", "body", "paragraph", "order", "context")

    def __init__(self, line, prefix, body, paragraph, order, context):
        self.line = line
        self.prefix = prefix
        self.body = body
        self.paragraph = paragraph
        self.order = order
        self.context = context


def _chunks(text: str, limit: int = translate.MAX_TEXT_CHARS):
    """Split one long line body at sentence punctuation; never exceed the cap."""
    if len(text) <= limit:
        return [text]
    parts = re.split(r"(?<=[。！？；!?;])", text)
    out, current = [], ""
    for part in parts:
        while len(part) > limit:
            if current:
                out.append(current)
                current = ""
            out.append(part[:limit])
            part = part[limit:]
        if len(current) + len(part) > limit:
            if current:
                out.append(current)
            current = part
        else:
            current += part
    if current:
        out.append(current)
    return [chunk for chunk in out if chunk.strip()]


def _split_units(markdown: str):
    """Return ``(units, paragraph_count)``; prefixes stay out of translation.

    A paragraph is a run of non-empty lines; every heading starts a new one.
    Table rows, HTML lines and fenced code are skipped (kept as-is). Lines that
    carry no word characters ("-", "---") are not translation units either.
    """
    lines = str(markdown or "").split("\n")
    units, paragraph, in_paragraph, fenced = [], 0, False, False
    previous = []
    for idx, raw in enumerate(lines):
        stripped = raw.strip()
        if stripped.startswith("```"):
            fenced = not fenced
            in_paragraph = False
            continue
        if fenced:
            continue
        if not stripped:
            in_paragraph = False
            continue
        if stripped.startswith(("|", "<")):
            in_paragraph = True
            continue
        if _HEADING.match(raw) or not in_paragraph:
            paragraph += 1
            in_paragraph = True
        match = _LINE.match(raw)
        prefix, body = match.group(1), match.group(2).rstrip()
        if _BLANK_BODY.fullmatch(body):
            continue
        for chunk in _chunks(body):
            units.append(_Unit(idx, prefix, chunk, paragraph, len(units),
                               tuple(previous[-translate.MAX_CONTEXT_LINES:])))
        previous.append(body)
    return units, paragraph


def _prepare_result(result):
    """Hide glossary non-compliance from exports (cached and fresh alike)."""
    if result.get("terms") and result.get("terms_enforced") is False:
        return {**result, "translation": "", "translation_unavailable": True,
                "reason": "term_not_enforced"}
    return result


def _translate_one(engine, unit, lang, meeting_id):
    try:
        result = engine.translate(
            unit.body, lang, meeting_id=meeting_id or None,
            context=list(unit.context), final=True)
        # 引擎严格重试仍未命中指定译法时，不把不合规译文交给导出。
        return _prepare_result(result)
    except Exception as exc:  # containment: a minutes GET must never 500
        return {"original": unit.body, "translation": "", "lang": lang,
                "translation_unavailable": True, "cached": False,
                "reason": "exception: %s" % type(exc).__name__}


def _run_batch(engine, units, lang, meeting_id):
    workers = max(1, int(getattr(engine, "concurrency", 2) or 1))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_translate_one, engine, unit, lang, meeting_id)
                   for unit in units]
        return [future.result() for future in futures]


def _join_translations(parts, lang):
    separator = "" if lang in ("ja", "ko") else " "
    return separator.join(
        re.sub(r"\s+", " ", str(part or "")).strip() for part in parts if part)


def _apply(markdown, units, results, lang):
    """Return the rendered Markdown and count only chunks in fully replaced lines."""
    translated = 0
    lines = str(markdown or "").split("\n")
    by_line = {}
    for unit, result in zip(units, results):
        by_line.setdefault(unit.line, []).append((unit, result))
    for line_index, pairs in by_line.items():
        if not all(not result.get("translation_unavailable") and str(result.get("translation") or "").strip()
                   for _, result in pairs):
            continue
        text = _join_translations([result["translation"] for _, result in pairs], lang)
        if text:
            lines[line_index] = pairs[0][0].prefix + text
            translated += len(pairs)
    return "\n".join(lines), translated


def _allowed_units(markdown):
    units, paragraphs = _split_units(markdown)
    allowed = [unit for unit in units
               if unit.paragraph <= MAX_PARAGRAPHS and unit.order < MAX_UNITS]
    # 单元上限可能切在长行中间。不能用前半句的译文替换整行、丢掉后半句。
    if len(allowed) < len(units):
        cutoff_line = units[len(allowed)].line
        while allowed and allowed[-1].line == cutoff_line:
            allowed.pop()
    return units, allowed, paragraphs


def _report_from_results(markdown, units, allowed, paragraphs, results, lang,
                         meeting_id, started=None):
    """Build the minutes translation report and log failures (shared path)."""
    if started is None:
        started = time.perf_counter()
    results = [_prepare_result(result) for result in results]
    md, translated = _apply(markdown, allowed, results, lang) if results else (markdown, 0)
    cached = sum(1 for result in results if result.get("cached"))
    failures = len(results) - translated
    if failures:
        reason = next((str(result.get("reason") or "") for result in results
                       if result.get("translation_unavailable")), "")
        logger.warning(
            "[MINUTES-LANG] %d/%d 段翻译失败（lang=%s meeting=%s 首位原因=%s）",
            failures, len(results), lang, meeting_id or "-", reason or "unknown")
    return {
        "md": md,
        "translated": translated,
        "total": len(units),
        "attempted": len(results),
        "truncated": len(allowed) < len(units),
        "translation_unavailable": bool(units) and translated == 0,
        "cached": cached,
        "paragraphs": paragraphs,
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 1),
    }


async def _translate_markdown(markdown, lang, meeting_id, engine):
    """Return the translation report; never raises for model failures."""
    units, allowed, paragraphs = _allowed_units(markdown)
    started = time.perf_counter()
    results = []
    if allowed and lang in _TRANSLATE_LANGS:
        loop = asyncio.get_running_loop()
        future = _JOB_POOL.submit(_run_batch, engine, allowed, lang, meeting_id)
        results = await asyncio.wrap_future(future)
    return _report_from_results(
        markdown, units, allowed, paragraphs, results, lang, meeting_id, started)


# ─── HTTP ────────────────────────────────────────────────────────────

async def _minutes_with_lang(request, handler):
    raw = request.query.get("lang", "")
    try:
        lang = resolve_lang(raw)
    except UnsupportedLang as exc:
        return _unsupported(exc)

    response = await handler(request)
    if response.status != 200 or not isinstance(response, web.Response) \
            or response.body is None:
        return response

    markdown = response.body.decode(response.charset or "utf-8")
    file_name = str(request.query.get("file") or "").strip()
    meeting_id = str(request.query.get("meeting_id") or "").strip()
    if meeting_id in ("", "default"):
        meeting_id = str(response.headers.get("X-Minutes-Meeting-Id") or "").strip()
        if meeting_id == "default":
            meeting_id = ""

    data = {
        "md": markdown,
        "lang": lang,
        "translation_unavailable": False,
        "file": response.headers.get("X-Minutes-File") or file_name,
        "meeting_id": meeting_id,
        "generated_at": response.headers.get("X-Minutes-Generated-At") or "",
        "translated": 0,
        "total": 0,
        "truncated": False,
        "cached": 0,
        "elapsed_ms": 0.0,
    }
    if lang in _TRANSLATE_LANGS:
        report = await _translate_markdown(
            markdown, lang, meeting_id or None, _engine(request))
        data.update(report)
    return web.Response(
        text=json.dumps({"code": 0, "data": data}, ensure_ascii=False),
        content_type="application/json",
        headers={"Cache-Control": "no-store"})


@web.middleware
async def minutes_lang_middleware(request, handler):
    if request.path != MINUTES_PATH or "lang" not in request.query:
        return await handler(request)
    return await _minutes_with_lang(request, handler)


def setup_minutes_lang_routes(app, engine=None):
    """Append the innermost middleware; register nothing and touch no route."""
    if engine is not None:
        app[ENGINE] = engine
    app.middlewares.append(minutes_lang_middleware)
    return app
