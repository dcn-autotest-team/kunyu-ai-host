"""#287: normal event-pack switches while preflight / KB reads are pending."""
import asyncio
import os
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

try:
    from playwright.async_api import async_playwright, expect
except ImportError:
    async_playwright = None


@unittest.skipUnless(async_playwright, "Playwright required for preflight checks")
class EventPreflightBrowser(unittest.IsolatedAsyncioTestCase):
    async def test_switch_discards_late_results_in_page_and_report(self):
        root = Path(__file__).resolve().parents[1]
        origin = "https://preflight.invalid"
        packs = {k: {"id": k, "meeting_id": "meeting-" + k, "title": "测试场次-" + k}
                 for k in ("a", "b")}
        block = None
        writes = []
        status = {}

        async def respond(route):
            req = route.request
            url = urlsplit(req.url)
            if req.method != "GET" or not req.url.startswith(origin + "/"):
                writes.append(url.path)
                return await route.abort()
            if url.path == "/event/preflight.html":
                return await route.fulfill(path=root / "event_host/web/preflight.html")
            if url.path == "/assets/js/control-token.js":
                return await route.fulfill(path=root / "web/assets/js/control-token.js")
            if not url.path.startswith("/api/"):
                return await route.abort()
            query = parse_qs(url.query)
            key = (query.get("pack") or query.get("name") or query.get("meeting_id") or ["a"])[0][-1]
            data = {
                "/api/event/packs": {"items": list(packs.values())},
                "/api/event/preflight": {"pack": packs[key]},
                "/api/event/state": {"pack": packs[key]},
                "/api/show/preflight": {"status": "NO-GO"},
                "/api/kb/status": {"meeting_id": "meeting-" + key, "ready": True,
                                   "docs": [{"filename": key + ".pdf"}], **status},
            }.get(url.path, {})
            payload = {"code": 0, "data": data}
            if block == url.path and key == "a" and not held.done():
                held.set_result((route, payload))
                return
            await route.fulfill(json=payload)

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=os.getenv("KUNYU_TEST_CHROMIUM") or None)
            try:
                page = await browser.new_page(viewport={"width": 390, "height": 844})
                await page.route("**/*", respond)
                await page.add_init_script("""Object.defineProperty(navigator, 'clipboard', {
                    value:{writeText:async text => {window.report = text;}}});""")
                await page.goto(origin + "/event/preflight.html?pack=a")
                picker = page.locator("#packSelect")
                kb = page.locator("#kbBody")
                for endpoint in ("/api/event/preflight", "/api/kb/status"):
                    await expect(kb).to_contain_text("a.pdf")
                    held = asyncio.get_running_loop().create_future()
                    block = endpoint
                    await page.locator("#btnRefresh").click()
                    route, payload = await asyncio.wait_for(held, 5)
                    await expect(page.locator("#btnCopy")).to_be_disabled()
                    await picker.select_option("b")
                    await expect(kb).to_contain_text("b.pdf")
                    block = None
                    async with page.expect_response(lambda r: urlsplit(r.url).path == endpoint):
                        await route.fulfill(json=payload)
                    await page.evaluate("window.report = null")
                    await page.locator("#btnCopy").click()
                    report = await page.evaluate("window.report")
                    self.assertIn("测试场次-b", report)
                    self.assertNotIn("测试场次-a", report)
                    await expect(kb).not_to_contain_text("a.pdf")
                    await expect(page.locator("#eventMeta")).to_contain_text("meeting-b")
                    await expect(page.locator("#statOverall")).to_have_text("FAIL")
                    await picker.select_option("a")
                await expect(kb).to_contain_text("a.pdf")
                for status, message in (
                    ({"ready": False, "ok": True, "docs": []}, "未就绪"),
                    ({"building": True}, "正在构建资料索引"),
                    ({"failed": True}, "资料索引异常"),
                    ({"chunk_count": 0}, "未就绪"),
                    ({"docs": []}, "未就绪"),
                    ({"ready": None}, "暂时无法确认"),
                ):
                    await page.locator("#btnRefresh").click()
                    await expect(kb).to_contain_text(message)
                    await page.evaluate("window.report = null")
                    await page.locator("#btnCopy").click()
                    self.assertIn(message, await page.evaluate("window.report"))
                status = {"docs": ["[2026]会议.md", "{'text': 'PRIVATE'}"]}
                await page.locator("#btnRefresh").click()
                await expect(kb).to_contain_text("[2026]会议.md")
                await expect(kb).not_to_contain_text("PRIVATE")
                self.assertEqual(writes, [])
            finally:
                await browser.close()
