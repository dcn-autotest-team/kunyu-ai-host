"""#458 回归：桌面档（1440）命中区 ≥44×44，移动档（390）不回退。

静态部分断言共享基线与各页 CSS 的存在；浏览器部分用本地静态服务器 + Playwright
在 1440x900（深/浅）与 390x844 下扫描真实命中区。静态服务器没有业务 API，
只忽略 404 资源噪声，页面脚本错误仍算失败。
"""
import re
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
HOST_WEB = ROOT / "event_host" / "web"
BASELINE = "web/assets/touch-baseline.css"

# 1440 断言 0 个 <24；除会议议程页的原生复选框（24×24，真实点击目标是 44px 的 label）
# 外，也断言 0 个 <44。
PAGES = (
    "index.html",
    "manage.html",
    "host.html",
    "console-next.html",
    "voice_ab.html",
    "minutes.html",
    "history.html",
    "kickoff.html",
    "meeting-agenda.html",
    "console-rehearsal.html",
    "studio-demo.html",
    "event/console.html",
)

# 390 上这些页面 #458 之后必须保持 0 个 <44（会议议程页的原生复选框除外）。
MOBILE_CLEAN = (
    "index.html",
    "manage.html",
    "host.html",
    "console-next.html",
    "voice_ab.html",
    "minutes.html",
    "history.html",
    "kickoff.html",
    "console-rehearsal.html",
    "studio-demo.html",
    "event/console.html",
)

CHECKBOX_EXCEPTION = ("meeting-agenda.html", "agendaAudio")

HIT_PROBE = """
() => {
  // 展开 details：折叠状态的内容不算“可见”，但展开后必须同样达标。
  document.querySelectorAll('details').forEach(d => { d.open = true; });
  const items = [];
  document.querySelectorAll(
    'button, a[href], input:not([type="hidden"]), select, textarea, summary, ' +
    'audio[controls], [role="button"], [tabindex]:not([tabindex="-1"])'
  ).forEach(el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    if (r.width <= 0 || r.height <= 0 || s.display === 'none' || s.visibility === 'hidden') return;
    if (el.checkVisibility && !el.checkVisibility({checkOpacity: false, checkVisibilityCSS: true})) return;
    let hitW = r.width, hitH = r.height;
    try {
      const after = getComputedStyle(el, '::after');
      if (after && after.content && after.content !== 'none') {
        const w = parseFloat(after.width), h = parseFloat(after.height);
        if (!isNaN(w) && w > hitW) hitW = w;
        if (!isNaN(h) && h > hitH) hitH = h;
      }
    } catch (e) {}
    items.push({
      tag: el.tagName.toLowerCase(), id: el.id || '', cls: String(el.className || '').slice(0, 40),
      w: Math.round(r.width * 10) / 10, h: Math.round(r.height * 10) / 10,
      hitW: Math.round(hitW * 10) / 10, hitH: Math.round(hitH * 10) / 10,
      label: (el.getAttribute('aria-label') || el.getAttribute('title') || el.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 24),
    });
  });
  return {
    items,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}
"""

# #458 复检：avatar.html 的「返回形象管理」与「高级参数 (可选)」是 21px 高的
# 行内文字链接。命中盒用 padding-block 外扩到 45px，再用负外边距抵消；
# 这里同时量文字自身矩形，确认字号/位置与撤掉 .kt-touch-link 时一致。
AVATAR_LINKS_PROBE = """
() => {
  const back = Array.from(document.querySelectorAll('a'))
    .find(a => a.textContent.trim() === '返回形象管理');
  const adv = Array.from(document.querySelectorAll('a'))
    .find(a => a.textContent.includes('高级参数'));
  const box = el => {
    const b = el.getBoundingClientRect();
    return {x: b.x, y: b.y, w: b.width, h: b.height};
  };
  const textBox = el => {
    const range = document.createRange();
    const node = Array.from(el.childNodes).find(n => n.nodeType === 3 && n.textContent.trim());
    range.selectNodeContents(node || el);
    const b = range.getBoundingClientRect();
    return {x: b.x, y: b.y, w: b.width, h: b.height};
  };
  const snapshot = () => ({
    backBox: box(back), advBox: box(adv),
    backText: textBox(back), advText: textBox(adv),
    navH: document.querySelector('nav').offsetHeight,
    advRowH: adv.parentElement.offsetHeight,
    submit: box(document.getElementById('submitBtn')),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  });
  const fixed = snapshot();
  back.classList.remove('kt-touch-link');
  adv.classList.remove('kt-touch-link');
  const plain = snapshot();
  back.classList.add('kt-touch-link');
  adv.classList.add('kt-touch-link');
  return {fixed, plain};
}
"""


def page_path(rel):
    if rel.startswith("event/"):
        return HOST_WEB / rel[len("event/"):]
    return WEB / rel


def text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def css_no_comments(html):
    css = "\n".join(m.group(1) for m in re.finditer(r"<style[^>]*>(.*?)</style>", html, re.S))
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


class DesktopTouchBaselineStaticTest(unittest.TestCase):
    def test_touched_pages_load_the_shared_baseline(self):
        for rel in PAGES:
            with self.subTest(page=rel):
                self.assertIn("/assets/touch-baseline.css", page_path(rel).read_text(encoding="utf-8"))

    def test_baseline_has_desktop_44px_layer(self):
        css = re.sub(r"/\*.*?\*/", "", text(BASELINE), flags=re.S)
        self.assertRegex(css, r"@media\s*\(min-width:\s*821px\)")
        # 页头/工具条上的共用控件 + 共享顶栏触发按钮
        self.assertIn("#kunyuCmdTrigger", css)
        self.assertIn("#kunyuThemeToggle", css)
        self.assertRegex(css, r"\.kt-page-link")
        self.assertRegex(css, r"\.hist-btn")
        self.assertRegex(css, r"\.quiet")
        self.assertIn("width: max(44px, 100%)", css)
        self.assertIn("height: max(44px, 100%)", css)

    def test_named_offenders_have_real_44px_hit_areas(self):
        # host：会议资料/上一场纪要里的文字按钮与来源按钮
        host = text("web/host.html")
        self.assertRegex(host, r"\.kt-link-btn\s*\{[^}]*padding:\s*13px 10px")
        self.assertRegex(host, r"\.kt-link-btn\s*\{[^}]*margin:\s*-13px -10px")
        brief = text("web/assets/host-brief.css")
        self.assertRegex(brief, r"@media\s*\(min-width:\s*821px\)[\s\S]{0,200}\.kt-brief-source\s*\{[^}]*padding-block:\s*13px")
        # manage：页脚「打开编导台」
        self.assertRegex(text("web/manage.html"), r"a\.ms-auto\s*\{[^}]*min-height:\s*44px")
        # console-next：说明行里的「打开完整工作区」
        self.assertIn(".kt-btn, .kt-link", text(BASELINE))
        # voice_ab：页头三个文字入口
        voice = text("web/voice_ab.html")
        self.assertRegex(voice, r"\.page-links a\s*\{[^}]*min-width:\s*44px[^}]*min-height:\s*44px")
        self.assertRegex(voice, r"\.page-links a\s*\{[^}]*padding-inline:\s*13px[^}]*margin-inline:\s*-13px")
        # minutes：目录空态「打开主持页」
        self.assertRegex(text("web/minutes.html"), r"\.rail-empty a\s*\{[^}]*padding-block:\s*14px")

    def test_form_controls_and_pager_reach_44_where_visual_growth_is_safe(self):
        # index：搜索框与轮播圆点
        index = text("web/index.html")
        self.assertRegex(index, r"#captionSearch\s*\{[^}]*height:\s*44px")
        self.assertRegex(index, r"\.cover-dot\s*\{[^}]*width:\s*44px[^}]*height:\s*44px")
        # console-next/console：模板名输入框
        self.assertRegex(text("web/console-next.html"), r"#templateName\s*\{[^}]*min-height:\s*44px")
        # voice_ab：下拉框与音频控件
        self.assertRegex(text("web/voice_ab.html"), r"\.ab-tools select, \.ab-player audio\s*\{[^}]*min-height:\s*44px")
        # history/minutes：筛选框
        self.assertRegex(text("web/history.html"), r"#qInput, #dateInput\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(text("web/minutes.html"), r"\.rail-search input\s*\{[^}]*height:\s*44px")
        # host：议程标题（透明输入框加高后用负外边距抵消）
        self.assertRegex(text("web/host.html"), r"#agendaList \.kt-agenda-title\s*\{[^}]*height:\s*44px[^}]*margin-block:\s*-6px")

    def test_meeting_agenda_checkbox_uses_44px_label_target(self):
        css = text("web/assets/meeting-agenda-page.css")
        self.assertRegex(css, r"\.agenda-audio label\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(css, r"\.agenda-audio input\s*\{[^}]*width:\s*24px[^}]*height:\s*24px")
        # 议程式按钮与列表行
        desk = text("web/assets/meeting-agenda-desk.css")
        self.assertRegex(desk, r"@media \(min-width: 821px\)[\s\S]{0,400}\.meeting-agenda button\s*\{[^}]*position:\s*relative")

    def test_avatar_text_links_use_scoped_44px_hit_area(self):
        # 复检只涉及 avatar.html 这两处；新增的类按页面作用域命名，不动共享组件
        avatar = text("web/avatar.html")
        self.assertRegex(avatar, r"\.kt-touch-link\s*\{[^}]*padding-block:\s*12px[^}]*margin-block:\s*-12px")
        self.assertRegex(avatar, r'class="[^"]*kt-touch-link[^"]*">返回形象管理</a>')
        self.assertRegex(avatar, r'class="[^"]*kt-touch-link[^"]*"\s+data-bs-toggle="collapse"')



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

    def translate_path(self, path):
        rel = path.split("?", 1)[0].split("#", 1)[0].lstrip("/")
        if rel.startswith("event/"):
            return str(HOST_WEB / rel[len("event/"):])
        for cand in (WEB / rel, ROOT / rel):
            if cand.is_file():
                return str(cand)
        return str(WEB / rel)


class DesktopTouchBaselineBrowserTest(unittest.TestCase):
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

    def assert_small(self, page_name, probe, hard_only=False):
        offenders = []
        for item in probe["items"]:
            if hard_only and item["hitW"] >= 24 and item["hitH"] >= 24:
                continue
            if item["hitW"] < 44 or item["hitH"] < 44:
                offenders.append(
                    f"{page_name} {item['tag']}#{item['id']}.{item['cls']} "
                    f"{item['w']}x{item['h']}->{item['hitW']}x{item['hitH']} {item['label']}"
                )
        self.assertEqual([], offenders)

    def test_1440_no_hard_small_targets_and_no_overflow(self):
        for page_name in PAGES:
            for theme in ("dark", "light"):
                with self.subTest(page=page_name, theme=theme):
                    context = self.browser.new_context(viewport={"width": 1440, "height": 900})
                    page = context.new_page()
                    page.set_default_timeout(10000)
                    errors = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.goto(self.base_url + "/" + page_name, wait_until="domcontentloaded")
                    page.evaluate(
                        "t => { localStorage.setItem('kunyu_theme', t);"
                        " document.documentElement.setAttribute('data-theme', t); }", theme)
                    page.wait_for_timeout(350)
                    probe = page.evaluate(HIT_PROBE)
                    try:
                        # 0 个 <24 —— 硬门槛
                        self.assert_small(page_name, probe, hard_only=True)
                        # 允许的原生复选框例外：24×24 命中盒 + 44px label
                        small = [
                            it for it in probe["items"]
                            if it["hitW"] < 44 or it["hitH"] < 44
                        ]
                        if page_name == CHECKBOX_EXCEPTION[0]:
                            small = [it for it in small if it["id"] != CHECKBOX_EXCEPTION[1]]
                            checkbox = next(
                                it for it in probe["items"] if it["id"] == CHECKBOX_EXCEPTION[1])
                            self.assertEqual((24, 24), (checkbox["hitW"], checkbox["hitH"]))
                        self.assertEqual([], [
                            f"{it['tag']}#{it['id']}.{it['cls']} {it['w']}x{it['h']}"
                            for it in small
                        ])
                        self.assertEqual(0, probe["overflow"])
                        self.assertEqual([], errors)
                    finally:
                        context.close()

    def test_390_keeps_no_hard_small_targets_and_no_overflow(self):
        for page_name in PAGES:
            with self.subTest(page=page_name):
                context = self.browser.new_context(viewport={"width": 390, "height": 844})
                page = context.new_page()
                page.set_default_timeout(10000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(self.base_url + "/" + page_name, wait_until="domcontentloaded")
                page.wait_for_timeout(350)
                probe = page.evaluate(HIT_PROBE)
                try:
                    self.assert_small(page_name, probe, hard_only=True)
                    if page_name in MOBILE_CLEAN:
                        self.assert_small(page_name, probe)
                    self.assertEqual(0, probe["overflow"])
                    self.assertEqual([], errors)
                finally:
                    context.close()

    def test_avatar_text_links_hit_44_at_1440_and_390_without_layout_shift(self):
        for width, height in ((1440, 900), (390, 844)):
            for theme in ("dark", "light"):
                with self.subTest(viewport=f"{width}x{height}", theme=theme):
                    context = self.browser.new_context(viewport={"width": width, "height": height})
                    page = context.new_page()
                    page.set_default_timeout(10000)
                    errors = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.goto(self.base_url + "/avatar.html", wait_until="domcontentloaded")
                    page.evaluate(
                        "t => { localStorage.setItem('kunyu_theme', t);"
                        " document.documentElement.setAttribute('data-theme', t); }", theme)
                    page.wait_for_timeout(350)
                    probe = page.evaluate(AVATAR_LINKS_PROBE)
                    try:
                        fixed, plain = probe["fixed"], probe["plain"]
                        for name in ("backBox", "advBox"):
                            self.assertGreaterEqual(fixed[name]["w"], 44, name)
                            self.assertGreaterEqual(fixed[name]["h"], 44, name)
                        # 视觉不动：文字自身矩形与撤掉 .kt-touch-link 后逐像素一致
                        self.assertEqual(plain["backText"], fixed["backText"])
                        self.assertEqual(plain["advText"], fixed["advText"])
                        # 排版不动：页头高度、高级参数行高、提交按钮位置不变
                        self.assertEqual(plain["navH"], fixed["navH"])
                        self.assertEqual(plain["advRowH"], fixed["advRowH"])
                        self.assertEqual(plain["submit"], fixed["submit"])
                        self.assertEqual(0, fixed["overflow"])
                        self.assertEqual([], errors)
                    finally:
                        context.close()


if __name__ == "__main__":
    unittest.main()
