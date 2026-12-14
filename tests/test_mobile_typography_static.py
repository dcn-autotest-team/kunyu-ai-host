"""#234 回归：手机档输入 16px（iOS 聚焦不放大）与触控目标 ≥40。

纯文件断言；390/1440 实测数字见 PR 的 before/after 表。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class MobileTypographyTest(unittest.TestCase):
    def test_three_pages_raise_mobile_inputs_and_touch_targets(self):
        for rel in ("web/host.html", "web/history.html", "web/manage.html"):
            html = text(rel)
            with self.subTest(page=rel):
                self.assertIn("@media (max-width: 820px)", html)
                self.assertIn("font-size: 16px !important", html)
                self.assertIn("min-height: 40px !important", html)

    def test_manage_tabs_override_zero_min_width(self):
        html = text("web/manage.html")
        self.assertIn("html[data-theme] .kt-tab { min-width: 40px !important; }", html)

    def test_tts_index_is_a_redirect_to_manage(self):
        html = text("web/tts/index.html")
        self.assertIn("/manage.html#tts", html)
        self.assertIn('http-equiv="refresh"', html)


if __name__ == "__main__":
    unittest.main()
