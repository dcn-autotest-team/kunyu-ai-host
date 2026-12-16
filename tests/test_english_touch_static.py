"""#493 静态回归：5 个英文页必须接入共享触控基线，页内字号不得退回 12px 以下。

浏览器门禁 tests.test_english_touch_browser 负责真实命中区、主题和溢出；这里用纯文件
断言守住两件事：页面还能引用 touch-baseline.css/en-tools，以及新写的 font-size 不会再
出现 0.7rem/11px 这类低于 12px 的声明。不启服务、不连浏览器，可进 GitHub 静态门。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
BASELINE = WEB / "assets" / "touch-baseline.css"
PAGES = ("index-en.html", "admin-en.html", "avatar-en.html", "avatars-en.html", "tts/index-en.html")


def text(name):
    return (WEB / name).read_text(encoding="utf-8")


def font_declarations(html):
    """页内 <style> 与 style 属性里的 font-size 声明（单位 px/rem）。"""
    chunks = re.findall(r"<style[^>]*>(.*?)</style>", html, re.S)
    chunks += re.findall(r'style="([^"]*)"', html)
    return re.findall(r"font-size\s*:\s*([^;\"'}]+)", "\n".join(chunks), re.I)


def px(value):
    match = re.match(r"\s*([0-9.]+)\s*(px|rem)\b", value)
    if not match:
        return None
    return float(match.group(1)) * (16 if match.group(2) == "rem" else 1)


class EnglishTouchStatic(unittest.TestCase):
    def test_pages_opt_into_shared_baseline(self):
        for name in PAGES:
            html = text(name)
            with self.subTest(page=name):
                self.assertIn("/assets/touch-baseline.css", html)
                self.assertRegex(html, r'<body class="en-tools">')

    def test_baseline_keeps_44px_en_tools_rule(self):
        css = BASELINE.read_text(encoding="utf-8")
        self.assertRegex(
            css,
            r"\.en-tools\s*:is\([^{]*\)[^{]*\{[^}]*min-width:\s*44px[^}]*min-height:\s*44px",
        )

    def test_page_font_sizes_never_below_12px(self):
        for name in PAGES:
            for value in font_declarations(text(name)):
                size = px(value)
                with self.subTest(page=name, declaration=value):
                    if size is not None:
                        self.assertGreaterEqual(size, 12, f"{name}: font-size {value}")


if __name__ == "__main__":
    unittest.main()
