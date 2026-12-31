"""Presentation desk recovery regressions (#984 load failure, #987 failed thumbnails)."""
import asyncio
import io
import os
import re
import unittest

from PIL import Image
from playwright.async_api import async_playwright, expect

A, B = "a" * 32, "b" * 32

HTML = """
<meta charset="utf-8">
<div id="list"></div><div id="editor"></div><small id="title"></small>
<button id="apply"></button><small id="hint"></small>
<script src="assets/js/presentation-desk.js"></script>
<script>
const el = id => document.getElementById(id);
const options = extra => Object.assign({
  list: el('list'), editor: el('editor'), title: el('title'), apply: el('apply'), hint: el('hint'),
  rundownId: 'run-A', canStage: () => false, isStaged: () => false, stage: () => {},
  changed: () => {},
}, extra);
window.mountHub = () => KunyuDecks.mount(options({
  inline: false, cues: [{id: 'one', title: '战略发布', owner: '甲'}],
}));
window.mountStrip = (deckId, pages) => KunyuDecks.mount(options({
  inline: true, compact: false, preparedOnly: true, cueId: 'one',
  cues: [{id: 'one', title: '战略发布', deck: {id: deckId, title: '原稿', pages, startPage: 1}}],
}));
</script>
"""


def jpeg(color=(30, 80, 160)):
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), color).save(buf, format="JPEG")
    return buf.getvalue()


class PresentationDeskRecovery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        opts = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        self.browser = await self.pw.chromium.launch(**opts)
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(viewport={"width": 1000, "height": 800})
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(12000)
        self.library_delay = 0.0
        self.library_status = 200
        self.library_decks = []
        self.library_gets = 0
        self.in_flight = 0
        self.max_in_flight = 0
        self.thumb_requests = {}
        self.thumb_failures = {}
        self.always_fail_retries = set()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))

        async def route(r):
            raw = r.request.url.split("preview.test", 1)[-1]
            path = raw.split("?", 1)[0]
            if path == "/kunyu/console.html":
                return await r.fulfill(content_type="text/html", body=HTML)
            if path.endswith("/presentation-desk.js"):
                return await r.fulfill(content_type="application/javascript", body=SOURCE.read_bytes())
            if path == "/kunyu/api/show/decks" and r.request.method == "GET":
                self.library_gets += 1
                self.in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.in_flight)
                try:
                    if self.library_status != 200:
                        return await r.fulfill(status=self.library_status, json={"code": self.library_status})
                    if self.library_delay:
                        await asyncio.sleep(self.library_delay)
                    return await r.fulfill(status=200, json={"decks": self.library_decks})
                except Exception:
                    return
                finally:
                    self.in_flight -= 1
            if path.startswith("/kunyu/api/show/decks/") and path.endswith(".jpg"):
                self.jpg_urls.append(raw)
                key = path.rsplit("/", 1)[-1].split(".jpg")[0]
                count = self.thumb_requests.get(key, 0) + 1
                self.thumb_requests[key] = count
                fail = count <= self.thumb_failures.get(key, 0) or (
                    key in self.always_fail_retries and "?retry=" in raw)
                if fail:
                    return await r.fulfill(status=503, body="")
                color = {"1": (180, 30, 30), "2": (30, 160, 60), "3": (40, 70, 200)}.get(key, (90, 90, 90))
                return await r.fulfill(status=200, content_type="image/jpeg", body=jpeg(color))
            return await r.abort()

        await self.context.route("http://preview.test/**", route)
    async def open_page(self):
        self.library_gets = 0
        self.in_flight = 0
        self.max_in_flight = 0
        self.errors.clear()
        self.jpg_urls = []
        await self.page.goto("http://preview.test/kunyu/console.html")

    async def test_library_timeout_reports_error_then_retry_and_remount_refresh(self):
        self.library_delay = 8.6
        self.library_decks = [
            {"id": A, "title": "回顾", "pages": 2, "created_at": "2026-12-31T00:00:00Z"},
            {"id": B, "title": "计划", "pages": 3},
        ]
        await self.open_page()
        await self.page.evaluate("mountHub()")
        await expect(self.page.locator(".doc-load-error")).to_contain_text("加载文稿列表超时", timeout=11000)
        await expect(self.page.locator(".doc-empty.doc-loading")).to_have_count(0)
        self.assertNotIn("还没有文档", await self.page.locator("#list").inner_text())
        self.assertEqual(self.library_gets, 1)

        # Switching back into the docs view auto-refreshes after a failed load.
        self.library_delay = 0
        await self.page.evaluate("mountHub()")
        await expect(self.page.locator(".deck-file")).to_have_count(2, timeout=4000)
        await expect(self.page.locator("#list")).to_contain_text("回顾")
        await expect(self.page.locator(".doc-load-error")).to_have_count(0)
        self.assertGreaterEqual(self.library_gets, 2)
        self.assertEqual(self.errors, [])

    async def test_library_503_404_empty_and_retry_dedupe(self):
        self.library_status = 503
        await self.open_page()
        await self.page.evaluate("mountHub()")
        await expect(self.page.locator(".doc-load-error")).to_contain_text("文稿服务暂不可用")
        self.assertNotIn("还没有文档", await self.page.locator("#list").inner_text())

        self.library_status = 404
        await self.page.locator(".doc-load-error button").click()
        await expect(self.page.locator(".doc-load-error")).to_contain_text("文稿服务尚未启用")
        before = self.library_gets

        # Two rapid retries while a request is in flight must share one GET.
        self.library_status = 200
        self.library_delay = 0.4
        self.library_decks = []
        await self.page.evaluate("""() => {
            const b = document.querySelector('.doc-load-error button');
            b.click(); b.click();
        }""")
        await expect(self.page.locator(".doc-empty.doc-loading")).to_contain_text("正在加载文稿")
        await expect(self.page.locator("#list")).to_contain_text("还没有文档", timeout=4000)
        self.assertEqual(self.library_gets - before, 1)
        self.assertEqual(self.max_in_flight, 1)
        await expect(self.page.locator(".doc-load-error")).to_have_count(0)
        self.assertEqual(self.errors, [])

    async def test_failed_thumbnail_retries_on_page_visit_bounded(self):
        self.thumb_failures = {"3": 1, "2": 1}
        self.always_fail_retries = {"2"}
        await self.open_page()
        await self.page.evaluate("mountStrip('%s', 3)" % A)
        await expect(self.page.locator(".slide-strip button")).to_have_count(3)
        # Wait for the initial 503 thumbnail failure on page 3.
        await self.page.wait_for_function(
            "() => document.querySelector('.slide-strip button[data-slide-page=\"3\"] img')?.dataset.failed === '1'")
        self.assertEqual(self.thumb_requests.get("3"), 1)
        self.assertEqual(self.thumb_requests.get("1"), 1)

        await self.page.locator('.slide-strip button[data-slide-page="2"]').click()
        await expect(self.page.locator("#editor > img")).to_have_attribute("src", re.compile(r".*/2\.jpg$"))
        await expect(self.page.locator('.slide-strip button[data-slide-page="2"]')).to_have_attribute("aria-pressed", "true")
        await self.page.locator('.slide-strip button[data-slide-page="3"]').click()
        await expect(self.page.locator("#editor > img")).to_have_attribute("src", re.compile(r".*/3\.jpg$"))
        await self.page.wait_for_function(
            "() => { const t = document.querySelector('.slide-strip button[data-slide-page=\"3\"] img');"
            " return !!(t && t.complete && t.naturalWidth > 0); }")
        retry3 = [u for u in self.jpg_urls if u.endswith('/%s/3.jpg?retry=1' % A)]
        self.assertEqual(len(retry3), 1, self.jpg_urls)
        self.assertEqual([u for u in self.jpg_urls if '/%s/1.jpg?retry=' % A in u], [],
                         "successful thumbnail must be reused")

        # Persistent failure: revisiting page 2 retries at most twice, no request loop.
        await self.page.locator('.slide-strip button[data-slide-page="2"]').click()
        await expect(self.page.locator("#editor > img")).to_have_attribute("src", re.compile(r".*/2\.jpg$"))
        await self.page.wait_for_timeout(250)
        for _ in range(4):
            await self.page.locator('.slide-strip button[data-slide-page="1"]').click()
            await self.page.locator('.slide-strip button[data-slide-page="2"]').click()
            await self.page.wait_for_timeout(150)
        retry2 = [u for u in self.jpg_urls if '/%s/2.jpg?retry=' % A in u]
        self.assertLessEqual(len(retry2), 2, self.jpg_urls)
        self.assertGreater(await self.page.locator("#editor > img").evaluate("n => n.naturalWidth"), 0)

        # A new deck gets a fresh strip and its own retry budget.
        self.thumb_failures = {"3": 1}
        self.thumb_requests = {}
        await self.page.evaluate("mountStrip('%s', 3)" % B)
        await expect(self.page.locator(".slide-strip button")).to_have_count(3)
        await self.page.wait_for_function(
            "() => document.querySelector('.slide-strip button[data-slide-page=\"3\"] img')?.dataset.failed === '1'")
        await self.page.locator('.slide-strip button[data-slide-page="2"]').click()
        await self.page.locator('.slide-strip button[data-slide-page="3"]').click()
        await self.page.wait_for_function(
            "() => { const t = document.querySelector('.slide-strip button[data-slide-page=\"3\"] img');"
            " return !!(t && t.complete && t.naturalWidth > 0); }")
        retry_b = [u for u in self.jpg_urls if u.endswith('/%s/3.jpg?retry=1' % B)]
        self.assertEqual(len(retry_b), 1, self.jpg_urls)
        self.assertEqual(self.errors, [])


SOURCE = __import__("pathlib").Path(__file__).resolve().parents[1] / "web/assets/js/presentation-desk.js"

if __name__ == "__main__":
    unittest.main()
