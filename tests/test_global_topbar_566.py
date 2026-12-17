"""#566 回归：1440 桌面档全局顶栏与首页控件真实命中盒 ≥44×44。

用本地静态服务器 + 真 Chromium 读 DOMRect（不算伪元素外扩），覆盖深/浅两套主题；
390 档只断言不横向溢出，避免移动档回退。
"""
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
PAGES = ("index.html", "manage.html", "host.html", "avatar.html", "console-rehearsal.html")
TOPBAR_PAGES = ("index.html", "manage.html", "host.html", "avatar.html")
TOPBAR = "#kunyuCmdTrigger, #kunyuThemeToggle"
EXTRA = {
    "index.html": ".brand, #homeVoiceStart, #manageTrigger, .kon-launcher, .cd-close, .cover-dot",
    "host.html": ".kon-launcher",
    "avatar.html": ".btn-outline-custom, #modelSelect",
}

RECTS = """
(sel) => [...document.querySelectorAll(sel)].filter(el => {
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  if (!el.checkVisibility) return true;
  return el.checkVisibility({checkOpacity: false, checkVisibilityCSS: true});
}).map(el => {
  const r = el.getBoundingClientRect();
  return {
    sel: (el.id ? '#' + el.id : el.className || el.tagName),
    w: Math.round(r.width * 10) / 10,
    h: Math.round(r.height * 10) / 10,
  };
})
"""


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class GlobalTopbar566Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        handler = partial(QuietHandler, directory=str(WEB))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()

    def _open(self, theme, width, page):
        ctx = self.browser.new_context(viewport={"width": width, "height": 900 if width > 400 else 844})
        ctx.add_init_script(f"localStorage.setItem('kunyu_theme','{theme}')")
        pg = ctx.new_page()
        errors = []
        pg.on("pageerror", lambda exc: errors.append(str(exc)))
        pg.goto(f"{self.base}/{page}", wait_until="load")
        pg.wait_for_timeout(800)
        return ctx, pg, errors

    def test_1440_topbar_and_home_controls_reach_44(self):
        for theme in ("dark", "light"):
            for page in PAGES:
                ctx, pg, errors = self._open(theme, 1440, page)
                try:
                    with self.subTest(theme=theme, page=page):
                        self.assertEqual(errors, [])
                        overflow = pg.evaluate(
                            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
                        )
                        self.assertEqual(overflow, 0, "1440 出现横向溢出")
                        if page in TOPBAR_PAGES:
                            tops = pg.evaluate(RECTS, TOPBAR)
                            self.assertEqual(len(tops), 2, "共享顶栏两枚按钮应出现")
                            for item in tops:
                                self.assertGreaterEqual(item["w"], 44, item)
                                self.assertGreaterEqual(item["h"], 44, item)
                        sel = EXTRA.get(page)
                        if sel:
                            for item in pg.evaluate(RECTS, sel):
                                self.assertGreaterEqual(item["w"], 44, item)
                                self.assertGreaterEqual(item["h"], 44, item)
                finally:
                    ctx.close()

    def test_390_has_no_horizontal_overflow(self):
        for page in PAGES:
            ctx, pg, _ = self._open("dark", 390, page)
            try:
                with self.subTest(page=page):
                    overflow = pg.evaluate(
                        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
                    )
                    self.assertEqual(overflow, 0, "390 出现横向溢出")
            finally:
                ctx.close()


if __name__ == "__main__":
    unittest.main()
