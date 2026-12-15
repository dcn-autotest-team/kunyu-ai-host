"""GET /api/host/minutes?lang= 契约测试（#328 后半）。

覆盖：无 lang 逐字节不变、zh 原文、en/ja/ko 翻译、缓存命中、降级 200、
zh-Hans/zh-Hant 与非法 lang 的 400 + allowed、段落/单元上限截断、错误响应透传。

Run: python -m unittest tests.test_minutes_lang_routes -v
"""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host import translate
from host.minutes.store import connect, init_db
from server import host_routes
from server import minutes_lang_routes

MD = """# 会议纪要 2026-12-11 13:07

## 议程
1. 项目进展
2. 联调风险
3. 行动确认

## 结论（decision）
- 本次会议确认权限与审计接口在周三前完成联调。
- 会议决定 V2.3 字幕延迟目标定为 800 毫秒。

## 待办（action）
- 张伟负责在周三前完成权限与审计联调。
"""


class FakeEngine:
    """Deterministic stand-in for ``translate.Translator``."""

    concurrency = 2

    def __init__(self, fail=False, delay=0.0, fail_contains=None):
        self.calls = []
        self.fail = fail
        self.delay = delay
        self.fail_contains = fail_contains

    def translate(self, text, lang, *, meeting_id=None, context=None, final=True):
        self.calls.append(text)
        if self.delay:
            time.sleep(self.delay)
        if self.fail or (self.fail_contains and self.fail_contains in text):
            return {"original": text, "translation": "", "lang": lang,
                    "translation_unavailable": True, "cached": False,
                    "reason": "timeout"}
        return {"original": text, "translation": f"[{lang}] {text}", "lang": lang,
                "translation_unavailable": False, "cached": False,
                "reason": ""}


class CountingLLM:
    """LLM stub for the real Translator; counts calls and can stall."""

    def __init__(self, delay=0.0, exc=None):
        self.calls = 0
        self.delay = delay
        self.exc = exc

    def __call__(self, messages, timeout):
        self.calls += 1
        if self.exc:
            raise self.exc
        if self.delay:
            time.sleep(self.delay)
        return "Translated sentence."


class _MinutesLangCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="minutes-lang-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.db = root / "meetings.db"
        init_db(self.db)
        self._prev = {}
        for key, value in (
            ("MEETING_DB", str(self.db)),
            ("HOST_MINUTES_DIR", str(root / "minutes")),
            ("VOCAB_DIR", str(root / "vocab")),
        ):
            self._prev[key] = os.environ.get(key)
            os.environ[key] = value
            if key != "MEETING_DB":
                Path(value).mkdir(parents=True)
        self._prev_minutes_dir = host_routes.MINUTES_DIR
        host_routes.MINUTES_DIR = Path(os.environ["HOST_MINUTES_DIR"])
        self.addCleanup(self._restore)

    def _restore(self):
        host_routes.MINUTES_DIR = self._prev_minutes_dir
        for key, value in self._prev.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def seed(self, markdown=MD, md_name="lang.md", meeting_id="m1"):
        conn = connect(self.db)
        try:
            conn.execute(
                "INSERT INTO meetings (meeting_key, meeting_id, status, started_at, "
                "ended_at, updated_at) VALUES (?,?, 'closed', NULL, ?, ?)",
                ("k1", meeting_id, "2026-12-15T10:00:00+08:00",
                 "2026-12-15T10:00:00+08:00"))
            conn.execute(
                "INSERT INTO minutes_docs (meeting_key, md_name, markdown, generated_at) "
                "VALUES (?,?,?,?)",
                ("k1", md_name, markdown, "2026-12-15T10:00:00+08:00"))
        finally:
            conn.close()

    async def start(self, engine):
        app = web.Application()
        host_routes.setup_host_routes(app)
        minutes_lang_routes.setup_minutes_lang_routes(app, engine=engine)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def get(self, path):
        return await self.client.get(path)


class LanguageContractTest(_MinutesLangCase):
    async def test_no_lang_keeps_the_existing_markdown_response(self):
        self.seed()
        await self.start(FakeEngine())
        resp = await self.get("/api/host/minutes?file=lang.md")
        body = await resp.read()
        self.assertEqual(resp.status, 200)
        self.assertTrue(resp.content_type.startswith("text/markdown"))
        self.assertEqual(body, MD.encode("utf-8"))
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")

    async def test_zh_returns_the_original_and_never_translates(self):
        self.seed()
        engine = FakeEngine()
        await self.start(engine)
        plain = await (await self.get("/api/host/minutes?file=lang.md")).read()
        resp = await self.get("/api/host/minutes?file=lang.md&lang=zh")
        data = (await resp.json())["data"]
        self.assertEqual(resp.status, 200)
        self.assertEqual(data["lang"], "zh")
        self.assertFalse(data["translation_unavailable"])
        self.assertEqual(data["md"].encode("utf-8"), plain)
        self.assertEqual(engine.calls, [])

    async def test_chinese_scripts_are_unsupported_without_a_table(self):
        self.seed()
        engine = FakeEngine()
        await self.start(engine)
        for lang in ("zh-Hans", "zh-Hant", "zh-CN", "zh-TW"):
            resp = await self.get(f"/api/host/minutes?file=lang.md&lang={lang}")
            self.assertEqual(resp.status, 400)
            body = await resp.json()
            self.assertEqual(body["code"], "unsupported_lang")
            self.assertEqual(body["allowed"], ["en", "ja", "ko", "zh"])
        self.assertEqual(engine.calls, [])

    async def test_unknown_lang_is_400_and_never_translates(self):
        self.seed()
        engine = FakeEngine()
        await self.start(engine)
        resp = await self.get("/api/host/minutes?file=lang.md&lang=xx")
        self.assertEqual(resp.status, 400)
        body = await resp.json()
        self.assertEqual(body["code"], "unsupported_lang")
        self.assertEqual(body["allowed"], ["en", "ja", "ko", "zh"])
        self.assertEqual(engine.calls, [])

    async def test_error_responses_pass_through_unchanged(self):
        self.seed()
        await self.start(FakeEngine())
        plain = await self.get("/api/host/minutes?file=missing.md")
        plain_body = await plain.read()
        resp = await self.get("/api/host/minutes?file=missing.md&lang=en")
        self.assertEqual(resp.status, plain.status)
        self.assertEqual(await resp.read(), plain_body)


class TranslationTest(_MinutesLangCase):
    async def test_en_translates_markdown_lines_and_reports_fields(self):
        self.seed()
        engine = FakeEngine()
        await self.start(engine)
        resp = await self.get("/api/host/minutes?file=lang.md&lang=en")
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertEqual(data["lang"], "en")
        self.assertFalse(data["translation_unavailable"])
        self.assertGreaterEqual(data["translated"], 3)
        self.assertEqual(data["translated"], data["total"])
        self.assertFalse(data["truncated"])
        self.assertEqual(data["file"], "lang.md")
        self.assertEqual(data["meeting_id"], "")
        translated_lines = [line for line in data["md"].split("\n") if "[en]" in line]
        self.assertGreaterEqual(len(translated_lines), 3)
        self.assertIn("## [en] 议程", data["md"])
        self.assertIn("- [en] 张伟负责在周三前完成权限与审计联调。", data["md"])
        self.assertNotIn("## 议程", data["md"])
        self.assertEqual(len(engine.calls), data["total"])

        latest = await self.get("/api/host/minutes?lang=en")
        latest_data = (await latest.json())["data"]
        self.assertEqual(latest_data["meeting_id"], "m1")
        self.assertEqual(latest_data["generated_at"], "2026-12-15T10:00:00+08:00")
        self.assertEqual(latest_data["md"], data["md"])

    async def test_ja_and_ko_reuse_the_same_engine_contract(self):
        self.seed()
        engine = FakeEngine()
        await self.start(engine)
        for lang in ("ja", "ko"):
            engine.calls.clear()
            resp = await self.get(f"/api/host/minutes?file=lang.md&lang={lang}")
            data = (await resp.json())["data"]
            self.assertEqual(data["lang"], lang)
            self.assertFalse(data["translation_unavailable"])
            self.assertIn(f"[{lang}]", data["md"])
            self.assertGreater(len(engine.calls), 0)

    async def test_cache_hit_is_much_faster_than_a_miss(self):
        self.seed()
        llm = CountingLLM(delay=0.03)
        engine = translate.Translator(
            llm=llm, timeout=3.0, concurrency=2, max_per_meeting=200,
            failure_threshold=3, cache_size=1000)
        await self.start(engine)
        start = time.perf_counter()
        first = await self.get("/api/host/minutes?file=lang.md&lang=en")
        first_wall = time.perf_counter() - start
        first_data = (await first.json())["data"]
        self.assertGreater(llm.calls, 0)
        self.assertEqual(first_data["cached"], 0)

        start = time.perf_counter()
        second = await self.get("/api/host/minutes?file=lang.md&lang=en")
        second_wall = time.perf_counter() - start
        second_data = (await second.json())["data"]
        self.assertGreater(second_data["cached"], 0)
        self.assertEqual(second_data["md"], first_data["md"])
        self.assertLess(second_wall, first_wall / 2)
        self.assertLess(second_data["elapsed_ms"], first_data["elapsed_ms"])

    async def test_unreachable_engine_is_200_with_original_and_logged_reason(self):
        self.seed()
        llm = CountingLLM(exc=TimeoutError("connect timeout"))
        engine = translate.Translator(
            llm=llm, timeout=3.0, concurrency=2, max_per_meeting=200,
            failure_threshold=3, cache_size=1000)
        await self.start(engine)
        with self.assertLogs("utils.logger", level="WARNING") as logs:
            resp = await self.get("/api/host/minutes?file=lang.md&lang=en")
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertTrue(data["translation_unavailable"])
        self.assertEqual(data["translated"], 0)
        self.assertEqual(data["md"], MD)
        self.assertNotIn("reason", data)
        self.assertTrue(any("首位原因=timeout" in line for line in logs.output))

    async def test_paragraph_cap_truncates_and_keeps_the_rest_as_source(self):
        self.seed()
        engine = FakeEngine()
        await self.start(engine)
        with mock.patch.object(minutes_lang_routes, "MAX_PARAGRAPHS", 2):
            resp = await self.get("/api/host/minutes?file=lang.md&lang=en")
        data = (await resp.json())["data"]
        self.assertTrue(data["truncated"])
        self.assertLess(data["translated"], data["total"])
        self.assertIn("## [en] 议程", data["md"])
        self.assertIn("## 结论（decision）", data["md"])
        self.assertIn("- 张伟负责在周三前完成权限与审计联调。", data["md"])
        self.assertNotIn("[en] 张伟", data["md"])

    async def test_partial_failure_keeps_failed_lines_as_source(self):
        self.seed()
        engine = FakeEngine(fail_contains="张伟")
        await self.start(engine)
        resp = await self.get("/api/host/minutes?file=lang.md&lang=en")
        data = (await resp.json())["data"]
        self.assertFalse(data["translation_unavailable"])
        self.assertLess(data["translated"], data["total"])
        self.assertFalse(data["truncated"])
        self.assertIn("- 张伟负责在周三前完成权限与审计联调。", data["md"])
        self.assertIn("## [en] 议程", data["md"])
        self.assertIn("- [en] 本次会议确认权限与审计接口在周三前完成联调。", data["md"])

    async def test_partial_long_line_counts_only_chunks_in_displayed_translations(self):
        long_line = "甲" * translate.MAX_TEXT_CHARS + "张伟。"
        for prefix, displayed in (("", ""), ("# 标题\n", "# [en] 标题\n")):
            with self.subTest(prefix=prefix):
                data = await minutes_lang_routes._translate_markdown(
                    prefix + long_line, "en", "m1", FakeEngine(fail_contains="张伟"))
                self.assertEqual(data["md"], displayed + long_line)
                self.assertEqual(data["attempted"], 3 if prefix else 2)
                self.assertEqual(data["translated"], 1 if prefix else 0)
                self.assertEqual(data["translation_unavailable"], not prefix)

    async def test_unit_cap_never_replaces_a_line_with_only_its_first_chunk(self):
        body = "很长。" * 410 + "应保留这段结尾"
        self.seed("# 标题\n- " + body)
        engine = FakeEngine()
        await self.start(engine)
        with mock.patch.object(minutes_lang_routes, "MAX_UNITS", 2):
            resp = await self.get("/api/host/minutes?file=lang.md&lang=en")
        data = (await resp.json())["data"]
        self.assertTrue(data["truncated"])
        self.assertEqual(engine.calls, ["标题"])
        self.assertEqual(data["md"], "# [en] 标题\n- " + body)

    async def test_locked_terms_use_this_meeting_and_never_export_a_bad_retry(self):
        terms = [{"term": "品牌" + str(i), "translations": {"en": f"Brand{i}"}} for i in range(5)]
        line = "、".join(term["term"] for term in terms)
        self.seed("# 大会\n- " + line)
        names = " ".join(term["translations"]["en"] for term in terms)
        engine = translate.Translator(
            llm=lambda messages, timeout: names,
            vocab_terms=lambda meeting: terms if meeting == "m1" else [])
        await self.start(engine)
        path = "/api/host/minutes?file=lang.md&meeting_id=m1&lang=en"
        data = (await (await self.get(path)).json())["data"]
        self.assertIn("- " + names, data["md"])
        self.assertEqual(data["translated"], data["total"])
        # 切换术语表内容让缓存失效，模拟模型在严格重试后仍只给出旧译法。
        terms[0]["translations"]["en"] = "CorrectedBrand"
        data = (await (await self.get(path)).json())["data"]
        self.assertIn("- " + line, data["md"])
        self.assertNotIn("- " + names, data["md"])
        self.assertLess(data["translated"], data["total"])

    async def test_unit_cap_truncates_even_inside_the_paragraph_budget(self):
        self.seed()
        engine = FakeEngine()
        await self.start(engine)
        with mock.patch.object(minutes_lang_routes, "MAX_UNITS", 2):
            resp = await self.get("/api/host/minutes?file=lang.md&lang=en")
        data = (await resp.json())["data"]
        self.assertTrue(data["truncated"])
        self.assertEqual(data["translated"], 2)
        self.assertIn("## [en] 议程", data["md"])
        self.assertIn("1. 项目进展", data["md"])


class SplitTest(unittest.TestCase):
    def test_prefixes_are_kept_and_tables_and_code_are_not_translated(self):
        md = ("# 标题\n\n- 第一条\n\n| a | b |\n\n```\ncode\n```\n\n最后一段")
        units, paragraphs = minutes_lang_routes._split_units(md)
        self.assertEqual([u.body for u in units],
                         ["标题", "第一条", "最后一段"])
        self.assertEqual([u.prefix for u in units], ["# ", "- ", ""])
        self.assertEqual(paragraphs, 3)

    def test_oversize_line_body_is_cut_at_sentence_boundaries(self):
        body = "第一句。" * 500  # 2000 chars
        chunks = minutes_lang_routes._chunks(body)
        self.assertTrue(all(len(chunk) <= translate.MAX_TEXT_CHARS for chunk in chunks))
        self.assertEqual("".join(chunks), body)
        self.assertGreater(len(chunks), 1)

    def test_long_line_chunks_are_rejoined_into_one_line(self):
        body = "甲。乙。" * 400
        md = f"- {body}"
        units, _ = minutes_lang_routes._split_units(md)
        results = [{"translation": "x", "translation_unavailable": False}
                   for _ in units]
        out, translated = minutes_lang_routes._apply(md, units, results, "en")
        self.assertEqual(translated, len(units))
        self.assertEqual(out, "- " + " ".join(["x"] * len(units)))
        self.assertTrue(out.startswith("- x"))
        self.assertEqual(out.count("\n"), 0)


if __name__ == "__main__":
    unittest.main()
