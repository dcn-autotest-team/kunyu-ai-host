"""#916 回归：纪要长 URL / 连续无空格串按需断行，不把整页撑宽。

修复在共享样式 ``web/assets/minutes-doc.css``（纪要页、历史详情、主持页纪要弹层、
客户分享页共用）与 ``web/minutes.html`` 待办执行表；浏览器 1440/390 实测
scrollWidth 不超过视口，证据见 ``test-artifacts/e2e/fix3-20261224/issue-916``。
本用例只做纯文件断言，不启动浏览器/服务。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "web/assets/minutes-doc.css").read_text(encoding="utf-8")
MINUTES_HTML = (ROOT / "web/minutes.html").read_text(encoding="utf-8")


def _strip_comments(text):
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def _rule_bodies(css, selector):
    """返回某选择器所有规则体（选择器需精确匹配，不含后代/并列）。"""
    css = _strip_comments(css)
    pattern = re.compile(r"(?<![\w.\-#>])\s*" + re.escape(selector) + r"\s*\{([^{}]*)\}")
    return pattern.findall(css)


def _one_rule_body(css, selector):
    bodies = _rule_bodies(css, selector)
    if not bodies:
        raise AssertionError(f"缺少 CSS 规则 {selector}")
    return "\n".join(bodies)


class MinutesLongTextWrapCssTest(unittest.TestCase):
    def test_doc_root_wraps_long_tokens_and_inherits_to_summary_body(self):
        body = _one_rule_body(CSS, ".md-doc")
        self.assertRegex(body, r"overflow-wrap:\s*anywhere\s*;")
        self.assertRegex(body, r"word-break:\s*break-word\s*;")

    def test_long_text_blocks_do_not_disable_wrapping(self):
        # 这些块依赖 .md-doc 继承的 overflow-wrap/word-break；不得改回 nowrap/normal。
        for selector in (".md-summary-text", ".md-chapter-text", ".md-todo-text",
                         ".md-hero h1", ".md-note"):
            with self.subTest(selector=selector):
                body = _one_rule_body(CSS, selector)
                self.assertNotRegex(body, r"overflow-wrap:\s*normal\s*;")
                self.assertNotRegex(body, r"white-space:\s*nowrap\s*;")

    def test_mobile_chapter_grid_uses_zero_min_track(self):
        # 390 窄屏 `1fr` 的最小尺寸是 auto，长标题会把整列/整页撑宽。
        bodies = _rule_bodies(CSS, ".md-chapters")
        self.assertTrue(any("minmax(0, 1fr)" in b for b in bodies), bodies)
        self.assertNotRegex(_strip_comments(CSS),
                            r"\.md-chapters\s*\{[^}]*grid-template-columns:\s*1fr\s*;")

    def test_chip_allows_long_evidence_to_wrap_inside_card(self):
        body = _one_rule_body(CSS, ".md-chip")
        self.assertRegex(body, r"min-height:\s*22px\s*;")
        self.assertRegex(body, r"max-width:\s*100%\s*;")
        self.assertNotRegex(body, r"(?<!min-)height:\s*22px\s*;")

    def test_long_action_kind_is_clipped_with_ellipsis(self):
        body = _one_rule_body(CSS, ".md-kind")
        self.assertNotRegex(body, r"flex:\s*0\s+0\s+auto\s*;")
        for rule in (r"min-width:\s*0\s*;", r"max-width:\s*9em\s*;",
                     r"overflow:\s*hidden\s*;", r"text-overflow:\s*ellipsis\s*;"):
            self.assertRegex(body, rule)

    def test_action_table_wraps_long_agenda_title_and_text(self):
        body = re.search(r"\.act-text\s*\{([^}]*)\}", MINUTES_HTML).group(1)
        self.assertRegex(body, r"overflow-wrap:\s*anywhere\s*;")
        body = re.search(r"\.act-meta\s*\{([^}]*)\}", MINUTES_HTML).group(1)
        self.assertRegex(body, r"overflow-wrap:\s*anywhere\s*;")


if __name__ == "__main__":
    unittest.main()
