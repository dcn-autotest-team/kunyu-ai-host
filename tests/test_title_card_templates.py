"""Local browser clicks, actual rehearsal persistence, ShowState and audience WebSocket.
No live event, physical display, microphone or renderer is involved.
"""
import os
import tempfile
import unittest
from contextlib import AsyncExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer

from server import show_routes

try:
    from playwright.async_api import async_playwright, expect
except ImportError:
    async_playwright = None


WEB = Path(__file__).resolve().parents[1] / "web"


@unittest.skipUnless(async_playwright, "Playwright required")
class TitleCards(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        # The usual meeting cleanup watch would clear a stand-alone test screen.
        # TestCase.enterContext / enterAsyncContext require Python 3.11; CI uses 3.10.
        stack = AsyncExitStack()
        self.addAsyncCleanup(stack.aclose)
        stack.enter_context(patch.object(show_routes, "MEETING_WATCH_SEC", 3600))
        stack.enter_context(patch.dict(os.environ, KUNYU_REHEARSAL_ROOT=root.name,
                                       KUNYU_CONTROL_TOKEN="", EVENT_CONTROL_TOKEN=""))
        app = web.Application()
        show_routes.setup_show_routes(app, state_path=root.name + "/state.json",
                                      audit_path=root.name + "/audit.log")
        app.router.add_static("/", path=str(WEB))
        server = await stack.enter_async_context(TestServer(app))
        self.base = str(server.make_url("")).rstrip("/")
        pw = await stack.enter_async_context(async_playwright())
        self.browser = await pw.chromium.launch(executable_path=os.getenv("KUNYU_CHROMIUM") or None)
        self.addAsyncCleanup(self.browser.close)

    async def check_path(self, width, theme):
        ctx = await self.browser.new_context(
            viewport={"width": width, "height": 844 if width < 500 else 768},
            has_touch=width < 500, color_scheme=theme)
        self.addAsyncCleanup(ctx.close)
        await ctx.add_init_script(f'if (self === top && location.origin === "{self.base}") localStorage.setItem("kunyu_theme","{theme}")')
        actions, errors = [], []
        ctx.on("page", lambda p: p.on("pageerror", lambda exc: errors.append(str(exc))))

        async def only_local(route):
            req = route.request
            if not req.url.startswith(self.base + "/"):
                await route.abort()
                return
            if urlsplit(req.url).path == "/api/show/command" and req.method == "POST":
                actions.append(req.post_data_json["action"])
            await route.continue_()

        await ctx.route("**/*", only_local)
        p = await ctx.new_page()
        p.set_default_timeout(7000)
        await p.goto(self.base + "/kickoff.html?edit=1")
        picker = p.locator("#edit-titleStyle")
        await expect(picker).to_be_hidden()  # 固定开场使用数字人。
        await p.locator('[data-cue-id="03"]').click()
        await expect(picker).to_have_value("")
        await picker.select_option("summit")
        await p.locator("#edit-form button[type=submit]").click()
        await p.reload()
        await expect(picker).to_have_value("summit")
        await p.locator('[data-cue-id="02"]').click()
        await expect(picker).to_have_value("")
        await p.locator("#plan-to-agenda").click()
        await p.locator("dialog[open] [data-a=yes]").click()
        await p.wait_for_url("**/meeting-agenda.html#handoff")
        await p.locator('button[data-cue="03"]').click()
        await expect(p.locator("[data-v=titleCard]")).to_have_attribute("data-title-style", "summit")
        await p.locator("[data-a=editor]").click()
        await p.locator("[data-v=titleStyle]").select_option("spotlight")
        await p.locator("[data-a=save]").click()
        await p.locator("[data-a=close]").click()
        card = p.locator("[data-v=titleCard]")
        await expect(card).to_have_attribute("data-title-style", "spotlight")
        image = "s=>getComputedStyle(s).backgroundImage"
        art = await card.evaluate(image)
        self.assertIn("radial-gradient", art)
        await p.locator(".kt-flow-next").click()
        await p.locator("dialog[open] [data-a=yes]").click()
        await p.wait_for_url("**/console-next.html?**")
        await expect(p.locator("html")).to_have_attribute("data-theme", theme)
        await p.locator("#guideDetails summary").click()
        await p.locator("#guideAdvanced").click()
        await p.locator('.director-agenda button[data-cue="03"]').click()
        await expect(p.locator("#cueMaterials")).to_contain_text("聚光黑")
        style = p.locator("#cueTitleStyle")
        await expect(style).to_be_hidden()
        await p.locator("#cueModify").click()
        await style.select_option("summit")
        await p.locator("#cueModify").click()
        await expect(style).to_have_value("spotlight")
        await expect(p.locator("#apply")).to_be_disabled()
        self.assertEqual(actions, [])

        stage = await ctx.new_page()
        await stage.goto(self.base + "/index.html?show_control=1")
        await stage.wait_for_function("window.ShowAgent")
        await p.locator("#rbAcquire").click()
        await p.locator("#directorConsentAllow").click()
        await expect(p.locator("#rbLease")).to_contain_text("已接管")
        monitor = p.locator("#preview")
        output = stage.locator("#showLowerThird")
        await p.locator("#apply").click()
        await expect(monitor).to_have_attribute("data-title-style", "spotlight")
        self.assertEqual(await monitor.evaluate(image), art)  # theme.css must not mask the actual card.
        await p.locator("#take").click()
        await expect(output).to_have_attribute("data-title-style", "spotlight")
        await expect(output).to_be_visible()
        self.assertEqual(await output.evaluate(image), art)

        # No text changed: the template alone must enable Apply/Take, not auto-publish.
        await p.locator("#cueModify").click()
        await style.select_option("summit")
        await p.locator("#apply").click()
        await expect(monitor).to_have_attribute("data-title-style", "summit")
        await expect(output).to_have_attribute("data-title-style", "spotlight")
        await p.locator("#take").click()
        await expect(output).to_have_attribute("data-title-style", "summit")
        self.assertEqual(await output.evaluate(image), await monitor.evaluate(image))
        await p.locator("#back").click()
        await expect(output).to_have_attribute("data-title-style", "spotlight")
        await style.select_option("")
        await p.locator("#apply").click()
        await expect(monitor).to_have_attribute("data-title-style", "classic")
        await p.locator("#take").click()
        await expect(output).not_to_have_attribute("data-title-style", "spotlight")
        self.assertIsNone(await output.get_attribute("data-title-style"))
        self.assertEqual(await output.evaluate(image), await monitor.evaluate(image))
        self.assertEqual(actions.count("take"), 3)
        self.assertNotIn("speak", actions)
        self.assertEqual(errors, [])
        self.assertFalse(await p.evaluate("document.documentElement.scrollWidth > innerWidth"))

    async def test_touch_dark(self):
        await self.check_path(390, "dark")

    async def test_desktop_light(self):
        await self.check_path(1366, "light")
