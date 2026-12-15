"""#334 会议主页：纯文件断言（结构 / 入口 / 接口范围 / 移动端规则）。

真浏览器的三块数据、PATCH 与空态证据在 test_meetings_home_browser.py；
这里只锁「页面长什么样、用了哪些接口、入口只开在 manage」这些不依赖服务的约定。
"""
import re
import unittest
from pathlib import Path
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parents[1]


def text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class MeetingsHomeShellTest(unittest.TestCase):
    def test_three_blocks_with_skeletons_and_labels(self):
        html = text("web/meetings.html")
        for cid in ("scheduleCard", "actionsCard", "recentCard"):
            self.assertIn('id="%s"' % cid, html)
        self.assertEqual(html.count('class="skeleton"'), 3, "三块都要有首屏骨架")
        self.assertEqual(html.count('data-state="loading"'), 3, "三块初始都必须是 loading")
        for label in ("scheduleTitle", "actionsTitle", "recentTitle"):
            self.assertIn('aria-labelledby="%s"' % label, html)
        self.assertIn('name="viewport"', html)
        self.assertIn('id="homeToast"', html)

    def test_positive_tabindex_absent(self):
        html = text("web/meetings.html")
        positive = re.findall(r'tabindex="(\d+)"', html)
        self.assertEqual([n for n in positive if int(n) > 0], [], "不允许正 tabindex 打乱 Tab 顺序")

    def test_each_block_has_an_empty_state_action(self):
        js = text("web/assets/meetings-home.js")
        for title in ("今天和本周还没有排期", "没有未完成的待办", "还没有可回顾的会议"):
            self.assertIn(title, js)
        self.assertIn("action: '/host.html'", js)
        self.assertIn("action: '/minutes.html'", js)


class MeetingsHomeEntryTest(unittest.TestCase):
    def test_entry_only_in_manage_shell(self):
        manage = text("web/manage.html")
        self.assertIn('href="./meetings.html"', manage)
        self.assertNotIn('href="/meetings.html"', manage)
        for frozen in ("index.html", "host.html", "minutes.html"):
            self.assertNotIn("/meetings.html", text("web/" + frozen),
                             frozen + " 在 #334 边界内不许改")

    def test_entry_is_page_relative_so_public_prefix_resolves(self):
        """#406：公网 /kunyu 前缀下根绝对 href 会落到站点根并 404，入口必须按页相对解析。"""
        manage = text("web/manage.html")
        link = re.search(
            r'<a class="kt-page-link" href="([^"]+)"[^>]*aria-label="会议主页"', manage)
        self.assertIsNotNone(link, "manage 顶部必须保留会议主页入口")
        href = link.group(1)
        self.assertFalse(href.startswith("/"), "会议主页入口不许写站点根绝对路径")
        self.assertEqual(urljoin("/manage.html", href), "/meetings.html")
        self.assertEqual(urljoin("/kunyu/manage.html", href), "/kunyu/meetings.html")
        self.assertEqual(urljoin("/kunyu/", href), "/kunyu/meetings.html")

    def test_page_assets_are_page_local(self):
        html = text("web/meetings.html")
        self.assertIn('/assets/meetings-home.css', html)
        self.assertIn('/assets/meetings-home.js', html)
        self.assertIn('/assets/js/control-token.js', html)


class MeetingsHomeApiScopeTest(unittest.TestCase):
    def test_only_existing_endpoints(self):
        js = text("web/assets/meetings-home.js")
        found = set(re.findall(r"'(/api/[A-Za-z0-9_./-]*)'", js))
        self.assertEqual(found, {
            "/api/meeting/list",
            "/api/host/minutes/list",
            "/api/host/minutes",
            "/api/host/minutes/actions",
        }, "只能使用现有接口，不允许新增端点")

    def test_patch_done_and_markdown_verification_are_wired(self):
        js = text("web/assets/meetings-home.js")
        self.assertIn("method: 'PATCH'", js)
        self.assertIn("status: 'done'", js)
        self.assertIn("minutesHasDone", js)
        self.assertIn(r"状态[：:]", js)
        self.assertIn("item.status) !== 'done'", js)


class MeetingsHomeLayoutRulesTest(unittest.TestCase):
    def test_single_column_breakpoint_and_32px_controls(self):
        css = text("web/assets/meetings-home.css")
        self.assertIn("@media (max-width: 760px)", css)
        self.assertIn("grid-template-columns: minmax(0, 1fr)", css)
        self.assertGreaterEqual(css.count("min-height: 32px"), 4,
                                "按钮/勾选命中区不得低于 32px")

    def test_no_nested_anchor_rows(self):
        js = text("web/assets/meetings-home.js")
        self.assertNotIn("el('a', 'sched-row'", js)
        self.assertNotIn("el('a', 'act-row'", js)


if __name__ == "__main__":
    unittest.main()
