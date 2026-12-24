"""P0 回归：KB 拒答/思维链（extra_body）与中文时长数字校验。"""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from host.kb.answer import _auto_cite_by_numbers, _numbers, _verify_numbers, answer_with_kb
from host.kb.base import Evidence
from host.kb.relevance import EvidenceQuery


def _ev(text, no=1):
    return [Evidence(chunk_id="c", title="", text=text, citation_no=no)]


class CnDurationVerifyTest(unittest.TestCase):
    def test_fabricated_year_is_rejected(self):
        cited = _ev("服务期为两年。")
        self.assertFalse(_verify_numbers("服务期为三年", cited))
        self.assertFalse(_verify_numbers("服务期为三年", cited))

    def test_matching_year_passes(self):
        cited = _ev("服务期为两年。")
        self.assertTrue(_verify_numbers("服务期为两年", cited))

    def test_full_date_still_verifies(self):
        cited = _ev("项目评审时间：2026年12月28日。")
        self.assertTrue(_verify_numbers("2026年12月28日", cited))
        self.assertTrue(_verify_numbers("评审在12月28日", cited))
        self.assertTrue(_verify_numbers("评审在十二月二十八日", cited))
        self.assertFalse(_verify_numbers("评审在2026年12月29日", cited))

    def test_half_year_forms_are_distinct(self):
        self.assertEqual(_numbers("半年"), ["0.5年"])
        self.assertEqual(_numbers("一年半"), ["1.5年"])
        self.assertEqual(_numbers("两年半"), ["2.5年"])
        cited = _ev("服务期为两年。")
        self.assertFalse(_verify_numbers("服务期为两年半", cited))
        self.assertFalse(_verify_numbers("服务期为半年", cited))

    def test_bare_year_is_not_a_stray_number(self):
        self.assertEqual(_numbers("2024年"), [])


class GroundedNumberTest(unittest.TestCase):
    def test_equivalent_forms_in_both_directions(self):
        for left, right in (
            ("上午十点", "10:00"), ("三个小时", "3小时"), ("半个小时", "0.5小时"),
            ("三点", "3点"), ("三点半", "3:30"), ("下午三点", "15:00"),
            ("周三下午三点", "周三下午３点"), ("星期五上午九点半", "周五09:30"),
            ("下午三点一刻", "15:15"), ("下午三点三刻", "15:45"),
            ("三个半小时", "3.5小时"), ("二〇二六年", "2026年"),
            ("下午两点半", "14:30"), ("上午九点零五分", "09:05"),
            ("二〇二六年十二月二十八日下午三点", "2026-12-28 15:00"),
            ("三天", "3天"), ("第三项", "第3项"), ("十万元", "10万元"),
            ("三点五万元", "3.5万元"), ("百分之三点五", "3.5%"),
            ("一年半", "1.5年"), ("两个人", "2个人"), ("编号零三", "编号03"),
        ):
            for source, answer in ((left, right), (right, left)):
                with self.subTest(source=source, answer=answer):
                    self.assertTrue(_verify_numbers(answer, _ev(source)))
                    self.assertEqual(_auto_cite_by_numbers(answer, _ev(source)), [1])

    def test_near_misses_never_auto_cite_or_pass_with_a_tag(self):
        for left, right in (
            ("3个人", "三个小时"), ("三位", "三项"), ("本周三", "下周三"),
            ("三点", "四点"), ("下午三点", "上午3点"), ("三点", "下午3点"),
            ("三点半", "三点"), ("三点五万元", "三点"), ("3天", "3点"),
            ("周三", "三点"), ("周三下午三点", "周四15:00"),
            ("下午三点一刻", "15:01"), ("下午三点三刻", "15:03"),
            ("三个半小时", "半小时"), ("二〇二六年", "2027年"),
            ("10:15", "15:10"), ("09:30", "09:03"), ("3项", "第3项"),
            ("编号003", "编号3"), ("A13", "T13"), ("编号三", "编号四"),
            ("第3项", "第4项"), ("三天", "三人"), ("百分之三十", "3%"),
            ("2026-12-28", "2027年12月28日"), ("3.5万元", "3.5元"),
            ("三十分钟", "30小时"), ("120.5万元", "130.5万元"),
        ):
            for source, answer in ((left, right), (right, left)):
                with self.subTest(source=source, answer=answer):
                    self.assertFalse(_verify_numbers(answer, _ev(source)))
                    self.assertEqual(_auto_cite_by_numbers(answer, _ev(source)), [])

    def test_no_recombination_or_ambiguous_automatic_citation(self):
        for sources in (_ev("周五上午九点，周三下午三点。"),
                        _ev("周五上午九点") + _ev("周三下午三点", 2)):
            self.assertFalse(_verify_numbers("周五15:00", sources))
        self.assertEqual(_auto_cite_by_numbers("15:00", _ev("下午三点") + _ev("下午3点", 2)), [])
        self.assertEqual(_numbers("下一步，我有一点建议。[资料1]"), [])
        self.assertFalse(_verify_numbers("下午一点", _ev("第一点：提一个建议。")))

    def test_answer_verifies_the_relevant_event_and_keeps_the_original(self):
        source = "联调验收定在周三下午三点。总结大会在周三下午四点。"
        evidence = _ev(source)
        provider = SimpleNamespace(name="local", retrieve=lambda *a, **kw: evidence, brief=lambda _: "")
        model = Mock()
        message = SimpleNamespace(content="")
        model.return_value.chat.completions.create.return_value.choices = [SimpleNamespace(message=message)]
        with patch.dict("sys.modules", {"openai": SimpleNamespace(OpenAI=model)}):
            for reply, valid in (("下午3点 [资料1]", True), ("15:00", True),
                                 ("下午三点半 [资料1]", False), ("下午4点 [资料1]", False),
                                 ("下午4点", False), ("下午3点 [资料2]", False)):
                with self.subTest(reply=reply):
                    message.content = "联调验收定在周三" + reply
                    result = answer_with_kb(provider, "sample", "联调验收几点开始？")
                    self.assertEqual(result.verified, valid)
                    self.assertEqual(result.refused, not valid)
                    self.assertEqual([c["n"] for c in result.citations], [1] if valid else [])
                    self.assertEqual(evidence[0].text, source)
                    if valid:
                        self.assertEqual(result.text, message.content.split(" [")[0])
                    elif "[资料1]" in reply:
                        self.assertEqual(result.error, "unsupported_number")

    def test_conditional_clause_in_same_chunk_can_source_numbers(self):
        """#938: 同一 chunk 的「若…未完成，顺延至…」属于同一事件。"""
        source = ("- 联调验收时间：周三下午三点，地点为 150 测试环境。\n"
                  "- 项目负责人：张伟，负责权限与审计模块；李娜负责验收记录。\n"
                  "- 若周三未完成，顺延至周四上午十点。")
        evidence = _ev(source)
        provider = SimpleNamespace(name="local", retrieve=lambda *a, **kw: evidence,
                                   brief=lambda _: "")
        model = Mock()
        message = SimpleNamespace(content="")
        model.return_value.chat.completions.create.return_value.choices = [
            SimpleNamespace(message=message)]
        with patch.dict("sys.modules", {"openai": SimpleNamespace(OpenAI=model)}):
            message.content = ("联调验收定在周三下午三点，地点为150测试环境；"
                               "若未完成则顺延至周四上午十点。 [资料1]")
            result = answer_with_kb(provider, "sample", "联调验收定在什么时候？")
        self.assertTrue(result.verified)
        self.assertFalse(result.refused)
        self.assertEqual([c["n"] for c in result.citations], [1])
        # A concrete different event in the same chunk still cannot lend its time.
        other = _ev("联调验收定在周三下午三点。总结大会在周三下午四点。")
        self.assertFalse(_verify_numbers("联调验收定在周三下午4点", other,
                                         EvidenceQuery("联调验收几点开始？")))


if __name__ == "__main__":
    unittest.main()
