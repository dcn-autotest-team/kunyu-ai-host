"""编导台「查资料」的相关度门槛（#171）。

/api/show/materials 的检索与摘句完全委托给 host.kb.relevance.retrieve_evidence 与
server.show_materials._spoken_excerpt；这里用同一份最小资料把 issue 里的五个问题
钉住：资料里没有的必须不命中，命中时必须摘到回应问题字段的那一句。

运行：PYTHONPATH=. python -m unittest tests.test_show_materials_relevance
"""
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from host import vocab
from host.kb.local_pack import LocalPackProvider, invalidate_query_cache
from host.kb.relevance import retrieve_evidence
from server.show_materials import _spoken_excerpt

DOC = """# 会议资料
生态大会（2026-12-05，北京·国家会议中心）。
本次会议在 3 号会议室举行，参会人员现场登记。
联调验收定在周三下午三点。
张伟负责权限与审计，李娜负责验收记录。
"""
NOT_IN_PACK = (
    "会议室 WiFi 密码是多少？",
    "今天北京的天气怎么样？",
    "请背一首李白的诗",
    "公司股票代码是什么？",
)


class DirectorRelevanceGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="show-relevance-")
        root = pathlib.Path(cls.tmp.name)
        cls.provider = LocalPackProvider(root=root, enable_brief=False,
                                         db_path=root / "meetings.db")
        src = root / "pack.md"
        src.write_text(DOC, encoding="utf-8")
        cls.provider.build("m1", [str(src)])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_questions_not_in_pack_return_nothing(self):
        for question in NOT_IN_PACK:
            with self.subTest(question=question):
                self.assertEqual(retrieve_evidence(self.provider, "m1", question), [])

    def test_owner_question_excerpts_the_owner_sentence(self):
        hits = retrieve_evidence(self.provider, "m1", "联调验收谁负责？")
        self.assertTrue(hits)
        excerpt = _spoken_excerpt("联调验收谁负责？", hits[0].text)
        self.assertIn("负责", excerpt)
        self.assertNotIn("下午三点", excerpt)

    def test_time_question_excerpts_the_time_sentence(self):
        hits = retrieve_evidence(self.provider, "m1", "联调验收定在哪一天？")
        self.assertTrue(hits)
        self.assertIn("周三", _spoken_excerpt("联调验收定在哪一天？", hits[0].text))


KB_NATURAL_DOC = """# 联调验收安排

- 联调验收时间：周三下午三点，地点为 150 测试环境。
- 项目负责人：张伟，负责权限与审计模块；李娜负责验收记录。
- 若周三未完成，顺延至周四上午十点。
- 本期交付范围包括 AI 会议主持、会议纪要、知识库问答。
"""
NATURAL_QUESTIONS = (
    "联调验收定在什么时候？",
    "小泰，请问联调验收定在什么时候？",
    "联调验收由谁负责？",
    "那联调验收由谁负责？",
    "小泰，那联调验收由谁负责？",
    "本期交付范围包括哪些？",
    "联调验收在哪个环境？",
)
OUTSIDE_QUESTIONS = (
    "量子计算机原理是什么？",
    "明年差旅预算是多少？",
    "联调验收需要准备什么材料？",
    "项目负责人电话是多少？",
)


class KbNaturalPhrasingGateTest(unittest.TestCase):
    """#938: 自然问法（前导「那」/「小泰」、疑问词、地点字段）不应误拒。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="show-relevance-kb-")
        root = pathlib.Path(cls.tmp.name)
        cls.provider = LocalPackProvider(root=root, enable_brief=False,
                                         db_path=root / "meetings.db")
        src = root / "kb_lianTiao.md"
        src.write_text(KB_NATURAL_DOC, encoding="utf-8")
        cls.provider.build("m1", [str(src)])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_natural_phrasings_hit_the_section(self):
        for question in NATURAL_QUESTIONS:
            with self.subTest(question=question):
                self.assertTrue(retrieve_evidence(self.provider, "m1", question), question)

    def test_questions_outside_the_pack_stay_rejected(self):
        for question in OUTSIDE_QUESTIONS:
            with self.subTest(question=question):
                self.assertEqual(retrieve_evidence(self.provider, "m1", question), [], question)


GLOSSARY_DOC = """# 客户
鲲泰是本项目的最终客户，负责年度维保验收。
"""


class MaterialGlossaryAliasTest(unittest.TestCase):
    """#419: /api/show/materials must expand the glossary before the excerpt filter.

    The evidence gate is shared with the ask path (#416); this module pins the
    material path itself: variant question -> the same hit and a spoken excerpt,
    empty glossary -> the pre-#324 behaviour byte for byte.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="show-materials-vocab-")
        root = pathlib.Path(self.tmp.name)
        self.provider = LocalPackProvider(root=root, enable_brief=False,
                                          db_path=root / "meetings.db")
        src = root / "client.md"
        src.write_text(GLOSSARY_DOC, encoding="utf-8")
        self.assertTrue(self.provider.build("client", [str(src)])["ready"])
        self.vocab_patch = mock.patch.object(vocab, "VOCAB_DIR", root / "vocab")
        self.vocab_patch.start()
        invalidate_query_cache(None)

    def tearDown(self):
        invalidate_query_cache(None)
        self.vocab_patch.stop()
        self.tmp.cleanup()

    def test_variant_hits_and_excerpts_the_canonical_material(self):
        variant = "昆泰是谁"
        self.assertEqual(retrieve_evidence(self.provider, "client", variant), [])
        self.assertEqual(_spoken_excerpt(variant, GLOSSARY_DOC), "")

        vocab.save_meeting("client", [{"term": "鲲泰", "synonyms": ["昆泰"]}])
        invalidate_query_cache("client")
        aliases = vocab.aliases("client")
        hits = retrieve_evidence(self.provider, "client", variant, aliases=aliases)
        self.assertTrue(hits)
        self.assertIn("鲲泰", hits[0].text)
        excerpt = _spoken_excerpt(variant, hits[0].text, aliases)
        self.assertIn("鲲泰是本项目的最终客户", excerpt)

    def test_empty_glossary_keeps_the_canonical_query_unchanged(self):
        canonical = "鲲泰是谁？"
        before = retrieve_evidence(self.provider, "client", canonical)
        before_excerpt = _spoken_excerpt(canonical, before[0].text) if before else ""
        self.assertTrue(before)

        vocab.save_meeting("client", [{"term": "鲲泰", "synonyms": ["昆泰"]}])
        invalidate_query_cache("client")
        aliases = vocab.aliases("client")
        after = retrieve_evidence(self.provider, "client", canonical, aliases=aliases)
        self.assertEqual(after, before)
        after_excerpt = _spoken_excerpt(canonical, after[0].text, aliases)
        self.assertEqual(after_excerpt, before_excerpt)

    def test_unrelated_question_does_not_hitch_a_ride_on_the_alias(self):
        vocab.save_meeting("client", [{"term": "鲲泰", "synonyms": ["昆泰"]}])
        invalidate_query_cache("client")
        aliases = vocab.aliases("client")
        self.assertEqual(
            retrieve_evidence(self.provider, "client", "预算总额是多少", aliases=aliases), [])


if __name__ == "__main__":
    unittest.main()
