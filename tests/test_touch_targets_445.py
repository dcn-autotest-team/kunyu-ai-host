"""#445 回归：/tts/voice.html 的 44px 命中区、12px 字号下限与交互不回退。

静态部分只用文件断言；浏览器部分用本地静态服务器 + Playwright 模拟音色服务，
不接触真实 TTS/网关数据（删除一律在确认框取消）。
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
PAGE = "web/tts/voice.html"

VOICES = {
    "voices": ["zh_meet_f03", "zh_meet_m02"],
    "uploaded_voices": [
        {"name": "my_custom_voice", "ref_text": "这是参考文本的转录", "created_at": 1765000000},
        {"name": "克隆音色二", "speaker_description": "温暖的女声旁白", "created_at": 1765200000},
    ],
}

# 页面上所有可见可点元素；共享顶栏的 38px 命令面板/主题按钮属于 theme.js，
# 不归本页 CSS 管，桌面档不参与断言（390 下它们本来就被共享样式放大到 44）。
HIT_PROBE = """
(excludeShared) => {
  const shared = new Set(['kunyuCmdTrigger', 'kunyuThemeToggle']);
  const bad = [];
  const small = [];
  document.querySelectorAll('button, a[href], input:not([type="hidden"]), select, textarea, summary, audio[controls]').forEach(el => {
    if (excludeShared && shared.has(el.id)) return;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    if (r.width <= 0 || r.height <= 0 || s.display === 'none' || s.visibility === 'hidden') return;
    if (r.width < 44 || r.height < 44) bad.push({
      tag: el.tagName.toLowerCase(), id: el.id || '',
      w: Math.round(r.width), h: Math.round(r.height),
      label: (el.getAttribute('aria-label') || el.getAttribute('title') || el.textContent || '').trim().slice(0, 20),
    });
  });
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    const text = node.textContent.trim();
    if (!text) continue;
    const el = node.parentElement;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    if (r.width <= 0 || r.height <= 0 || s.display === 'none' || s.visibility === 'hidden') continue;
    const px = parseFloat(s.fontSize);
    if (px < 12) small.push({px, text: text.slice(0, 20), cls: String(el.className || '').slice(0, 30)});
  }
  return {bad, small};
}
"""


def page_html():
    return (ROOT / PAGE).read_text(encoding="utf-8")


def style_blocks(html):
    return "\n".join(m.group(1) for m in re.finditer(r"<style[^>]*>(.*?)</style>", html, re.S))


class VoiceTouchTargetStaticTest(unittest.TestCase):
    def test_page_loads_the_shared_touch_baseline(self):
        self.assertIn('/assets/touch-baseline.css', page_html())

    def test_buttons_inputs_and_nav_meet_44(self):
        html = page_html()
        self.assertRegex(html, r"\.btn-primary-custom,[\s\S]{0,300}min-height:\s*44px")
        self.assertRegex(html, r"\.navbar-brand\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(html, r"\.nav-sub-link\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(html, r"\.kt-header-actions > a\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(html, r"input\.form-control,[\s\S]{0,160}min-height:\s*44px")
        self.assertRegex(html, r"\.form-range\s*\{[\s\S]{0,60}height:\s*44px")
        self.assertRegex(html, r"\.form-switch \.form-check-input\s*\{[^}]*width:\s*44px")

    def test_row_actions_use_44px_hit_boxes(self):
        html = page_html()
        self.assertEqual(html.count('class="btn btn-sm voice-act tap-icon tap-tight"'), 2)
        self.assertIn('voice-act voice-act-danger tap-icon tap-tight', html)
        # 图标视觉尺寸不跟着放大；命中盒由 .tap-icon 提供。
        self.assertRegex(html, r"\.voice-act i\s*\{\s*font-size:\s*18px")

    def test_no_visible_text_below_12px(self):
        css = re.sub(r"/\*.*?\*/", "", style_blocks(page_html()), flags=re.S)
        offenders = []
        for block in re.finditer(r"\{([^{}]*)\}", css):
            for part in block.group(1).split(";"):
                found = re.match(r"\s*(font-size|font)\s*:\s*(?:\d+\s+)?(\d+(?:\.\d+)?)px", part)
                if found and 0 < float(found.group(2)) < 12:
                    offenders.append(part.strip())
        self.assertEqual([], offenders)


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def handle_error(self, request, client_address):
        pass


class VoiceTouchTargetBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(QuietHandler, directory=str(WEB))
        )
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

    def open_page(self, width, height):
        context = self.browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        page.set_default_timeout(8000)
        errors = []
        console_errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.route("**/v1/audio/**", lambda route: route.fulfill(
            json=VOICES, headers={"access-control-allow-origin": "*"}))
        page.goto(self.base_url + "/tts/voice.html", wait_until="load")
        page.locator("table.voice-table").wait_for()
        page.evaluate("document.fonts.ready")
        return context, page, errors, console_errors

    def test_390_all_controls_meet_44_and_text_meets_12(self):
        context, page, errors, console_errors = self.open_page(390, 844)
        try:
            probe = page.evaluate(HIT_PROBE, False)
            self.assertEqual([], probe["bad"])
            self.assertEqual([], probe["small"])
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth"), 390)
            # 表格自身也不能藏在滚动容器里横向溢出。
            self.assertEqual(page.evaluate(
                "() => { const c = document.querySelector('.voice-list-container');"
                " return c.scrollWidth - c.clientWidth; }"), 0)

            page.locator("tr:has(.badge-uploaded) button[title='选用此语音']").first.click()
            self.assertEqual(page.input_value("#synthVoice"), "my_custom_voice")

            rows = page.locator("table.voice-table tbody tr").count()
            page.locator("tr:has(.badge-uploaded) button[title='删除此语音']").first.click()
            dialog = page.locator("dialog.ma-confirm[open]")
            dialog.wait_for()
            self.assertEqual(dialog.locator("button[data-a=no]").text_content(), "取消")
            dialog.locator("button[data-a=no]").click()
            page.locator("dialog.ma-confirm[open]").wait_for(state="detached")
            self.assertEqual(page.locator("table.voice-table tbody tr").count(), rows)
            self.assertEqual(page.locator("#serverStatusText").text_content(), "已连接")
            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()

    def test_1440_no_overflow_and_desktop_layout_intact(self):
        context, page, errors, console_errors = self.open_page(1440, 900)
        try:
            self.assertEqual(page.evaluate(
                "() => document.documentElement.scrollWidth - innerWidth"), 0)
            self.assertEqual(page.evaluate(
                "() => { const c = document.querySelector('.voice-list-container');"
                " return c.scrollWidth - c.clientWidth; }"), 0)
            # 两列卡片仍在同一行，命中区放大没有把桌面网格挤成单列。
            left = page.locator(".col-lg-7").bounding_box()
            right = page.locator(".col-lg-5").bounding_box()
            self.assertEqual(round(left["y"]), round(right["y"]))
            self.assertGreater(right["x"], left["x"] + left["width"] - 1)
            probe = page.evaluate(HIT_PROBE, True)
            self.assertEqual([], probe["bad"])
            self.assertEqual([], probe["small"])
            self.assertEqual(errors, [])
            self.assertEqual(console_errors, [])
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
