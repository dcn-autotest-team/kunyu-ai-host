"""#262 回归：metrics/history 查询参数非法必须报错，不再静默落回默认窗口。

server.metrics_params 纯标准库，可进免服务静态门；路由侧的 400/200 断言
在 tests/test_admin_metrics.py。
"""
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.metrics_params import (  # noqa: E402
    DEFAULT_MINUTES, DEFAULT_POINTS, HistoryParamsError, parse_history_query,
)


class _FakeMultiDict:
    """最小 MultiDict：keys/get/getall，用于重复参数校验。"""

    def __init__(self, pairs):
        self._items = list(pairs)

    def keys(self):
        return [k for k, _ in self._items]

    def __iter__(self):
        return iter(self.keys())

    def get(self, key, default=None):
        values = self.getall(key)
        return values[0] if values else default

    def getall(self, key):
        return [v for k, v in self._items if k == key]


class ParseHistoryQueryTest(unittest.TestCase):
    def test_defaults_when_absent(self):
        self.assertEqual(parse_history_query({}), (DEFAULT_MINUTES, DEFAULT_POINTS))

    def test_valid_values_pass_through_unchanged(self):
        self.assertEqual(parse_history_query({"minutes": "180", "points": "240"}),
                         (180, 240))
        self.assertEqual(parse_history_query({"minutes": "5", "points": "20"}),
                         (5, 20))
        self.assertEqual(parse_history_query({"minutes": "1440", "points": "1000"}),
                         (1440, 1000))

    def test_non_integer_is_an_error(self):
        for value in ("abc", "1.5", "12m"):
            with self.assertRaises(HistoryParamsError) as ctx:
                parse_history_query({"minutes": value})
            self.assertIn("minutes", str(ctx.exception))
            self.assertIn("整数", str(ctx.exception))

    def test_empty_value_is_an_error(self):
        with self.assertRaises(HistoryParamsError):
            parse_history_query({"minutes": "  "})

    def test_zero_and_negative_are_errors(self):
        for value in ("0", "-5"):
            with self.assertRaises(HistoryParamsError):
                parse_history_query({"minutes": value})

    def test_out_of_range_is_an_error(self):
        with self.assertRaises(HistoryParamsError):
            parse_history_query({"minutes": "1441"})
        with self.assertRaises(HistoryParamsError):
            parse_history_query({"points": "19"})
        with self.assertRaises(HistoryParamsError):
            parse_history_query({"points": "1001"})

    def test_unknown_parameter_is_an_error(self):
        """`hours=3` 这类写错参数名的请求不能再静默成功。"""
        with self.assertRaises(HistoryParamsError) as ctx:
            parse_history_query({"hours": "3"})
        self.assertIn("hours", str(ctx.exception))
        self.assertIn("minutes", str(ctx.exception))

    def test_duplicate_parameter_is_an_error(self):
        query = _FakeMultiDict([("minutes", "5"), ("minutes", "6")])
        with self.assertRaises(HistoryParamsError):
            parse_history_query(query)

    def test_multidict_with_single_values_is_accepted(self):
        query = _FakeMultiDict([("minutes", "60"), ("points", "120")])
        self.assertEqual(parse_history_query(query), (60, 120))


if __name__ == "__main__":
    unittest.main()
