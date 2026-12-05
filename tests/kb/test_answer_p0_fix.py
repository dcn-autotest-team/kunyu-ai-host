"""P0 回归：KB 拒答/思维链（extra_body）与中文时长数字校验。"""
import unittest

from host.kb.answer import _numbers, _verify_numbers
from host.kb.base import Evidence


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


if __name__ == "__main__":
    unittest.main()
