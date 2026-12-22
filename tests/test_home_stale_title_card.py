"""Plain index.html home must not be covered by a stale show programme overlay.

A persisted lower_third/title-card with meeting.running=false is leftover from
the previous meeting; only a live meeting, an explicit show_control/role page,
or an actual bigscreen may paint it. A live meeting still paints it.
"""
import asyncio
import json
import mimetypes
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover - only when Playwright is unavailable
    async_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"


def snapshot(revision, *, running=False, scene="lower_third", name="领导致辞"):
    return {
        "revision": revision,
        "program": {"scene": scene, "data": {"name": name, "title": "", "note": "kunyu:title-card"}},
        "preview": {"scene": "avatar_live", "data": {}},
        "graphic": {"preview": None, "program": None},
        "captions": {"visible": True, "mode": "all"},
        "audio": {"muted": False},
        "display": {"bigscreen": False},
        "avatar": {"desired": "disconnected", "conn": "idle", "sessionid": None,
                   "speaking": False, "recording": False, "stalled": False,
                   "video": {"presented": False}},
        "meeting": {"running": running, "state": "live" if running else None,
                    "phase": "live" if running else None},
        "stage": {"online": False, "connected": False, "stale": False,
                  "monitor_active": False, "page": None, "frame": {"available": False}},
        "lease": None,
        "preflight": {"checks": []},
    }


@unittest.skipIf(async_playwright is None, "Playwright required for stale title-card test")
class StaleTitleCardHome(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = snapshot(7, running=False)
        self.sockets = []
        self.errors = []
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        opts = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        self.browser = await pw.chromium.launch(**opts)
        self.addAsyncCleanup(self.browser.close)

    async def new_page(self, path):
        page = await self.browser.new_page(viewport={"width": 1440, "height": 900})
        self.addAsyncCleanup(page.close)
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        await page.route("**/*", self.route)
        await page.route_web_socket("**/api/show/ws*", self.open_socket)
        await page.goto(path)
        return page

    async def route(self, route):
        url = urlsplit(route.request.url)
        if url.hostname != "127.0.0.1":
            return await route.abort()
        if url.path == "/api/show/state":
            return await route.fulfill(json={"code": 0, "data": self.state})
        path = (WEB / url.path.lstrip("/")).resolve()
        if WEB in path.parents and path.is_file():
            return await route.fulfill(
                body=path.read_bytes(),
                content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        return await route.fulfill(json={"code": 0, "data": {}})

    async def open_socket(self, ws):
        role = "viewer" if "role=viewer" in ws.url else "stage"
        self.sockets.append({"role": role, "ws": ws})
        hello = {"state": self.state, "viewer": role == "viewer"}
        if role == "stage":
            hello["stage_audio_key"] = "fixture"
        ws.send(json.dumps({"type": "hello", "data": hello}))
    async def wait_accepted(self, page):
        await page.wait_for_function("window.ShowAgent && ShowAgent.status().accepted")

    async def test_plain_home_hides_stale_title_card_and_keeps_header_clickable(self):
        page = await self.new_page("http://127.0.0.1:18002/index.html")
        await self.wait_accepted(page)
        lower = page.locator("#showLowerThird")
        await lower.wait_for(state="hidden")
        self.assertFalse(await lower.is_visible())
        self.assertEqual(await page.locator("body").get_attribute("data-show-scene"), "avatar_live")
        self.assertIsNone(await page.evaluate("ShowAgent.status().applied_revision"))
        # The header must receive pointer events on the home page, not the overlay.
        top = await page.evaluate("""() => {
            const el = document.elementFromPoint(innerWidth - 160, 30);
            return {id: el && el.id, inLower: !!(el && el.closest('#showLowerThird'))};
        }""")
        self.assertFalse(top["inLower"], top)
        await page.locator("#manageTrigger").click()
        await page.locator("#manageDropdown").wait_for(state="visible")

    async def test_explicit_show_control_and_viewer_still_show_title_card(self):
        for path in ("/index.html?show_control=1", "/index.html?role=viewer"):
            with self.subTest(path=path):
                page = await self.new_page("http://127.0.0.1:18002" + path)
                await self.wait_accepted(page)
                lower = page.locator("#showLowerThird")
                await lower.wait_for(state="visible")
                self.assertEqual(await page.locator("#showLowerName").text_content(), "领导致辞")

    async def test_live_stage_shows_title_card_and_clears_when_meeting_ends(self):
        self.state = snapshot(7, running=True)
        page = await self.new_page("http://127.0.0.1:18002/index.html")
        await self.wait_accepted(page)
        lower = page.locator("#showLowerThird")
        await lower.wait_for(state="visible")
        # Same revision, meeting transitioned to not running: clear the overlay.
        stage = self.sockets[-1]["ws"]
        stage.send(json.dumps({"type": "state", "data": snapshot(7, running=False)}))
        await lower.wait_for(state="hidden")
        # A fresh live state paints it again.
        stage.send(json.dumps({"type": "state", "data": snapshot(8, running=True)}))
        await lower.wait_for(state="visible")
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
