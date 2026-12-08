"""The real management header must expose the isolated rehearsal, including behind a mount prefix."""
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright, expect
except ImportError:
    sync_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"


@unittest.skipIf(sync_playwright is None, "Playwright is required")
class RehearsalEntry(unittest.TestCase):
    def test_management_link_opens_rundown_without_replacing_management(self):
        with sync_playwright() as pw:
            exe = os.environ.get("KUNYU_TEST_CHROMIUM")
            browser = pw.chromium.launch(args=["--no-sandbox"], **({"executable_path": exe} if exe else {}))
            try:
                for width, prefix in ((320,"/kunyu"), (1440,"")):
                    with self.subTest(width=width, prefix=prefix):
                        ctx = browser.new_context(viewport={"width":width,"height":900})
                        try:
                            def serve(route):
                                u = urlsplit(route.request.url)
                                if u.hostname != "rehearsal.test":
                                    return route.abort()
                                path = u.path.removeprefix(prefix + "/")
                                if path == u.path:  # No production root services on the prefixed fixture.
                                    return route.abort()
                                candidate = (WEB / path).resolve()
                                if WEB.resolve() in candidate.parents and candidate.is_file():
                                    return route.fulfill(path=candidate)
                                return route.fulfill(status=404, body="")
                            ctx.route("**/*",serve)
                            manage = ctx.new_page()
                            url = f"https://rehearsal.test{prefix}/manage.html#avatars"
                            manage.goto(url)
                            link = manage.get_by_role("link",name="议程彩排",exact=True)
                            self.assertEqual(link.count(),1)
                            expect(link).to_be_visible()
                            x=link.bounding_box()
                            self.assertGreaterEqual(x["x"],0)
                            self.assertLessEqual(x["x"]+x["width"],width+1)
                            with manage.expect_popup() as result:
                                link.click()
                            desk = result.value
                            self.assertEqual(manage.url,url)
                            expect(desk).to_have_url(f"https://rehearsal.test{prefix}/kickoff.html")
                            expect(desk.locator("#total-duration")).to_have_text("180 分钟")
                            expect(desk.locator("#take-button")).to_be_disabled()
                            desk.get_by_role("button",name="编排节目单").click()
                            self.assertIn("年度启动会 · 120 分钟",desk.locator("#template-select option").all_text_contents())
                        finally:
                            ctx.close()
            finally:
                browser.close()
