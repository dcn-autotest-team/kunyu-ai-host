"""#597 回归：motion-demo / studio-demo 的正文对比度下限。

浅色主题曾有 42 处文字压在近宋底上最低到 1.02:1（动效页缺少 --s-* 映射），
演播室页三个概念块又把面板固定成深色。本用例在真实 Chromium 里按
390/1440 × 深/浅扫描“纯色底上的可见文字”，要求 <4.5:1 = 0，无横向溢出。
渐变/图片底上的文字（横幅、监视器画面、PGM 标记）不在本用例范围内。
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
  const rgba = s => {
    const m = s.match(/rgba?\(([^)]+)\)/);
    if (!m) return [0, 0, 0, 0];
    const p = m[1].split(/[,\s\/]+/).filter(Boolean).map(Number);
    return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
  };
  const over = (fg, bg) => [
    fg[0] * fg[3] + bg[0] * (1 - fg[3]),
    fg[1] * fg[3] + bg[1] * (1 - fg[3]),
    fg[2] * fg[3] + bg[2] * (1 - fg[3]),
  ];
  const lum = c => {
    const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
    return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]);
  };
  const ratio = (a, b) => {
    const x = lum(a), y = lum(b);
    return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
  };
  const visible = el => {
    const st = getComputedStyle(el), r = el.getBoundingClientRect();
    if (st.display === 'none' || st.visibility === 'hidden' || px(st.opacity) === 0) return false;
    if (el.checkVisibility && !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return false;
    return r.width >= 1 && r.height >= 1;
  };
  /* 从 html 往下合成底色；body/html 的页面渐变忽略，其余渐变/图片底返回 null 跳过。 */
  const base = el => {
    const chain = [];
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) chain.push(e);
    chain.reverse();
    let bg = [255, 255, 255], alpha = 1;
    for (const e of chain) {
      const st = getComputedStyle(e);
      if (st.backgroundImage !== 'none' && e !== document.body && e !== document.documentElement) return null;
      const c = rgba(st.backgroundColor), o = px(st.opacity);
      if (c[3] > 0) bg = over([c[0], c[1], c[2], c[3] * o], bg);
      alpha *= o;
    }
    return { bg, alpha };
  };
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node, min = 99, low = 0, bad = [], scanned = 0;
  while ((node = walker.nextNode())) {
    if (!node.nodeValue.trim()) continue;
    const el = node.parentElement;
    if (!el || !visible(el)) continue;
    const b = base(el);
    if (!b) continue;
    scanned++;
    const c = rgba(getComputedStyle(el).color);
    const r = ratio(over([c[0], c[1], c[2], c[3] * b.alpha], b.bg), b.bg);
    min = Math.min(min, r);
    if (r < 4.5) {
      low++;
      bad.push([node.nodeValue.trim().slice(0, 24), Math.round(r * 100) / 100,
                el.tagName, String(el.className).slice(0, 24)]);
    }
  }
  return {
    min: Math.round(min * 100) / 100, low, scanned, bad: bad.slice(0, 8),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}
"""


class DemoContrast597BrowserTest(unittest.TestCase):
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

    def test_solid_background_text_meets_aa(self):
        for name in PAGES:
            for width, height in VIEWPORTS:
                for theme in ("light", "dark"):
                    with self.subTest(page=name, viewport=f"{width}x{height}", theme=theme):
                        context = self.browser.new_context(
                            viewport={"width": width, "height": height},
                            color_scheme=theme, reduced_motion="reduce")
                        page = context.new_page()
                        try:
                            page.goto(f"{self.base}/{name}?theme={theme}", wait_until="load")
                            page.wait_for_timeout(700)
                            self.assertEqual(theme,
                                             page.evaluate("document.documentElement.getAttribute('data-theme')"))
                            r = page.evaluate(PROBE)
                            self.assertEqual(0, r["low"], f"{name} {width}x{height} {theme}: {r['bad']}")
                            self.assertGreaterEqual(r["min"], 4.5, f"{name} {width}x{height} {theme}")
                            self.assertEqual(0, r["overflow"], name)
                        finally:
                            context.close()


if __name__ == "__main__":
    unittest.main()
