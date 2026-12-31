"""#958 mobile header actions keep 44px hit height while desktop stays compact."""
import os
import unittest

from playwright.async_api import async_playwright, expect

from tests.test_director_guide import DEFAULT_ENTRY, Show


class DirectorMobileHeaderTouch(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(
            executable_path=os.environ.get("KUNYU_TEST_CHROMIUM") or None)
        self.addAsyncCleanup(self.browser.close)

    async def close(self, show):
        show.release.set()
        show.allow_opening.set()
        if hasattr(show, "context"):
            await show.context.close()

    async def test_mobile_header_buttons_keep_44px_and_desktop_32px(self):
        ready = Show(owner="", saved=True, fault="healthy")
        try:
            page = await ready.open(self.browser, (390, 844), entry=DEFAULT_ENTRY)
            await expect(page.locator("#guideStageLink")).to_be_visible()
            height = await page.locator("#guideStageLink").evaluate(
                "b => b.getBoundingClientRect().height")
            self.assertGreaterEqual(height, 44)
        finally:
            await self.close(ready)

        for width, height in ((320, 640), (390, 844), (768, 900)):
            show = Show(owner="me", saved=True, live=True)
            try:
                page = await show.open(self.browser, (width, height))
                show.release.set()
                await expect(page.locator("#guideMode")).to_have_text("会议进行中")
                boxes = await page.evaluate("""() => [...document.querySelectorAll(
                    '#directorGuide .dg-head button:not(.dg-icon-btn), #directorGuide .dg-head .primary')]
                    .map(el => {
                        const r = el.getBoundingClientRect();
                        const style = getComputedStyle(el);
                        return {id: el.id, visible: !el.hidden && style.display !== 'none'
                            && style.visibility !== 'hidden' && r.width > 0, w: r.width, h: r.height};
                    }).filter(box => box.visible)""")
                self.assertTrue(any(box["id"] == "guideInterrupt" for box in boxes), (width, boxes))
                for box in boxes:
                    self.assertGreaterEqual(box["h"], 44, (width, boxes))
                    self.assertGreaterEqual(box["w"], 44, (width, boxes))
                help_h = await page.locator("#directorGuide .dg-head .dg-head-utils button.kon-launcher").evaluate(
                    "b => b.hidden ? 0 : b.getBoundingClientRect().height")
                if help_h:
                    self.assertGreaterEqual(help_h, 44, width)
            finally:
                await self.close(show)

        show = Show(owner="me", saved=True, live=True)
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator("#guideMode")).to_have_text("会议进行中")
            height = await page.locator("#guideInterrupt").evaluate(
                "b => b.getBoundingClientRect().height")
            self.assertEqual(height, 32)
        finally:
            await self.close(show)


if __name__ == "__main__":
    unittest.main()
