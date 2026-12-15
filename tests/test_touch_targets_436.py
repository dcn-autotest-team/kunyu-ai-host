"""#436 回归：预检/流程单/复盘/模板库/速查页的 44px 命中区与 12px 字号下限。

纯文件断言，不启动浏览器；390/1440 的 before/after 数字与截图见 PR 说明。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
PAGES = (
    "event_host/web/preflight.html",
    "event_host/web/rundown.html",
    "event_host/web/recap.html",
    "web/templates.html",
    "web/docs.html",
)
BASELINE = "web/assets/touch-baseline.css"


def text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def inline_css(html):
    return "\n".join(m.group(1) for m in re.finditer(r"<style[^>]*>(.*?)</style>", html, re.S))


def strip_comments(css):
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def declarations(css, prop):
    """按选择器取出包含 prop 的声明块文本，方便断言同一条规则里的数值。"""
    out = []
    for block in re.finditer(r"\{([^{}]*)\}", css):
        decls = block.group(1)
        for part in decls.split(";"):
            if re.match(rf"\s*{re.escape(prop)}\s*:", part):
                out.append(decls)
                break
    return out


class TouchBaselineTest(unittest.TestCase):
    def test_every_page_loads_the_shared_baseline(self):
        for rel in PAGES:
            with self.subTest(page=rel):
                self.assertIn("/assets/touch-baseline.css", text(rel))

    def test_baseline_provides_44px_hit_area_without_layout_change(self):
        css = strip_comments(text(BASELINE))
        self.assertRegex(css, r"\.tap\s*\{[^}]*min-width:\s*44px")
        self.assertRegex(css, r"\.tap\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(css, r"\.tap-compact::after\s*\{[^}]*width:\s*max\(44px, 100%\)")
        self.assertRegex(css, r"\.tap-compact::after\s*\{[^}]*height:\s*max\(44px, 100%\)")

    def test_named_controls_reach_44(self):
        preflight = text("event_host/web/preflight.html")
        self.assertRegex(preflight, r"\.pf-btn\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(preflight, r"\.pf-row-act\s*\{[^}]*min-height:\s*44px")
        self.assertIn("height: 44px; min-width: 220px", preflight)      # .pf-select
        self.assertIn("min-height: 44px; margin-block: -6px", preflight)  # .pf-brand
        self.assertRegex(preflight, r"\.pf-check input\s*\{[^}]*width:\s*44px")

        rundown = text("event_host/web/rundown.html")
        self.assertRegex(rundown, r"\.rd-btn\s*\{[^}]*min-height:\s*44px")
        self.assertIn("min-height: 44px; margin-block: -6px", rundown)   # .rd-brand
        self.assertIn("summary.className = 'tap-compact'", rundown)      # 表格行内命中区

        recap = text("event_host/web/recap.html")
        self.assertRegex(recap, r"\.rc-btn\s*\{[^}]*min-height:\s*44px")
        self.assertIn("height: 44px; min-width: 220px", recap)            # .rc-select
        self.assertIn("min-height: 44px; margin-block: -6px", recap)      # .rc-brand

        templates = text("web/templates.html")
        self.assertRegex(templates, r"\.btn-primary-custom, \.btn-outline-custom\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(templates, r"\.kt-page-link\s*\{[^}]*min-height:\s*44px")
        self.assertIn("kt-page-link tap-icon tap-tight", templates)

        docs = text("web/docs.html")
        self.assertRegex(docs, r"\.docs-header \.links a\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(docs, r"\.docs-steps a\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(docs, r"\.docs-hero \.lead a\s*\{[^}]*min-height:\s*44px")

    def test_mobile_selects_never_use_option_text_as_min_width(self):
        """长事件包/纪要名曾被 flex 的 auto min-width 撑出 3px+ 横向滚动。"""
        for rel, selector in (("event_host/web/preflight.html", ".pf-select"),
                              ("event_host/web/recap.html", ".rc-select")):
            css = strip_comments(inline_css(text(rel)))
            found = [d for d in declarations(css, "min-width") if "min-width: 0" in d]
            with self.subTest(page=rel):
                self.assertTrue(found, f"{selector} 手机档缺少 min-width: 0 兜底")


class FunctionalTextFloorTest(unittest.TestCase):
    def test_no_functional_text_below_12px(self):
        offenders = []
        for rel in PAGES:
            css = strip_comments(inline_css(text(rel)))
            for block in re.finditer(r"\{([^{}]*)\}", css):
                for part in block.group(1).split(";"):
                    m = re.match(
                        r"\s*(font-size|font)\s*:\s*(?:\d+\s+)?(\d+(?:\.\d+)?)px", part
                    )
                    if not m:
                        continue
                    px = float(m.group(2))
                    # font-size: 0 是窄屏主动隐藏的同步点，不计入可见小字。
                    if 0 < px < 12:
                        offenders.append(f"{rel}: {part.strip()}")
        self.assertEqual([], offenders, "这些页面仍有 <12px 的可见字号：\n" + "\n".join(offenders))


if __name__ == "__main__":
    unittest.main()
