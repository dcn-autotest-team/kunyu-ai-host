"""#523 回归：motion-demo / studio-demo 的 12px 字号下限。

两页共用 console.css，很多小字来自共享样式与运行期事件日志，因此用
demo-font-floor.js 只抬实际 <12px 的文本宿主；本用例在真实 Chromium 里
按 390/1440 × 深/浅扫描可见文本，要求 <12=0、0px=0、无横向溢出。
"""
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"
PAGES = ("motion-demo.html", "studio-demo.html")
VIEWPORTS = ((390, 844), (1440, 900))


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


PROBE = r"""
() => {
  const px = v => parseFloat(v) || 0;
  const visible = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    if (r.width <= 0 || r.height <= 0) return false;
    if (s.display === 'none' || s.visibility === 'hidden' || px(s.opacity) === 0) return false;
    if (el.checkVisibility && !el.checkVisibility({opacityProperty:true, visibilityProperty:true})) return false;
    return true;
  };
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node, min = 999, sub = 0, zero = 0, bad = [];
  while ((node = walker.nextNode())) {
    if (!node.nodeValue.trim()) continue;
    const el = node.parentElement;
    if (!el || !visible(el)) continue;
    const size = px(getComputedStyle(el).fontSize);
    if (!size) { zero++; continue; }
    min = Math.min(min, size);
    if (size < 12) { sub++; bad.push([node.nodeValue.trim().slice(0,30), size, el.tagName, el.className]); }
  }
  return {
    min, sub, zero, bad: bad.slice(0, 8),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    floorScript: !!document.querySelector('script[src*="demo-font-floor"]'),
    floorApi: typeof window.__demoFontFloorScan,
  };
}
"""


class DemoFont523StaticTest(unittest.TestCase):
    def test_pages_load_floor_and_have_no_direct_sub12_declarations(self):
        import re
        for name in PAGES:
            html = (WEB / name).read_text(encoding="utf-8")
            self.assertIn('demo-font-floor.js', html, name)
        for css_name in ("motion-demo.css", "studio-demo.css"):
            css = (WEB / "assets" / css_name).read_text(encoding="utf-8")
            for value in re.findall(r"font-size:\s*([0-9.]+)px", css):
                self.assertGreaterEqual(float(value), 12.0, f"{css_name} {value}px")


class DemoFont523BrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(WEB)))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def test_both_pages_zero_sub12_all_viewports_and_themes(self):
        for name in PAGES:
            for width, height in VIEWPORTS:
                for theme in ("dark", "light"):
                    with self.subTest(page=name, viewport=f"{width}x{height}", theme=theme):
                        context = self.browser.new_context(viewport={"width": width, "height": height})
                        page = context.new_page()
                        try:
                            page.goto(self.base + "/" + name, wait_until="domcontentloaded")
                            page.evaluate(
                                "t => { localStorage.setItem('kunyu_theme', t);"
                                " document.documentElement.setAttribute('data-theme', t); }", theme)
                            page.wait_for_function("() => window.__demoFontFloorScan")
                            page.wait_for_timeout(900)
                            r = page.evaluate(PROBE)
                            self.assertEqual(0, r["sub"], f"{name} {width}x{height} {theme}: {r['bad']}")
                            self.assertEqual(0, r["zero"], name)
                            self.assertGreaterEqual(r["min"], 12, name)
                            self.assertEqual(0, r["overflow"], name)
                            self.assertTrue(r["floorScript"], name)
                        finally:
                            context.close()


if __name__ == "__main__":
    unittest.main()
