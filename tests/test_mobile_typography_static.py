"""#234/#347/#351 回归：手机档表单控件 16px（iOS 聚焦不放大）与触控目标 ≥44。

#234 给 host/history/manage 三个页面各写了一条 ≤820 的 16px 兜底；#351 把它们
和编导台/彩排台/引导入口的触控目标从 40/32 提到 44（按基线放大命中区与间距，
不重排页面结构）；
#347 把字号下限提到共享样式表（theme.css / console.css），并加一条无白名单的
静态扫描：任何页面在手机档（max-width ≤ 980px）里把 input/textarea/select 写到
16px 以下都会失败，带表单控件的页面也必须真的解析到一条 ≥16px 的兜底规则。

纯文件断言，不启动浏览器；390/1440 实测数字见 PR 的 before/after 表。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
FLOOR_SHEETS = ("web/assets/theme.css", "web/assets/console.css")
FORM_TAGS = re.compile(r"(?<![\w-])(input|textarea|select)(?![\w-])", re.I)
CSS_LINK = re.compile(r'<link[^>]+rel="stylesheet"[^>]*href="([^"]+)"', re.I)
MOBILE_MAX = 980


def text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def strip_comments(css):
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def media_blocks(css):
    """产出 @media 块的 (prelude, body)，按花括号配平；顶层普通规则不产出。"""
    i, n = 0, len(css)
    while True:
        at = css.find("@media", i)
        if at < 0:
            return
        brace = css.find("{", at)
        if brace < 0:
            return
        depth, j = 0, brace
        while j < n:
            if css[j] == "{":
                depth += 1
            elif css[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        yield css[at + 6:brace].strip(), css[brace + 1:j]
        i = j + 1


def rules(body):
    """产出 @media 内一层规则的 (selector, declarations)。"""
    depth, sel, sel_start, body_start = 0, "", 0, 0
    for i, ch in enumerate(body):
        if ch == "{":
            if depth == 0:
                sel, body_start = body[sel_start:i].strip(), i + 1
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                yield sel, body[body_start:i]
                sel_start = i + 1


def is_mobile(prelude):
    """max-width ≤ 980px 的媒体查询（桌面档不受影响）。"""
    m = re.search(r"max-width\s*:\s*(\d+(?:\.\d+)?)px", prelude, re.I)
    return bool(m) and float(m.group(1)) <= MOBILE_MAX


def font_sizes(decls):
    """font-size / font 简写里的 px 字号，附带原始声明值。"""
    out = []
    for decl in decls.split(";"):
        if ":" not in decl:
            continue
        prop, val = decl.split(":", 1)
        prop = prop.strip().lower()
        if prop not in ("font-size", "font"):
            continue
        m = re.search(r"(\d+(?:\.\d+)?)px", val, re.I)
        if m:
            out.append((prop, float(m.group(1)), val.strip()))
    return out


def floor_rules(css):
    """手机档里 ≥16px 且有 !important 的表单控件兜底规则。"""
    for prelude, body in media_blocks(css):
        if not is_mobile(prelude):
            continue
        for sel, decls in rules(body):
            if not FORM_TAGS.search(sel):
                continue
            for prop, px, val in font_sizes(decls):
                if px >= 16 and "!important" in val:
                    yield prelude, sel, val


def local_css_path(href):
    href = href.split("?")[0].split("#")[0]
    if href.startswith("http") or not href.endswith(".css"):
        return None
    rel = href[1:] if href.startswith("/") else href
    if rel.startswith("./"):
        rel = rel[2:]
    path = WEB / rel
    return path if path.is_file() else None


def page_css(rel_html):
    """页面内联 <style> + 本地 <link rel=stylesheet> 的合并文本。"""
    html = text(rel_html)
    chunks = [m.group(1) for m in re.finditer(r"<style[^>]*>(.*?)</style>", html, re.S | re.I)]
    for href in CSS_LINK.findall(html):
        path = local_css_path(href)
        if path:
            chunks.append(path.read_text(encoding="utf-8"))
    return "\n".join(chunks)


def min_heights(decls):
    """产出 (px_value, has_!important) 的 min-height 声明，供 #351 触控基线断言。"""
    for part in decls.split(";"):
        if not re.search(r"min-height\s*:", part):
            continue
        m = re.search(r"([0-9.]+)px", part)
        if m:
            yield float(m.group(1)), "!important" in part


def mobile_pages():
    for p in sorted(WEB.glob("*.html")):
        html = p.read_text(encoding="utf-8")
        if re.search(r'name="viewport"[^>]*width=device-width', html, re.I):
            yield p.relative_to(ROOT).as_posix(), html


class MobileTypographyTest(unittest.TestCase):
    def test_three_pages_raise_mobile_inputs_and_touch_targets(self):
        for rel in ("web/host.html", "web/history.html", "web/manage.html"):
            html = text(rel)
            with self.subTest(page=rel):
                self.assertIn("@media (max-width: 820px)", html)
                self.assertIn("font-size: 16px !important", html)
                self.assertIn("min-height: 44px !important", html)

    def test_manage_tabs_override_zero_min_width(self):
        html = text("web/manage.html")
        self.assertIn("html[data-theme] .kt-tab { min-width: 40px !important; }", html)

    def test_mobile_touch_targets_reach_44(self):
        """#351：手机档按钮/链接/输入框命中区 ≥44×44；桌面媒体查询不生效。"""
        pages = ("web/host.html", "web/history.html", "web/manage.html",
                 "web/console-next.html", "web/kickoff.html")
        for rel in pages:
            css = strip_comments(page_css(rel))
            hits, form_hits = [], []
            for prelude, body in media_blocks(css):
                if not is_mobile(prelude):
                    continue
                for sel, decls in rules(body):
                    if not re.search(r"button|a\[role", sel, re.I):
                        continue
                    for value, important in min_heights(decls):
                        if value >= 44 and important:
                            hits.append(sel)
            with self.subTest(page=rel):
                self.assertTrue(hits, f"{rel} 手机档缺少控件 min-height ≥44px !important 兜底")
        # 纪要/首页只漏「新手引导」：在共享 onboarding.css 里补，不碰页面布局。
        onboarding = strip_comments(text("web/assets/onboarding.css"))
        launcher = [sel for prelude, body in media_blocks(onboarding) if is_mobile(prelude)
                    for sel, decls in rules(body)
                    if "kon-launcher" in sel and any(v >= 44 for v, _imp in min_heights(decls))]
        self.assertTrue(launcher, "onboarding.css 手机档 .kon-launcher 命中区不足 44px")

    def test_key_components_get_width_or_gap(self):
        """#351 点名的几处：管理台页头直达入口、历史返回、编导台四开关、彩排跳过链接。"""
        manage = text("web/manage.html")
        self.assertIn("a.kt-page-link, a.ms-auto", manage)
        self.assertIn("min-width: 44px !important", manage)
        history = text("web/history.html")
        self.assertIn(".hist-back", history)
        self.assertIn(".hist-kinds { gap: 8px; }", history)
        console = text("web/console-next.html")
        self.assertIn(".output-strip { gap: 8px !important; }", console)
        self.assertIn(".rail button { width: 44px !important; height: 44px !important; }", console)
        kickoff = text("web/kickoff.html")
        self.assertIn(".skip { display: inline-flex", kickoff)

    def test_tts_index_is_a_redirect_to_manage(self):
        html = text("web/tts/index.html")
        self.assertIn("/manage.html#tts", html)
        self.assertIn('http-equiv="refresh"', html)


class MobileFormFloorTest(unittest.TestCase):
    """#347：16px 下限要压得过后面的 ID 规则（如 #captionSearch 13px）。"""

    def test_shared_sheets_declare_generic_floor(self):
        for rel in FLOOR_SHEETS:
            with self.subTest(sheet=rel):
                hits = [sel for _prelude, sel, _val in floor_rules(strip_comments(text(rel)))]
                generic = [sel for sel in hits if all(t in sel.lower() for t in ("input", "textarea", "select"))]
                self.assertTrue(generic, f"{rel} 缺少 ≤{MOBILE_MAX}px 的通用表单控件 16px 兜底")

    def test_no_mobile_rule_shrinks_form_controls_below_16px(self):
        offenders = []
        for name, _html in mobile_pages():
            for prelude, body in media_blocks(strip_comments(page_css(name))):
                if not is_mobile(prelude):
                    continue
                for sel, decls in rules(body):
                    if not FORM_TAGS.search(sel):
                        continue
                    for prop, px, val in font_sizes(decls):
                        if px < 16:
                            offenders.append(f"{name}: @media({prelude}) {sel} {{ {prop}: {val} }}")
        self.assertEqual([], offenders, "手机档表单控件字号 <16px：\n" + "\n".join(offenders))

    def test_pages_with_controls_resolve_to_a_floor(self):
        missing = []
        for name, html in mobile_pages():
            if not re.search(r"<(input|textarea|select)\b", html, re.I):
                continue
            if not list(floor_rules(strip_comments(page_css(name)))):
                missing.append(name)
        self.assertEqual([], missing, "带表单控件的页面没解析到 16px 兜底：" + ", ".join(missing))


if __name__ == "__main__":
    unittest.main()
