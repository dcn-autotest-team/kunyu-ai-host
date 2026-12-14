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

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from host.kb.local_pack import LocalPackProvider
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


if __name__ == "__main__":
    unittest.main()
