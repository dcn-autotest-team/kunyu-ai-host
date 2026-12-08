"""Exercise the real motion demo in Chromium, intercepting all external I/O."""
import mimetypes
import os
from pathlib import Path
import unittest
from urllib.parse import unquote, urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"

@unittest.skipIf(sync_playwright is None, "Playwright is required")
class MotionDemoLayoutTest(unittest.TestCase):
    def test_primary_controls_visible_and_one_theme_logo(self):
        with sync_playwright() as pw:
            opt = {}
            if os.environ.get("KUNYU_TEST_CHROMIUM"):
                opt["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
            with pw.chromium.launch(headless=True, **opt) as browser:
                for width in (1440, 390, 320):
                    with self.subTest(width=width):
                        ctx = browser.new_context(viewport={"width": width, "height": 900},
                                                  service_workers="block")
                        try:
                            def intercept(route):
                                u = urlsplit(route.request.url)
                                p = (WEB / unquote(u.path.lstrip("/"))).resolve()
                                if u.hostname == "motion.test" and p.is_relative_to(WEB) and p.is_file():
                                    route.fulfill(body=p.read_bytes(), content_type=(
                                        mimetypes.guess_type(p.name)[0] or "application/octet-stream"))
                                else:
                                    route.fulfill(status=404, body="")
                            ctx.route("**/*", intercept)
                            page = ctx.new_page()
                            page.goto("https://motion.test/motion-demo.html", wait_until="load")
                            for mode in ("dark", "light"):
                                page.evaluate("t=>document.documentElement.dataset.theme=t", mode)
                                observed = page.evaluate("""() => {
                                    const el = document.documentElement, play = document.querySelector('#demoPlay').getBoundingClientRect();
                                    const logos = [...document.querySelectorAll('.demo-brand > img')].filter(e=>e.getClientRects().length);
                                    return {scroll: el.scrollWidth, width: el.clientWidth, right: play.right,
                                            logos: logos.map(x=>[x.className,Math.round(x.getBoundingClientRect().width)])};
                                }""")
                                self.assertLessEqual(observed["scroll"], width + 1, observed)
                                self.assertLessEqual(observed["right"], width, observed)
                                self.assertEqual(len(observed["logos"]), 1, observed)
                                self.assertIn("brand-logo--" + mode, observed["logos"][0][0])
                        finally:
                            ctx.close()
