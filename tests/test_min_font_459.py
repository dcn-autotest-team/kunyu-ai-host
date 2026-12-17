"""#459 回归：8 个页面的功能/状态/说明/法律文案 12px 下限。

静态部分锁住每页已知的小字号选择器最终值 ≥12px（含 max()/clamp() 下限兜底），
并全量扫描 manage.html 的 font-size 声明（唯一例外是装饰 eyebrow）。浏览器部分用
本地静态服务器 + Playwright，在 390×844 与 1440×900 的深/浅主题下扫描真实
可见文本与整棵 DOM（含隐藏面板/弹层）：除显式列出的装饰 eyebrow 外不得有 <12px
文本；装饰例外必须大写/aria-hidden 且对比度 ≥4.5:1。无横向溢出、无页面错误。
"""
import json
import re
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"

PAGES = (
    "host.html",
    "kickoff.html",
    "console-rehearsal.html",
    "minutes.html",
    "console-next.html",
    "manage.html",
    "after-meeting.html",
    "voice_ab.html",
)

# 装饰性 eyebrow/kicker：允许 <12px，但浏览器测试会校验大写/装饰语义与 ≥4.5:1。
DECOR_CLASSES = ("kt-eyebrow", "kt-brief-mark", "eyebrow", "settings-eyebrow", "md-eyebrow")

# #459 复开：这 5 页不再保留 <12px 的装饰例外。
STRICT_PAGES = (
    "host.html",
    "kickoff.html",
    "minutes.html",
    "meeting-agenda.html",
    "index.html",
)


def text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def strip_comments(css):
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def final_font_px(css_text, selector):
    """返回选择器最后一个 font-size/font 声明里的首个 px 值（clamp/max 的下限）。"""
    css = strip_comments(css_text)
    pattern = re.compile(rf"{re.escape(selector)}\s*(?:,[^{{}}]*)?\{{([^{{}}]*)\}}")
    size = None
    for match in pattern.finditer(css):
        block = match.group(1)
        found = re.search(r"font-size:\s*([^;]+);?", block)
        if not found:
            found = re.search(r"font:\s*([^;]+);?", block)
        if not found:
            continue
        px = re.search(r"([0-9.]+)px", found.group(1))
        if px:
            size = float(px.group(1))
    return size


def rule_blocks(css):
    """产出 (selector, body) 的顶层规则（不含嵌套 @media 内的再拆分）。"""
    css = strip_comments(css)
    out = []
    i = 0
    while i < len(css):
        brace = css.find("{", i)
        if brace < 0:
            break
        selector = css[i:brace].strip()
        depth = 1
        j = brace + 1
        while j < len(css) and depth:
            if css[j] == "{":
                depth += 1
            elif css[j] == "}":
                depth -= 1
            j += 1
        body = css[brace + 1:j - 1]
        if "{" not in body:
            out.append((selector, body))
        i = j
    return out


def font_px_values(css_text, selector):
    """返回选择器每个 font-size/font 声明里的首个 px 值（含媒体查询内重复声明）。"""
    css = strip_comments(css_text)
    pattern = re.compile(rf"{re.escape(selector)}\s*(?:,[^{{}}]*)?\{{([^{{}}]*)\}}")
    values = []
    for match in pattern.finditer(css):
        block = match.group(1)
        found = re.search(r"font-size:\s*([^;]+);?", block)
        if not found:
            found = re.search(r"font:\s*([^;]+);?", block)
        if not found:
            continue
        px = re.search(r"([0-9.]+)px", found.group(1))
        if px:
            values.append(float(px.group(1)))
    return values


class MinFontStaticTest(unittest.TestCase):
    def assert_floor(self, css_text, selector, label=None):
        size = final_font_px(css_text, selector)
        self.assertIsNotNone(size, label or selector)
        self.assertGreaterEqual(size, 12, label or selector)

    def test_after_meeting_client_view_text_floor(self):
        css = text("web/assets/after-meeting.css")
        for selector in (
            ".am-brand-sub",
            ".am-eyebrow",
            ".am-badge",
            ".am-meta",
            ".am-lang-label",
            ".am-lang-status",
            ".am-foot",
            ".am-media-meta",
            ".am-media-hint",
            ".am-md-translated .am-md-date",
        ):
            with self.subTest(selector=selector):
                self.assert_floor(css, selector)

    def test_host_stage_status_and_sidebar_floor(self):
        host = text("web/host.html")
        for selector in (".stage-live", ".stage-now", ".stage-date", ".stage-eyebrow"):
            with self.subTest(selector=selector):
                self.assert_floor(host, selector)
        studio = text("web/assets/host-studio.css")
        for selector in (".kt-monitor-label", ".kt-monitor-readout", ".kt-tag", ".kt-spk"):
            with self.subTest(selector=selector):
                self.assert_floor(studio, selector)
        self.assert_floor(text("web/assets/host-mobile-bar.css"), ".hmb-state")
        sidebar = text("web/assets/stage-sidebar.css")
        for selector in (
            ".host-sidebar .ss-kind",
            ".host-sidebar .ss-auto",
            ".host-sidebar .ss-cites",
            ".host-sidebar .ss-table thead th",
        ):
            with self.subTest(selector=selector):
                self.assert_floor(sidebar, selector)

    def test_kickoff_status_helper_and_tool_text_floor(self):
        css = text("web/assets/kickoff.css")
        for selector in (
            ".monitor-head>span:last-child",
            ".tool-kicker",
            ".tool-drawer-meta",
            ".drop-note",
            ".source-steps span",
            ".cue-time",
            ".cue-status",
            ".drop-copy small",
            ".source-lines-label span",
            ".nav-trigger",
        ):
            with self.subTest(selector=selector):
                self.assert_floor(css, selector)

    def test_flow_chip_and_rehearsal_deck_key_floor(self):
        self.assert_floor(
            text("web/assets/meeting-flow.css"),
            ".kt-flow.is-expanded .kt-flow-chip:not([hidden])",
        )
        self.assert_floor(
            text("web/assets/console-rehearsal.css"),
            "body.console.studio-demo.rehearsal .deck-key small",
        )

    def test_console_next_status_and_diagnostics_floor(self):
        html = text("web/console-next.html")
        for selector in (
            ".badge",
            ".kpi-label",
            ".kpi-sub",
            ".diag-head span",
            ".diag-agenda em",
            ".diag-agenda li small",
            ".avatar-options small",
            ".source-chip small",
            ".source-strip-head small",
            ".host-surface-choice label",
        ):
            with self.subTest(selector=selector):
                self.assert_floor(html, selector)
        board = text("web/assets/director-agenda-board.css")
        for selector in (
            ".director-agenda .da-idx",
            ".director-agenda .da-state",
            ".director-agenda [data-v=nextDeck]",
        ):
            with self.subTest(selector=selector):
                self.assert_floor(board, selector)
        self.assert_floor(text("web/assets/materials-hub.css"), ".doc-chip")

    def test_voice_ab_retired_status_floor(self):
        self.assert_floor(text("web/voice_ab.html"), ".ab-retired")

    def test_manage_font_declarations_have_no_functional_text_below_12(self):
        """manage.html 的 font-size 声明全量扫描；所有可见文本 ≥12px，不再留 eyebrow 例外。"""
        html = text("web/manage.html")
        css = strip_comments(html)
        below = 0
        for selector, body in rule_blocks(css):
            if "settings-eyebrow" in selector:
                px = re.findall(r"font-size:\s*([0-9.]+)px", body)
                below += sum(1 for value in px if float(value) < 12)
        self.assertEqual(0, below)
        # 把装饰 eyebrow 规则整体替换为空，再全量扫描剩余 font-size 声明。
        css = re.sub(
            r"[^{}]*settings-eyebrow[^{}]*\{[^{}]*\}",
            "",
            css,
            flags=re.S,
        )
        offenders = []
        for match in re.finditer(r"font-size:\s*([^;}]+)", css):
            px = re.search(r"([0-9.]+)px", match.group(1))
            if px and float(px.group(1)) < 12:
                offenders.append((match.group(0), px.group(1)))
        self.assertEqual([], offenders)
        # Bootstrap 的 .badge/.small 与 code 在 13–14px 正文里会降到 10.5–11.5px。
        self.assertRegex(css, r"html\[data-theme\]\s*\.badge\s*\{\s*font-size:\s*max\(12px")
        self.assertRegex(css, r"html\[data-theme\]\s*\.small\s*\{\s*font-size:\s*max\(12px")
        self.assertRegex(css, r"html\[data-theme\]\s*code\s*\{")

    def test_reopened_459_five_pages_no_sub_12_functional_text(self):
        """#459 复开：5 页的眉标/计数/时长/入口文案全部 ≥12px，不再列装饰例外。"""
        cases = (
            ("web/host.html", ".kt-eyebrow"),
            ("web/assets/host-brief.css", "#hostBrief .kt-brief-mark"),
            ("web/assets/kickoff.css", ".eyebrow"),
            ("web/assets/minutes-doc.css", ".md-eyebrow"),
            ("web/assets/meeting-agenda-desk.css", ".meeting-agenda small"),
            ("web/assets/meeting-agenda-desk.css", ".meeting-agenda .ma-kicker"),
            ("web/assets/meeting-agenda-desk.css", ".meeting-agenda .ma-next"),
            ("web/assets/meeting-agenda-desk.css", ".meeting-agenda .ma-top [data-v=summary]"),
            ("web/index.html", ".cd-eyebrow"),
            ("web/assets/stage-sidebar.css", ".ss-auto"),
            ("web/assets/stage-sidebar.css", ".ss-kind"),
        )
        for rel, selector in cases:
            values = font_px_values(text(rel), selector)
            with self.subTest(rel=rel, selector=selector):
                self.assertTrue(values, f"{rel} 缺少 {selector} 的字号声明")
                self.assertGreaterEqual(min(values), 12, f"{rel} {selector}")
        index = strip_comments(text("web/index.html"))
        self.assertNotRegex(
            index,
            r"\.kon-launcher[^{}]*\{[^{}]*font-size:\s*0(?:px)?\b",
            "index.html 的引导入口不能再用 font-size:0 隐藏文字",
        )


PROBE = r"""
() => {
  const px = v => parseFloat(v) || 0;
  const selectorOf = el => {
    let s = el.tagName.toLowerCase();
    if (el.id) return s + '#' + el.id;
    if (el.classList && el.classList.length) s += '.' + [...el.classList].slice(0, 3).join('.');
    return s;
  };
  const ownText = el => {
    let t = '';
    for (const n of el.childNodes) if (n.nodeType === 3) t += n.nodeValue;
    return t.replace(/\s+/g, ' ').trim();
  };
  const isVisible = el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    if (r.width <= 0 || r.height <= 0 || s.display === 'none' || s.visibility === 'hidden' || px(s.opacity) === 0) return false;
    if (el.checkVisibility && !el.checkVisibility({ opacityProperty: true, visibilityProperty: true, contentVisibilityAuto: true })) return false;
    return true;
  };
  const parse = s => {
    const m = s.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(',').map(Number);
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  };
  const lum = c => {
    const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  };
  const blend = (top, bot) => ({
    r: top.r * top.a + bot.r * (1 - top.a),
    g: top.g * top.a + bot.g * (1 - top.a),
    b: top.b * top.a + bot.b * (1 - top.a), a: 1,
  });
  const contrastInfo = el => {
    const fgRaw = parse(getComputedStyle(el).color);
    if (!fgRaw) return null;
    const chain = [];
    for (let cur = el; cur; cur = cur.parentElement) {
      const c = parse(getComputedStyle(cur).backgroundColor);
      if (c && c.a > 0) chain.push(c);
    }
    let bg = { r: 255, g: 255, b: 255, a: 1 };
    for (const c of chain.reverse()) bg = blend(c, bg);
    const fg = blend(fgRaw, bg);
    const l1 = lum(fg), l2 = lum(bg);
    return Math.round((((Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)) * 100)) / 100;
  };
  const zeroVisible = [];
  const collect = (visibleOnly) => {
    const items = [];
    for (const el of document.querySelectorAll('body *')) {
      if (/^(script|style|noscript|iframe|template|meta|link)$/i.test(el.tagName)) continue;
      if (el.closest('template')) continue;
      const t = ownText(el);
      const ph = el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' ? (el.getAttribute('placeholder') || '').trim() : '';
      const sel = el.tagName === 'SELECT' && el.options.length ? (el.options[el.selectedIndex] || el.options[0]).text : '';
      const val = el.tagName === 'INPUT' && el.value ? el.value : '';
      const pseudo = [];
      for (const p of ['::before', '::after']) {
        let c = '';
        try { c = getComputedStyle(el, p).content || ''; } catch (e) {}
        if (!c || c === 'none' || c === 'normal') continue;
        const raw = c.replace(/^["']|["']$/g, '').trim();
        if (!raw) continue;
        const cp = raw.codePointAt(0);
        if (cp >= 0xE000 && cp <= 0xF8FF) continue;
        pseudo.push(raw);
      }
      const samples = [];
      if (t) samples.push(t);
      if (ph) samples.push(ph);
      if (sel) samples.push(sel);
      if (val) samples.push(val);
      for (const p of pseudo) samples.push(p);
      if (!samples.length) continue;
      const vis = isVisible(el);
      if (visibleOnly && !vis) continue;
      const size = px(getComputedStyle(el).fontSize);
      if (size === 0) {
        if (visibleOnly && vis) zeroVisible.push({ sel: selectorOf(el), text: samples[0].slice(0, 48) });
        continue;
      }
      if (!(size < 11.999)) continue;
      const cs = getComputedStyle(el);
      const classes = [...el.classList];
      items.push({
        sel: selectorOf(el), cls: String(el.className || '').slice(0, 60),
        tag: el.tagName.toLowerCase(), text: samples[0].slice(0, 48), size,
        uppercase: cs.textTransform === 'uppercase', ariaHidden: el.getAttribute('aria-hidden') === 'true',
        allCaps: samples[0] === samples[0].toUpperCase() && /[A-Z]/.test(samples[0]),
        letterSpacing: cs.letterSpacing,
        contrast: contrastInfo(el), decor: classes.some(c => DECOR_LIST.includes(c)),
      });
    }
    return items;
  };
  document.querySelectorAll('details').forEach(d => { d.open = true; });
  const docW = document.documentElement.scrollWidth;
  const cliW = document.documentElement.clientWidth;
  return {
    visible: collect(true),
    potential: collect(false),
    zeroVisible,
    overflow: docW - cliW,
  };
}
""".replace("DECOR_LIST", json.dumps(list(DECOR_CLASSES)))


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def handle_error(self, request, client_address):
        pass

    def copyfile(self, source, outputfile):
        try:
            super().copyfile(source, outputfile)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass


class MinFontBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(WEB)))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    @staticmethod
    def _mock_after_meeting(page):
        def minutes(route):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True,
                "data": {
                    "markdown": "# 周会纪要\n\n## 摘要\n\n- 项目进度正常。\n\n## 待办\n\n1. 下周三前给出报价。\n",
                    "meeting": {
                        "title": "周会",
                        "started_at": "2026-12-15T09:00:00+08:00",
                        "ended_at": "2026-12-15T10:00:00+08:00",
                        "host": "严文会",
                    },
                    "translation_unavailable": True,
                },
            }, ensure_ascii=False))

        def missing(route):
            route.fulfill(status=404, content_type="application/json", body='{"ok": false}')

        page.route("**/api/public/minutes/*/deck/*", missing)
        page.route("**/api/public/minutes/*/deck", missing)
        page.route("**/api/public/minutes/*/recording", missing)
        page.route("**/api/public/minutes/*", minutes)

    def _open(self, name, width, height, theme):
        context = self.browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        if name == "after-meeting.html":
            self._mock_after_meeting(page)
        url = self.base_url + "/" + name
        if name == "after-meeting.html":
            url += "?t=demotoken"
        page.goto(url, wait_until="domcontentloaded")
        page.evaluate(
            "t => { localStorage.setItem('kunyu_theme', t);"
            " document.documentElement.setAttribute('data-theme', t); }", theme)
        page.wait_for_timeout(450)
        return context, page, errors

    def _scan(self, page):
        probe = page.evaluate(PROBE)
        fails = [it for it in probe["visible"] if not it["decor"]]
        potential = [it for it in probe["potential"] if not it["decor"]]
        offenders = [
            f"{it['tag']}#{it['id']}.{it['cls']} {it['size']}px {it['text']!r}"
            for it in fails
        ]
        potential_offenders = [
            f"{it['tag']}#{it['id']}.{it['cls']} {it['size']}px {it['text']!r}"
            for it in potential
        ]
        decor = [it for it in probe["potential"] if it["decor"]]
        bad_decor = [
            f"{it['sel']} {it['size']}px uppercase={it['uppercase']} aria-hidden={it['ariaHidden']} spacing={it['letterSpacing']} contrast={it['contrast']}"
            for it in decor
            if not (it["uppercase"] or it["ariaHidden"] or (it["allCaps"] and it["letterSpacing"] != "normal"))
        ]
        return probe, offenders, potential_offenders, bad_decor, decor

    def _assert_page(self, name, width, height, theme):
        context, page, errors = self._open(name, width, height, theme)
        try:
            if name == "manage.html":
                tabs = page.evaluate("document.querySelectorAll('.kt-tab').length")
                offenders, potential, bad_decor, overflow = [], [], [], 0
                for i in range(tabs):
                    page.evaluate(
                        "i => document.querySelectorAll('.kt-tab')[i].click()", i)
                    probe, cur_off, cur_pot, cur_bad, _decor = self._scan(page)
                    offenders += cur_off
                    potential += cur_pot
                    bad_decor += cur_bad
                    overflow = max(overflow, probe["overflow"])
                self.assertEqual([], offenders, f"{name} {width}x{height} {theme}")
                self.assertEqual([], potential, f"{name} {width}x{height} {theme}")
                self.assertEqual([], bad_decor, f"{name} {width}x{height} {theme}")
                self.assertEqual(0, overflow, f"{name} {width}x{height} {theme}")
                self.assertEqual([], errors, f"{name} {width}x{height} {theme}")
                return
            probe, offenders, potential, bad_decor, _decor = self._scan(page)
            self.assertEqual([], offenders, f"{name} {width}x{height} {theme}")
            self.assertEqual([], potential, f"{name} {width}x{height} {theme}")
            self.assertEqual([], bad_decor, f"{name} {width}x{height} {theme}")
            self.assertEqual(0, probe["overflow"], f"{name} {width}x{height} {theme}")
            self.assertEqual([], errors, f"{name} {width}x{height} {theme}")
        finally:
            context.close()

    def test_all_scoped_pages_390_and_1440_dark_light(self):
        for name in PAGES:
            for width, height in ((390, 844), (1440, 900)):
                for theme in ("dark", "light"):
                    with self.subTest(page=name, viewport=f"{width}x{height}", theme=theme):
                        self._assert_page(name, width, height, theme)

    def test_reopened_459_five_pages_zero_sub_12_text(self):
        """#459 复开：5 页在手机上不再有 <12px（含 0px）的可见文字，装饰眉标也不例外。"""
        for name in STRICT_PAGES:
            for width, height in ((390, 844), (1440, 900)):
                for theme in ("dark", "light"):
                    with self.subTest(page=name, viewport=f"{width}x{height}", theme=theme):
                        context, page, errors = self._open(name, width, height, theme)
                        try:
                            if name == "index.html":
                                page.evaluate("() => { if (typeof openCaptionDrawer === 'function') openCaptionDrawer(); }")
                                page.wait_for_timeout(250)
                            if name == "minutes.html":
                                page.evaluate(
                                    "() => document.getElementById('paperBody').replaceChildren("
                                    "window.renderMinutesMarkdown('# 周会纪要\\n\\n## 摘要\\n\\n- 进度正常。\\n',"
                                    " { view: 'summary' }))")
                            probe = page.evaluate(PROBE)
                            offenders = [
                                f"{it['tag']}#{it['id']}.{it['cls']} {it['size']}px {it['text']!r}"
                                for it in probe["visible"]
                            ] + [
                                f"{it['sel']} 0px {it['text']!r}" for it in probe["zeroVisible"]
                            ]
                            self.assertEqual([], offenders, f"{name} {width}x{height} {theme}")
                            self.assertEqual(0, probe["overflow"], f"{name} {width}x{height} {theme}")
                            self.assertEqual([], errors, f"{name} {width}x{height} {theme}")
                        finally:
                            context.close()

    def test_after_meeting_invalid_link_state_390(self):
        for theme in ("dark", "light"):
            with self.subTest(theme=theme):
                page = self.browser.new_page(viewport={"width": 390, "height": 844})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(self.base_url + "/after-meeting.html", wait_until="domcontentloaded")
                page.evaluate(
                    "t => { localStorage.setItem('kunyu_theme', t);"
                    " document.documentElement.setAttribute('data-theme', t); }", theme)
                page.wait_for_timeout(450)
                probe, offenders, potential, bad_decor, _decor = self._scan(page)
                self.assertEqual([], offenders, theme)
                self.assertEqual([], potential, theme)
                self.assertEqual([], bad_decor, theme)
                self.assertEqual(0, probe["overflow"], theme)
                self.assertEqual([], errors, theme)
                page.close()


if __name__ == "__main__":
    unittest.main()
