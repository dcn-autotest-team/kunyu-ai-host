"""#213/#214 回归：历史页歧义候选限流；纪要左栏口径与搜索范围。

纯文件断言；8062 候选与 30 份目录的 before/after 浏览器数字见 PR。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class HistoryAmbiguousCapTest(unittest.TestCase):
    def test_candidates_are_capped_and_explained(self):
        html = text("web/history.html")
        self.assertIn("var LIMIT = 50;", html)
        self.assertIn("keys.slice(0, LIMIT)", html)
        self.assertIn("仅列出最近 ' + LIMIT", html)
        self.assertIn("更早的请用会议历史按日期或标题搜索", html)


class MinutesRailScopeTest(unittest.TestCase):
    def test_one_scope_wording_and_history_link(self):
        html = text("web/minutes.html")
        self.assertNotIn("仅展示最近 30 份", html)
        self.assertNotIn("' 份 · 最近在前'", html)
        self.assertIn("更早在会议历史", html)
        self.assertIn("全库没有匹配", html)
        self.assertIn("'/history.html', '打开会议历史搜索'", html)

    def test_deep_link_outside_the_recent_list_is_named(self):
        html = text("web/minutes.html")
        self.assertIn("当前纪要不在最近 ' + items.length + ' 份", html)

    def test_filter_queries_the_server_with_q_and_limit(self):
        # #214：左栏筛选必须打服务端 q（标题/日期/meeting_id），固定 limit=500。
        html = text("web/minutes.html")
        self.assertIn("'/api/host/minutes/list?q=' + encodeURIComponent(query)", html)
        self.assertIn("'&limit=' + SEARCH_LIMIT", html)
        self.assertIn("const SEARCH_LIMIT = 500;", html)
        self.assertIn("const SEARCH_MAX_QUERY = 200;", html)
        self.assertIn("const SEARCH_DEBOUNCE_MS = 250;", html)
        self.assertIn("new AbortController()", html)
        self.assertIn("searchTimer = setTimeout(", html)
        self.assertIn("maxlength=\"200\"", html)
        self.assertIn("命中超过 ' + SEARCH_LIMIT + ' 份（limit ' + SEARCH_LIMIT", html)
        self.assertNotIn("items.filter(item => searchText(item).includes(query))", html)

if __name__ == "__main__":
    unittest.main()
