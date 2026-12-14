"""#254 有 brief 时「资料讲了什么」这类概览提问不能一律拒答。

复现：kb 有 brief（brief_ready=true）但检索无关键词命中（泛问句）→
answer_with_kb 直接走 no_evidence 拒答。改后：概览类提问用 brief 兜底，
引用标「资料简报」；没有 brief / 不是概览类提问时仍保持拒答边界。
"""
import sys
import types
import unittest
from unittest import mock

from host.kb.answer import _is_overview_question, answer_with_kb
from host.kb.base import Evidence

BRIEF = """# 会议资料简报

## 项目评审材料
- 项目评审时间：2026-12-28 上午 9:30，评审会由张工主持。
- 联调验收定在周三下午三点，负责人是张工。
- 上线窗口不变，风险项共三份。
"""


class _Provider:
    """Brief-only provider: retrieve() never matches overview questions."""

    name = "local"

    def __init__(self, brief=BRIEF, status=None, hits=()):
        self._brief = brief
        self._status = status or {}
        self._hits = list(hits)

    def queue_build(self, *args, **kwargs):        # _build_status only asks capable providers
        return {}

    def status(self, meeting_id):
        base = {"ready": bool(self._brief), "building": False,
                "brief_ready": bool(self._brief), "chunk_count": 1, "docs": ["a.md"]}
        base.update(self._status)
        return base

    def retrieve(self, meeting_id, query, top_k=0, max_chars=0):
        return list(self._hits)

    def brief(self, meeting_id):
        return self._brief


class _FakeLLM:
    """Stand-in for ``from openai import OpenAI`` inside answer_with_kb."""

    def __init__(self, text):
        self._text = text
        self.calls = 0
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls += 1
        message = types.SimpleNamespace(content=self._text)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])


class OverviewIntentTest(unittest.TestCase):
    def test_overview_questions_are_recognised(self):
        for question in ("这份资料主要讲什么？", "帮我总结一下资料内容", "资料里有哪些要点？",
                         "资料讲了什么", "讲一下资料概要", "这份材料都说了啥",
                         "有哪些重点", "整体介绍一下这份资料"):
            with self.subTest(question=question):
                self.assertTrue(_is_overview_question(question))

    def test_specific_questions_are_not_overview(self):
        for question in ("项目评审时间是什么时候？", "联调验收负责人是谁？",
                         "合同金额是多少？", "风险项有几份？", "上线窗口是哪天"):
            with self.subTest(question=question):
                self.assertFalse(_is_overview_question(question))


class BriefFallbackTest(unittest.TestCase):
    def _answer(self, question, provider=None, llm_text="", llm=True):
        provider = provider or _Provider()
        fake = _FakeLLM(llm_text)
        module = types.ModuleType("openai")
        module.OpenAI = lambda **kwargs: fake
        with mock.patch.dict(sys.modules, {"openai": module}):
            result = answer_with_kb(provider, "m1", question, llm=llm)
        return result, fake

    def test_overview_question_answers_from_brief_with_citation(self):
        # 改前：refused=True，text「资料里没有提到，我先记下来，会后确认。」
        result, _fake = self._answer("这份资料主要讲什么？", llm=False)
        self.assertFalse(result.refused, result)
        self.assertEqual(result.citations[0]["title"], "会议资料简报")
        self.assertFalse(any("资料里没有提到" in result.text for _ in [0]))
        self.assertIn("评审", result.text)

    def test_llm_overview_answer_is_grounded_in_the_brief(self):
        result, fake = self._answer("资料里有哪些要点？",
                                    llm_text="资料里讲到项目评审在 2026-12-28 上午 9:30 [资料1]。")
        self.assertFalse(result.refused)
        self.assertEqual(fake.calls, 1)
        self.assertEqual(result.citations[0]["section"], "资料概览")
        self.assertIn("2026-12-28", result.text)

    def test_untagged_overview_answer_is_cited_to_the_brief(self):
        result, _fake = self._answer("帮我总结一下资料内容",
                                     llm_text="资料讲了项目评审、联调验收和上线窗口三件事。")
        self.assertFalse(result.refused, result)
        self.assertEqual(len(result.citations), 1)
        self.assertEqual(result.citations[0]["chunk_id"], "brief")

    def test_fabricated_number_still_refused(self):
        result, _fake = self._answer("这份资料主要讲什么？",
                                     llm_text="评审时间改到 2026-12-31 上午 9:30 [资料1]。")
        self.assertTrue(result.refused)
        self.assertEqual(result.error, "unsupported_number")

    def test_no_brief_keeps_the_refusal_boundary(self):
        result, fake = self._answer("这份资料主要讲什么？", provider=_Provider(brief=""))
        self.assertTrue(result.refused)
        self.assertEqual(fake.calls, 0)
        self.assertEqual(result.citations, [])

    def test_specific_question_without_hits_is_still_refused(self):
        result, fake = self._answer("合同金额是多少？")
        self.assertTrue(result.refused, result)
        self.assertEqual(fake.calls, 0)
        self.assertEqual(result.error, "no_evidence")

    def test_not_indexed_message_differs_from_missing_information(self):
        provider = _Provider(brief="", status={"ready": False, "chunk_count": 0})
        result, _fake = self._answer("项目评审时间是什么时候？", provider=provider)
        self.assertTrue(result.refused)
        self.assertEqual(result.error, "index_not_built")
        self.assertIn("索引", result.text)
        self.assertNotIn("资料里没有提到", result.text)

    def test_brief_fallback_also_covers_specific_question_without_hits_is_not_used(self):
        # 反例保护：简报兜底只服务概览类意图，具体问题仍按证据判定，不拿简报糊弄。
        provider = _Provider(status={"ready": True})
        result, fake = self._answer("合同金额是多少？", provider=provider)
        self.assertTrue(result.refused)
        self.assertEqual(fake.calls, 0)

    def test_evidence_hits_keep_the_normal_path(self):
        hit = Evidence(chunk_id="c-000", title="a.md", section="第1页",
                       text="项目评审时间：2026-12-28 上午 9:30。", score=2.0)
        provider = _Provider(hits=[hit])
        result, fake = self._answer("项目评审时间是什么时候？",
                                    provider=provider,
                                    llm_text="项目评审在 2026-12-28 上午 9:30 [资料1]。")
        self.assertFalse(result.refused)
        self.assertEqual(result.citations[0]["chunk_id"], "c-000")
        self.assertEqual(result.citations[0]["section"], "第1页")

    def test_build_in_progress_keeps_its_own_message(self):
        provider = _Provider(brief="", status={"building": True})
        result, _fake = self._answer("这份资料主要讲什么？", provider=provider)
        self.assertTrue(result.refused)
        self.assertEqual(result.error, "build_in_progress")
        self.assertIn("解析", result.text)


if __name__ == "__main__":
    unittest.main()
