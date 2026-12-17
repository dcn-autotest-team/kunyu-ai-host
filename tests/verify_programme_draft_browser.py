"""Run from repo root: PYTHONPATH=. KUNYU_TEST_CHROMIUM=... python tests/verify_programme_draft_browser.py
Exercise actual editor buttons, path relay, basic auth, app checks and local model substitute.
No venue, meeting, GPU, live commands or real drafts. Non-draft console reads use empty fixtures.
"""
import os
import unittest
from urllib.parse import urlsplit

from aiohttp import web
from playwright.async_api import async_playwright, expect

from tests.test_programme_draft_relay import COPY, PARSE, SOURCE, TOKEN, DraftRelay


class Browser(DraftRelay):
    async def check_editors(self):
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        browser = await pw.chromium.launch(executable_path=os.getenv("KUNYU_TEST_CHROMIUM") or None)
        self.addAsyncCleanup(browser.close)
        for width, base in [(390, self.base), (1366, self.direct), (390, self.direct), (1366, self.base)]:
            p = await browser.new_page(viewport={"width": width, "height": 850}, has_touch=width < 600,
                                       is_mobile=width < 600, http_credentials={"username": "fixture", "password": "unit"})
            errors, writes, redirects = [], [], []
            p.on("pageerror", lambda err: errors.append(str(err)))
            p.set_default_timeout(5000)
            await p.add_init_script(f"if (window===top) localStorage.setItem('kunyu_control_token_v1','{TOKEN}')")

            async def route(r):
                req = r.request
                url = urlsplit(req.url)
                path = url.path.removeprefix("/kunyu")
                if req.method != "GET":
                    writes.append(req.url)
                if path == "/login":
                    redirects.append(req.url)
                if url.hostname != "127.0.0.1":
                    return await r.abort()
                if path.startswith("/api/") and path not in (COPY, PARSE):
                    return await r.fulfill(json={"code": 0, "data": None})
                return await r.continue_()

            await p.route("**/*", route)
            await p.goto(base + "/console-next.html?rehearsal=1&remote=1&workspace=full&theme=light")
            await p.locator(".da-editor #speech").wait_for()
            if await p.locator("#directorConsentSkip").is_visible():
                await p.locator("#directorConsentSkip").click()
            await p.locator(".director-agenda button[data-cue]").nth(1).click()
            copy, btn = p.locator("#copy"), p.locator("[data-ai=copy]")
            if not await p.locator("#kind").is_visible():
                await p.locator("#cuePictureSettings summary").click()
            await p.locator("#kind").select_option("card")
            await copy.fill("领导致辞")
            await btn.click()
            await expect(copy).to_have_value("欢迎领导致辞")
            await p.locator("[data-undo=copy]").click()
            await expect(copy).to_have_value("领导致辞")

            cases = [
                lambda: web.Response(text="<html>login</html>", content_type="text/html"),
                lambda: web.Response(text="broken", content_type="application/json"),
                lambda: web.Response(status=307, headers={"Location": "/login"}),
                lambda: web.Response(text="bad gateway", status=502),
                lambda: web.json_response({"message": "internal error"}, status=503),
                lambda: web.json_response({"error": "bad", "text": "not a draft"}),
                lambda: web.json_response(None),
                lambda: web.json_response({"text": "字" * 161}),
                lambda: web.json_response({"message": "forbidden"}, status=403),
                lambda: web.json_response({"message": "server busy"}, status=429),
            ]
            for case in cases:
                self.error = case
                await btn.click()
                await expect(btn).to_be_enabled()
                await expect(copy).to_have_value("领导致辞")
                notice = await p.locator("#copyError").inner_text()
                self.assertIn("原稿未变", notice)
                self.assertNotRegex(notice, r"[a-z<>]")
            self.error = None
            await btn.click()
            await expect(copy).to_have_value("欢迎领导致辞")
            await expect(p.locator("#copyError")).to_be_empty()
            speech = p.locator("#speech")
            before = await speech.input_value()
            act = lambda name: p.locator(f"[data-ai-action={name}]")
            self.error = cases[0]
            await act("polish").click()
            await expect(p.locator("[data-ai-status]")).to_contain_text("原稿未变")
            self.error = None
            await expect(act("generate")).to_have_text("重试")
            await act("generate").click()
            await expect(p.locator("[data-ai-suggestion]")).to_have_value("欢迎领导致辞")
            await act("cancel").click()
            for action in ["qa", "generate"]:
                await act(action).click()
            await expect(p.locator("[data-ai-suggestion]")).to_have_value("问：请介绍重点。\n答：请嘉宾介绍。")
            await expect(speech).to_have_value(before)
            await act("cancel").click()

            await p.goto(base + "/kickoff.html?edit=1")
            await p.locator(".tool-drawer").filter(has=p.locator("#source-lines")).locator("summary").click()
            await p.locator("#source-lines").fill(SOURCE["source"])
            for case in (cases[0], cases[1], lambda: web.json_response({"rows": [{"title": "wrong"}]})):
                self.error = case
                await p.locator("#source-ai").click()
                await expect(p.locator("#source-status")).to_contain_text("按原文生成")
                await expect(p.locator("#source-review")).to_be_empty()
                await expect(p.locator("#source-lines")).to_have_value(SOURCE["source"])
            self.error = None
            await p.locator("#source-ai").click()
            await expect(p.locator("#source-review")).to_contain_text("领导致辞")
            await expect(p.locator("#total-duration")).to_have_text("180 分钟")
            self.assertEqual(writes, [base + COPY] * (5 + len(cases)) + [base + PARSE] * 4)
            self.assertEqual(errors + redirects, [])
            print("PASS", width, urlsplit(base).path or "/", len(writes), "drafts; no live write or redirect")
            await p.close()


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([Browser("check_editors")]))
    raise SystemExit(not result.wasSuccessful())
