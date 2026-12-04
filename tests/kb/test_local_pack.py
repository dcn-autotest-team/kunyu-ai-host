"""Unit tests for the lightweight local meeting pack.

Run from repo root:
    PYTHONPATH=. .venv/Scripts/python.exe -m unittest discover -s tests/kb -v
or with the LiveTalking venv used by the 8010 service.
"""
import tempfile
import unittest
from pathlib import Path

from host.kb.answer import _auto_cite_by_numbers, _numbers, _verify_numbers
from host.kb.base import Evidence, validate_meeting_id
from host.kb.local_pack import LocalPackProvider, tokens


class AutoCiteTest(unittest.TestCase):
    def test_unique_number_match_is_cited(self):
        ev = Evidence(chunk_id="c1", title="排期", text="项目评审时间：2026-12-28 上午 9:30。")
        self.assertEqual(_auto_cite_by_numbers("评审在 2026-12-28 上午 9:30", [ev]), [1])

    def test_ambiguous_or_missing_numbers_are_not_cited(self):
        a = Evidence(chunk_id="a", title="A", text="评审时间：2026-12-28。")
        b = Evidence(chunk_id="b", title="B", text="评审时间：2026-12-28。")
        self.assertEqual(_auto_cite_by_numbers("评审在 2026-12-28", [a, b]), [])
        self.assertEqual(_auto_cite_by_numbers("评审在 2027-01-01", [a]), [])
        self.assertEqual(_auto_cite_by_numbers("没有数字", [a]), [])


class TokenTest(unittest.TestCase):
    def test_chinese_bigrams_and_latin_words(self):
        self.assertEqual(tokens("会议主持"), ["会议", "议主", "主持"])
        self.assertEqual(tokens("CANN 9.0"), ["cann", "9.0"])


class LocalPackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="kb-test-")
        self.root = Path(self.tmp.name)
        self.p = LocalPackProvider(root=self.root, enable_brief=False)
        self.inbox = self.root / "in"
        self.inbox.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, name, text):
        path = self.inbox / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_build_retrieve_and_read(self):
        a = self._write("a.md", "# 项目进展\n\n本次报价总额一百二十万元，审批流程需要两天。\n")
        b = self._write("b.md", "# 维保\n\n维保比例按合同金额的百分之八计算，服务期为一年。\n")
        status = self.p.build("m1", [str(a), str(b)])
        self.assertTrue(status["ready"], status)
        self.assertEqual(status["chunk_count"], 2)
        ev = self.p.retrieve("m1", "报价审批要多久", top_k=2)
        self.assertEqual(ev[0].title, "a")
        self.assertIn("两天", ev[0].text)
        full = self.p.read("m1", ev[0].chunk_id)
        self.assertEqual(full["text"], ev[0].text.rstrip("…"))

    def test_out_of_pack_question_returns_nothing(self):
        a = self._write("a.md", "# 排期\n\n下一步排期在下周三。\n")
        self.p.build("m1", [str(a)])
        self.assertEqual(self.p.retrieve("m1", "服务器采购数量是多少"), [])

    def test_natural_question_on_single_doc_pack(self):
        # 单份小资料 + 口语化问法不应因置信度被稀释而拒答
        a = self._write("brief.md", "# 资料\n\n项目评审时间：2026-12-28 上午 9:30。项目负责人：张伟。\n")
        self.p.build("m1", [str(a)])
        ev = self.p.retrieve("m1", "评审时间是什么时候？")
        self.assertGreater(len(ev), 0)
        self.assertIn("2026-12-28", ev[0].text)

    def test_meeting_isolation(self):
        a = self._write("a.md", "# 报价\n\n报价总额一百二十万元。\n")
        self.p.build("mA", [str(a)])
        self.assertGreater(len(self.p.retrieve("mA", "报价总额")), 0)
        self.assertEqual(self.p.retrieve("mB", "报价总额"), [])

    def test_manual_card_is_searchable(self):
        self.p.build("m1", [], "会议结论：下周三复测，负责人张工。")
        ev = self.p.retrieve("m1", "复测负责人是谁", top_k=2)
        self.assertGreater(len(ev), 0)
        self.assertEqual(ev[0].title, "资料卡")

    def test_duplicate_upload_is_deduped(self):
        a = self._write("a.md", "# 报价\n\n报价总额一百二十万元。\n")
        first = self.p.build("m1", [str(a)])
        second = self.p.build("m1", [str(a)])
        ready = [d for d in second["docs"] if d["status"] == "ready"]
        self.assertEqual(len(ready), 1)
        self.assertEqual(second["chunk_count"], first["chunk_count"])

    def test_path_traversal_rejected(self):
        with self.assertRaises(ValueError):
            self.p.status("../escape")

    def test_validate_meeting_id(self):
        self.assertEqual(validate_meeting_id("abc-123_XY"), "abc-123_XY")
        with self.assertRaises(ValueError):
            validate_meeting_id("../../etc/passwd")

    def test_number_verification(self):
        self.assertEqual(_numbers("审批需要两天，金额 120 万元"), ["120万元", "2天"])
        cited = [Evidence(chunk_id="x", title="a", text="审批流程需要两天，报价总额一百二十万元")]
        self.assertTrue(_verify_numbers("审批需要两天", cited))
        self.assertFalse(_verify_numbers("审批需要三天", cited))


if __name__ == "__main__":
    unittest.main()
