"""Offline Chromium: ambiguous names in the real director desk, not a live venue."""
import io
import json
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

from PIL import Image
from playwright.async_api import async_playwright, expect

from deploy.relay.kunyu_path_proxy import rewrite_text

WEB = Path(__file__).resolve().parents[1] / "web"
ORIGIN = "https://deck.test"
A, B, C, OTHER, TWIN = ("abcdef" + suffix * 26 for suffix in "12345")
TITLE = "年度战略发布"


def document(key, **fields):
    return dict(id=key, title=TITLE, pages=29, **fields)


class DeckVersionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        self.browser = await pw.chromium.launch(
            executable_path=os.getenv("KUNYU_TEST_CHROMIUM") or None, args=["--no-sandbox"])
        self.addAsyncCleanup(self.browser.close)

    async def open_desk(self, prefix, width):
        ctx = await self.browser.new_context(
            viewport={"width": width, "height": 844}, timezone_id="Asia/Shanghai",
            offline=True)
        self.addAsyncCleanup(ctx.close)
        writes, errors = [], []
        rows = [document(B, created_at="2026-12-10T19:58:30Z"),
                document(A, created_at="2026-12-10T15:01:38Z"),
                document(C, created_at="invalid"),
                document(TWIN, created_at="2026-12-10T15:01:38Z"),
                document(OTHER, rundownId="different-run", created_at="2026-12-11T11:11:11Z")]
        cue = dict(id="one", title="开场", owner="甲", kind="human", minutes=5,
                   content="欢迎。", backup="", topic="", question="", backupQuestion="",
                   deck=document(A, startPage=2))
        plan = dict(schema="kunyu-kickoff-plan/1", cues=[cue])
        docs = [document(key, cueId="one", cueTitle="开场", speaker="甲", rundownId="run-A")
                for key in (A, B)]
        await ctx.add_init_script(
            f"""if (window === top) {{
              sessionStorage.setItem('kunyu.demo.workspace', JSON.stringify({{
                rundownId: 'run-A', meetingWorkspaceKey: 'fixture',
                plan: JSON.stringify({json.dumps(plan)}), drafts: []}}));
              sessionStorage.setItem('kunyu.presentation-library.v1', JSON.stringify({json.dumps(docs)}));
            }}""")

        async def route(r):
            req = r.request
            url = urlsplit(req.url)
            if req.method != "GET":
                writes.append((req.method, url.path))
                return await r.fulfill(status=403, json={})
            if url.netloc != "deck.test" or not url.path.startswith(prefix + "/"):
                return await r.abort()
            path = url.path[len(prefix):]
            if path == "/api/show/decks":
                return await r.fulfill(json={"decks": rows})
            if path.startswith("/api/show/decks/") and path.endswith(".jpg"):
                out = io.BytesIO()
                Image.new("RGB", (64, 36), "red" if A in path else "blue").save(out, "JPEG")
                return await r.fulfill(content_type="image/jpeg", body=out.getvalue())
            if path == "/console-next.html" or path.startswith("/assets/"):
                src = WEB / path.lstrip("/")
                mime = {".css": "text/css", ".js": "application/javascript",
                        ".html": "text/html"}.get(src.suffix)
                if mime and src.is_file() and WEB in src.resolve().parents:
                    body = src.read_bytes()
                    if prefix:
                        body = rewrite_text(body, prefix, mime, ORIGIN)
                    return await r.fulfill(content_type=mime + "; charset=utf-8", body=body)
            return await r.fulfill(status=404, json={})

        await ctx.route("**/*", route)
        await ctx.route_web_socket("**/*", lambda ws: ws.close())
        page = await ctx.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.goto(ORIGIN + prefix + "/console-next.html")
        await page.wait_for_function(
            "JSON.parse(sessionStorage.getItem('kunyu.presentation-library.v1')).length===5")
        return page, writes, errors

    async def test_same_title_and_pages(self):
        for prefix in ("", "/kunyu"):
            for width in (320, 390, 1366):
                with self.subTest(prefix=prefix, width=width):
                    page, writes, errors = await self.open_desk(prefix, width)
                    summary = page.locator("#ops .deck-library summary")
                    await summary.click()
                    picker = page.get_by_label("本环节文稿")
                    options = await picker.locator("option").all_text_contents()
                    self.assertEqual(len(options), 2)
                    self.assertIn("节目单", options[0])
                    self.assertIn("23:01", options[0])
                    self.assertIn("03:58", options[1])
                    self.assertIn("#abcdef1", options[0])
                    self.assertIn("#abcdef2", options[1])
                    self.assertTrue(await picker.evaluate("el=>el.getBoundingClientRect().right <= innerWidth"))
                    initial = await picker.input_value()
                    self.assertTrue(initial.endswith(":one:" + A))
                    await picker.select_option(label=options[1])
                    await expect(summary).to_contain_text("#abcdef2")
                    await expect(page.locator("#ops .deck-page-image")).to_have_attribute(
                        "src", f"./api/show/decks/{B}/1.jpg")
                    await expect(page.locator("#ops .deck-page-image")).to_have_js_property("naturalWidth", 64)
                    await page.get_by_label("草稿下一页").click()
                    await summary.click()
                    await picker.select_option(value=initial)
                    await expect(summary).to_contain_text("#abcdef1")
                    await expect(page.locator("#ops .deck-page-image")).to_have_attribute(
                        "src", f"./api/show/decks/{A}/2.jpg")
                    await page.get_by_role("button", name="资料和文档").click()
                    library = page.locator(".doc-hub")
                    buttons = library.locator("button.deck-file")
                    await expect(buttons).to_have_count(4)
                    names = await buttons.evaluate_all("els=>els.map(e=>e.getAttribute('aria-label'))")
                    self.assertEqual(len(set(names)), 4)
                    self.assertIn("节目单", names[0])
                    self.assertIn("开场", names[0])
                    await expect(buttons.nth(0)).to_contain_text("23:01")
                    await expect(buttons.nth(1)).to_contain_text("03:58")
                    await expect(buttons.nth(2)).to_contain_text("#abcdef3")
                    await expect(buttons.nth(3)).to_contain_text("#abcdef5")
                    await expect(buttons.nth(3)).to_contain_text("23:01")
                    await expect(library).not_to_contain_text("invalid")
                    await expect(library).not_to_contain_text("#abcdef4")
                    await page.get_by_label("过滤文档").fill("#abcdef2")
                    await expect(library.locator("button.deck-file:visible")).to_have_count(1)
                    await library.get_by_role("button", name=names[1], exact=True).click()
                    await expect(page.locator("#ops .deck-page-image")).to_have_attribute(
                        "src", f"./api/show/decks/{B}/2.jpg")
                    await expect(page.locator("#ops .deck-page-image")).to_have_js_property("naturalWidth", 64)
                    await expect(page.locator("#title")).to_contain_text("#abcdef2")
                    await expect(buttons.nth(1)).to_have_attribute("aria-pressed", "true")
                    self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    self.assertFalse(writes)
                    self.assertFalse(errors)
                    await page.context.close()
