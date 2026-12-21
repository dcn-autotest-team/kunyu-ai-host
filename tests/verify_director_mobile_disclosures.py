"""#722: a phone disclosure must reveal its controls above the fixed cue bar.

Run KUNYU_TEST_CHROMIUM=/path/to/chromium python tests/verify_director_mobile_disclosures.py.
The real dashboard is served locally by Playwright; no production site is used.
"""
import os
import unittest
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = Path(os.environ.get("KUNYU_TEST_WEB_ROOT", Path(__file__).resolve().parents[1] / "web"))
ORIGIN = "http://127.0.0.1:7220"
TEMPLATE = ["#templateName", "#saveTemplate", "#copyLastMeeting"]
AGENDA = ["#list .desk-open", "#list .ma-listbox li:first-child button"]
RESULT = """([selectors, mobile]) => {
    const bar = document.querySelector('#phoneCueBar').getBoundingClientRect();
    return {
      width: innerWidth, scroll: scrollY, documentWidth: document.documentElement.scrollWidth,
      barHeight: bar.height, safeBottom: mobile ? bar.top : innerHeight,
      targets: selectors.map(selector => {
        const el = document.querySelector(selector);
        const r = el.getBoundingClientRect();
        const hits = [[.1,.5], [.5,.5], [.9,.5], [.5,.1], [.5,.9]].map(([x,y]) =>
          el.contains(document.elementFromPoint(r.left + r.width * x, r.top + r.height * y)));
        return {selector, top: r.top, bottom: r.bottom, hits, height: r.height};
      }),
    };
}"""


class MobileDisclosures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        binary = os.environ.get("KUNYU_TEST_CHROMIUM")
        cls.browser = playwright.chromium.launch(**({"executable_path": binary} if binary else {}))
        cls.addClassCleanup(cls.browser.close)

    def page(self, width, height):
        page = self.browser.new_page(viewport={"width": width, "height": height}, has_touch=width <= 600)
        self.addCleanup(page.close)
        writes, errors = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route(request):
            req = request.request
            url = urlsplit(req.url)
            if f"{url.scheme}://{url.netloc}" != ORIGIN:
                return request.abort()
            if req.method != "GET":
                writes.append((req.method, url.path))
                return request.fulfill(status=405)
            if url.path.startswith("/api/"):
                return request.fulfill(json={"code": 0, "data": {}})
            if url.path == "/kickoff.html":
                # Only the host dialog is tested here, not the independent editor.
                return request.fulfill(body="<title>本机编辑测试</title>", content_type="text/html")
            path = WEB / url.path.lstrip("/")
            if path.is_file():
                return request.fulfill(path=path, content_type=guess_type(path)[0] or "application/octet-stream")
            request.fulfill(status=404)

        page.route("**/*", route)
        page.goto(ORIGIN + "/console-next.html?rehearsal=0&remote=1")
        page.locator("#list .ma-listbox").wait_for(state="attached")
        return page, writes, errors

    def check_hits(self, page, selectors, mobile):
        # Wait two render frames after the genuine disclosure action, then test
        # the viewport without auto-scrolling any of its newly shown controls.
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        result = page.evaluate(RESULT, [selectors, mobile])
        print(result, flush=True)
        self.assertEqual(result["width"], result["documentWidth"], result)
        for t in result["targets"]:
            self.assertGreaterEqual(t["height"], 44, result)
            self.assertGreaterEqual(t["top"], 0, result)
            self.assertLessEqual(t["bottom"], result["safeBottom"], result)
            self.assertEqual(t["hits"], [True] * 5, result)

    def test_native_disclosure_reveals_controls(self):
        for width, height in [(320, 640), (360, 640), (390, 844)]:
            for disclosure, selectors in [("reuseMore", TEMPLATE), ("rundownFold", AGENDA)]:
                with self.subTest(width=width, disclosure=disclosure):
                    page, writes, errors = self.page(width, height)
                    summary = page.locator("#" + disclosure + ">summary")
                    expect(page.locator("#" + disclosure)).not_to_have_attribute("open", "")
                    summary.tap()
                    expect(page.locator("#" + disclosure)).to_have_attribute("open", "")
                    self.check_hits(page, selectors, True)
                    self.assertNotEqual(page.evaluate("document.activeElement.tagName"), "INPUT")
                    # Click the measured coordinate, not a locator that can scroll.
                    if disclosure == "reuseMore":
                        save = page.locator("#saveTemplate").bounding_box()
                        page.touchscreen.tap(save["x"] + save["width"]/2, save["y"] + save["height"]/2)
                        expect(page.locator("#templateStatus")).to_have_text("请先填写模板名称。")
                    else:
                        edit = page.locator(selectors[0]).bounding_box()
                        page.touchscreen.tap(edit["x"] + edit["width"]/2, edit["y"] + edit["height"]/2)
                        expect(page.locator("#planDesk")).to_be_visible()
                        page.keyboard.press("Escape")
                        expect(page.locator("#planDesk")).to_be_hidden()
                        expect(page.locator(selectors[0])).to_be_focused()
                    expect(page.locator("#phoneCueBar")).to_be_visible()
                    self.assertEqual(writes, [])
                    self.assertEqual(errors, [])

    def test_keyboard_and_changed_bottom_bar(self):
        page, writes, errors = self.page(390, 844)
        # Fixture a second status row to cover dynamic bar sizing. No take command.
        page.evaluate("""() => {
          const row = document.createElement('small');
          row.id = 'takeOutcome';
          row.textContent = '资料仍未确认上屏。'.repeat(14);
          document.querySelector('#phoneCueBar').append(row);
        }""")
        page.wait_for_function("document.querySelector('#phoneCueBar').offsetHeight > 100")
        summary = page.locator("#reuseMore>summary")
        summary.focus()
        page.keyboard.press("Enter")
        expect(summary).to_be_focused()
        self.check_hits(page, TEMPLATE, True)
        page.keyboard.press("Enter")
        expect(page.locator("#reuseMore")).not_to_have_attribute("open", "")
        expect(summary).to_be_focused()
        self.assertEqual(writes, [])
        self.assertEqual(errors, [])

    def test_desktop_keeps_existing_order_and_no_bar(self):
        page, writes, errors = self.page(1440, 900)
        expect(page.locator("#phoneCueBar")).to_be_hidden()
        # 2026-12-21：模板条在桌面档也默认折叠，标题可见且点开后才显示模板控件。
        expect(page.locator("#reuseMore")).not_to_have_attribute("open", "")
        summary = page.locator("#reuseMore>summary")
        expect(summary).to_be_visible()
        expect(page.locator("#templateName")).to_be_hidden()
        summary.click()
        expect(page.locator("#reuseMore")).to_have_attribute("open", "")
        expect(page.locator("#rundownFold")).to_have_attribute("open", "")
        self.check_hits(page, TEMPLATE, False)
        rects = page.evaluate("""() => {
          const list = document.querySelector('.ma-listbox').getBoundingClientRect();
          const main = document.querySelector('.ma-main').getBoundingClientRect();
          return [list.x, main.x, list.y, main.y, scrollY];
        }""")
        self.assertLess(rects[0], rects[1], rects)
        self.assertAlmostEqual(rects[2], rects[3], delta=1)
        self.assertEqual(rects[4], 0)
        self.assertEqual(writes, [])
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
