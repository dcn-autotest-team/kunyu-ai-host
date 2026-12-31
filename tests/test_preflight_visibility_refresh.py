"""#986 returning to the active preflight page refreshes instead of showing stale GO."""
import asyncio
import os
import unittest
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect

from tests.test_director_guide import Show


class PreflightShow(Show):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.preflight_data = {
            "status": "GO",
            "checks": [{"id": "stage", "label": "舞台链路", "ok": True, "critical": True}],
        }
        self.preflight_status = 200
        self.preflight_delay = 0.0
        self.preflight_calls = 0

    async def serve(self, route):
        url = urlsplit(route.request.url)
        if url.path == "/kunyu/api/show/preflight":
            self.preflight_calls += 1
            delay = self.preflight_delay
            if delay:
                await asyncio.sleep(delay)
            if self.preflight_status != 200:
                return await route.fulfill(status=self.preflight_status, json={"code": self.preflight_status})
            return await route.fulfill(json={"code": 0, "data": self.preflight_data})
        return await super().serve(route)


def visibility_script(hidden):
    return """(hidden) => {
        window.__qaHidden = hidden;
        if (!window.__qaProbe) {
            window.__qaProbe = true;
            Object.defineProperty(document, 'hidden', {configurable: true, get: () => window.__qaHidden});
            Object.defineProperty(document, 'visibilityState', {configurable: true,
                get: () => window.__qaHidden ? 'hidden' : 'visible'});
        }
        document.dispatchEvent(new Event('visibilitychange'));
    }"""


class PreflightVisibilityRefresh(unittest.IsolatedAsyncioTestCase):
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

    async def test_visibility_return_refreshes_preflight_and_discards_stale(self):
        show = PreflightShow(owner="me", saved=True)
        try:
            page = await show.open(self.browser, (1440, 900))
            await page.locator("#dgSbOps > summary").click()
            await page.locator('[data-dg-nav="preflight"]').click()
            await expect(page.locator("#dgPreflightView")).to_be_visible()
            await expect(page.locator("#dgPfHeading")).to_have_text("可以上线")
            await expect(page.locator("#dgNavPfBadge")).to_have_text("GO")
            self.assertEqual(show.preflight_calls, 1)

            # Hidden period: timer is throttled; no request when merely hidden.
            await page.evaluate(visibility_script(False), True)
            await page.wait_for_timeout(300)
            self.assertEqual(show.preflight_calls, 1)

            # Visible return: show verifying state while reading, then apply NO-GO.
            show.preflight_data = {
                "status": "NO-GO",
                "checks": [{"id": "stage", "label": "舞台链路", "ok": False, "critical": True}],
            }
            show.preflight_delay = 0.5
            await page.evaluate(visibility_script(False), False)
            await expect(page.locator("#dgPfHeading")).to_have_text("预检核验中…")
            await expect(page.locator("#dgNavPfBadge")).to_have_text("—")
            await expect(page.locator("#dgPfHeading")).to_have_text("存在阻塞项，暂不可以上线", timeout=4000)
            await expect(page.locator("#dgNavPfBadge")).to_have_text("NO-GO")
            self.assertEqual(show.preflight_calls, 2)

            # Slow old response arriving after a fast newer refresh must be discarded.
            show.preflight_data = {
                "status": "GO",
                "checks": [{"id": "stage", "label": "舞台链路", "ok": True, "critical": True}],
            }
            show.preflight_delay = 0.8
            await page.evaluate(visibility_script(False), False)
            await expect(page.locator("#dgPfHeading")).to_have_text("预检核验中…")
            show.preflight_data = {
                "status": "NO-GO",
                "checks": [{"id": "stage", "label": "舞台链路", "ok": False, "critical": True}],
            }
            show.preflight_delay = 0.05
            await page.evaluate(visibility_script(False), True)
            await page.evaluate(visibility_script(False), False)
            await expect(page.locator("#dgPfHeading")).to_have_text("存在阻塞项，暂不可以上线", timeout=4000)
            await page.wait_for_timeout(1100)
            await expect(page.locator("#dgPfHeading")).to_have_text("存在阻塞项，暂不可以上线")
            await expect(page.locator("#dgNavPfBadge")).to_have_text("NO-GO")

            # Failure is explicitly unconfirmed, never stale GO.
            show.preflight_status = 503
            show.preflight_delay = 0
            await page.evaluate(visibility_script(False), True)
            await page.evaluate(visibility_script(False), False)
            await expect(page.locator("#dgPfHeading")).to_have_text("预检未确认", timeout=4000)
            await expect(page.locator("#dgNavPfBadge")).to_have_text("—")
            await expect(page.locator("#dgPfDesc")).to_contain_text("预检不可用")

            # Non-active page does not add requests on visibility return.
            await page.locator('[data-dg-nav="stage"]').click()
            calls = show.preflight_calls
            await page.evaluate(visibility_script(False), True)
            await page.evaluate(visibility_script(False), False)
            await page.wait_for_timeout(300)
            self.assertEqual(show.preflight_calls, calls)
            self.assertEqual([w for w in show.writes if w[2] != "lease_renew"], [])
        finally:
            await self.close(show)


if __name__ == "__main__":
    unittest.main()
