"""#428：``X-Kunyu-Stage`` 头判据（纯 stdlib，进 GitHub 静态门）。

``server/stage_client_header.py`` 只做 header 值判定：恰好一条、值恰为 ``1``。
重复头、逗号拼接、空串与其它值都不算声明——宽松匹配等于放行伪造。
"""
import unittest

from server import stage_client_header


class StageClientHeaderTest(unittest.TestCase):
    def test_single_value_one_is_declared(self):
        self.assertTrue(stage_client_header.declared(["1"]))
        # HTTP OWS 由解析层去掉；这里再剥一次空格，避免尾随空白误拒合法客户端。
        self.assertTrue(stage_client_header.declared([" 1 "]))

    def test_absent_empty_other_and_repeated_values_are_rejected(self):
        for values in ([], [""], ["0"], ["true"], ["11"], ["1,1"],
                       ["1", "1"], ["1" * 64], ["１"]):
            with self.subTest(values=values):
                self.assertFalse(stage_client_header.declared(values))


if __name__ == "__main__":
    unittest.main()
