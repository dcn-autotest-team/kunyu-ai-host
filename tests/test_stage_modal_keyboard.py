"""Keyboard focus must not leave a modal or change the live show behind it."""
import os
from pathlib import Path
import unittest
from urllib.parse import unquote, urlsplit

from server.show_state import ShowCommandError, ShowState
try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"

@unittest.skipIf(async_playwright is None, "Playwright is required")
class StageKeyboardTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = ShowState(state_path="", audit_path="")
        self.state.set_stage_online(True, page="index.html")
        self.commands = []
        class Bridge:
            def online(self):
                return True
            async def push_state(self, state):
                return True
        self.bridge = Bridge()
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        options = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        browser = await pw.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page(viewport={"width": 1280, "height": 860})
        self.page.set_default_timeout(3500)
        await self.page.route("**/*", self.route)
        await self.page.add_init_script("window.WebSocket=class extends EventTarget {close(){} send(){} };")

    async def route(self, route):
        u = urlsplit(route.request.url)
        if u.hostname != "keyboard.test":
            return await route.abort()
        if u.path.startswith("/api/"):
            data = {}
            if u.path == "/api/show/state":
                self.state.update_stage_status({"applied_revision": self.state.snapshot()["revision"]})
                data = self.state.snapshot()
            elif u.path == "/api/show/command":
                command = route.request.post_data_json
                self.commands.append(command["action"])
                try:
                    data = await self.state.execute(command, deliver=self.bridge)
                except ShowCommandError as exc:
                    return await route.fulfill(status=exc.status, json={"code":exc.code,"msg":str(exc)})
            elif u.path == "/api/show/preflight":
                data = self.state.preflight()
            elif u.path == "/api/show/audit":
                data = {"items": self.state.audit_items()}
            return await route.fulfill(json={"code": 0, "data": data})
        name = Path(unquote(u.path.lstrip("/")))
        if ".." not in name.parts and (WEB / name).is_file():
            return await route.fulfill(path=str(WEB / name))
        return await route.fulfill(status=204, body="")

    async def test_closed_transcript_is_not_a_tab_stop(self):
        p = self.page
        await p.goto("http://keyboard.test/index.html")
        await p.evaluate("updateStatus(true); setVideoEmpty('')")  # 播放控制条在连接后出现
        await p.locator("#btnCaptions").focus()
        trail = []
        for _ in range(25):
            await p.keyboard.press("Tab")
            trail.append(await p.evaluate("!!document.activeElement.closest('#captionDrawer')"))
        self.assertFalse(any(trail), "Hidden transcript controls received keyboard focus")

    async def test_open_transcript_cycles_focus_and_escape_returns_to_trigger(self):
        p = self.page
        for width in (390, 1280):
            with self.subTest(width=width):
                await p.set_viewport_size({"width":width,"height":860})
                await p.goto("http://keyboard.test/index.html")
                await p.evaluate("updateStatus(true); setVideoEmpty('')")
                trigger = p.locator("#btnCaptions")
                await trigger.focus()
                await p.keyboard.press("Enter")
                await p.wait_for_function("document.activeElement.id === 'captionSearch'")
                await p.locator("#captionDrawer .cd-foot-actions button").last.focus()
                await p.keyboard.press("Tab")
                self.assertTrue(await p.locator("#captionDrawer .cd-close").evaluate("e=>e===document.activeElement"))
                await p.keyboard.press("Shift+Tab")
                self.assertTrue(await p.locator("#captionDrawer .cd-foot-actions button").last.evaluate("e=>e===document.activeElement"))
                await p.keyboard.press("Escape")
                self.assertTrue(await trigger.evaluate("e=>e===document.activeElement"))
                self.assertEqual(await p.locator("#captionDrawer").get_attribute("aria-hidden"),"true")

    async def test_reverse_tab_on_entering_console_drawer_stays_inside(self):
        p=await self.console_page()
        await p.locator("#btnPreflight").click()
        self.assertEqual(await p.evaluate("document.activeElement.id"),"consoleDrawer")
        await p.keyboard.press("Shift+Tab")
        self.assertTrue(await p.evaluate("document.querySelector('#consoleDrawer').contains(document.activeElement)"),
                        await p.evaluate("document.activeElement.id || document.activeElement.tagName"))

    async def test_console_theme_button_is_discoverable_and_operable(self):
        p=await self.console_page()
        toggle=p.get_by_role("button",name="切换到浅色模式",exact=True)
        self.assertEqual(await toggle.count(),1)
        await toggle.focus()
        await p.keyboard.press("Space")
        self.assertEqual(await p.locator("html").get_attribute("data-theme"),"light")
        await p.reload()
        self.assertEqual(await p.get_by_role("button",name="切换到深色模式",exact=True).count(),1)

    async def test_stage_management_menu_and_caption_options_fit_viewport(self):
        p = self.page
        for width in (320,390,430,1280):
            with self.subTest(width=width):
                await p.set_viewport_size({"width":width,"height":860})
                await p.goto("http://keyboard.test/index.html")
                await p.evaluate("updateStatus(true); setVideoEmpty('')")
                opener = p.locator("#manageTrigger")
                await opener.focus()
                await p.keyboard.press("Enter")
                menu = p.locator("#manageDropdown")
                self.assertTrue(await menu.is_visible())
                box = await menu.bounding_box()
                self.assertGreaterEqual(box["x"],-0.5)
                self.assertLessEqual(box["x"]+box["width"],width+0.5)
                self.assertEqual(await p.evaluate("document.documentElement.scrollWidth"),width)
                # #353：访客（无控制令牌）只看得到 7 个对外入口，内部工具默认隐藏。
                self.assertEqual(await menu.get_by_role("menuitem").count(),7)
                self.assertEqual(await menu.locator('[data-internal][hidden]').count(),4)
                # Compare resolved same-origin destinations, not whether the
                # HTML used "./" or "/". Keep the direct-to-editor query.
                links = await menu.get_by_role("menuitem").evaluate_all("els => els.map(a => a.href)")
                self.assertCountEqual(links, [
                    "http://keyboard.test/" + target for target in (
                        "console.html", "kickoff.html?edit=1", "host.html", "manage.html",
                        "meeting-agenda.html", "templates.html", "minutes.html",
                    )
                ])
                await p.keyboard.press("Escape")
                self.assertTrue(await menu.is_hidden())
                self.assertTrue(await opener.evaluate("e=>e===document.activeElement"))
                await p.locator("#btnCaptionSettings").click()
                settings = p.locator("#captionSettings")
                box = await settings.bounding_box()
                self.assertGreaterEqual(box["x"],-0.5)
                self.assertLessEqual(box["x"]+box["width"],width+0.5)
                await p.locator("#captionFontSize").select_option("large")
                await p.keyboard.press("Escape")
                self.assertTrue(await settings.is_hidden())

    async def test_kickoff_opens_from_stage_and_console_without_replacing_either(self):
        p = self.page
        await p.context.route("**/*", self.route)  # Include the rehearsal tab.
        for name, opener, role, label, kickoff_href in (
            # 大屏主菜单已改为会议主线：节目单入口叫「编排节目单」，并带 ?edit=1 直达编辑。
            ("index.html", "#manageTrigger", "menuitem", "编排节目单", "./kickoff.html?edit=1"),
            # 专家台首屏直接可点
            ("console-legacy.html", None, "link", "启动会彩排", "./kickoff.html"),
        ):
            with self.subTest(page=name):
                url = f"http://keyboard.test/{name}?control_token=fixture"
                await p.goto(url)
                if name == "index.html":
                    # 大屏页 2026-12-11 起不再挂会议主线流程条；菜单之外不应再有指向 console.html 的链接。
                    outside = await p.locator("a[href*='console.html']:not(#manageDropdown a)").evaluate_all(
                        "els => els.map(e => !!e.closest('[data-meeting-flow]'))")
                    self.assertTrue(all(outside), outside)
                    self.assertEqual(await p.locator("#manageDropdown [data-console-link]").count(), 1)
                if opener:
                    await p.locator(opener).click()
                source_url = p.url  # The console consumes its control token on load.
                link = p.get_by_role(role, name=label)
                self.assertEqual(await link.count(), 1)
                self.assertEqual(await link.get_attribute("href"), kickoff_href)
                async with p.expect_popup() as popup:
                    await link.click()
                desk = await popup.value
                await desk.get_by_role("button", name="编排节目单").wait_for(timeout=3500)
                self.assertTrue(desk.url.startswith("http://keyboard.test/kickoff.html"))
                self.assertEqual(p.url, source_url)
                self.assertTrue(await desk.locator("#take-button").is_disabled())
                await desk.close()
        self.assertEqual(self.commands, [])

    async def console_page(self):
        p=self.page
        await p.goto("http://keyboard.test/console-legacy.html?actor=regression")
        await p.locator("#btnLeaseAcquire").click()
        await p.wait_for_function("!document.querySelector('#btnFtb').disabled")
        snap = self.state.snapshot()
        await self.state.execute({"command_id":"seed-preview", "actor":"regression",
                                  "action":"preview_set", "args":{"scene":"holding","data":{"title":"键盘测试"}},
                                  "expected_revision":snap["revision"],"lease_id":snap["lease"]["id"]},
                                 deliver=self.bridge)
        await p.reload()
        await p.wait_for_function("!document.querySelector('#btnTake').disabled")
        return p

    async def test_take_shortcut_help_matches_the_expert_desk(self):
        p = await self.console_page()
        take = p.locator("#btnTake")
        hint = "Shift+Enter 直接上屏"
        await p.get_by_role("button", name="设置", exact=True).click()
        settings = p.get_by_role("dialog", name="编导台设置")
        help_text = await settings.inner_text()
        await settings.get_by_role("button", name="关闭设置").click()
        self.assertIn(hint, help_text)
        self.assertEqual(await take.get_attribute("aria-keyshortcuts"), "Shift+Enter")
        self.assertEqual(await take.get_attribute("title"), hint)
        self.assertNotIn("take", self.commands)

    async def test_take_shortcut_does_not_fire_from_modal_drawer(self):
        p=await self.console_page()
        # Only the expert shortcut can cut directly outside the drawer.
        old=self.state.snapshot()["program"]["scene"]
        self.assertNotEqual(old,self.state.snapshot()["preview"]["scene"])
        await p.locator("#btnPreflight").click()
        await p.get_by_role("dialog").get_by_role("button", name="操作记录", exact=True).focus()
        # Shift+Enter on the drawer's navigation button is not an on-air command.
        await p.keyboard.press("Shift+Enter")
        await p.wait_for_timeout(180)
        self.assertNotIn("take",self.commands)
        self.assertEqual(self.state.snapshot()["program"]["scene"],old)
        await p.keyboard.press("Escape")
        await p.locator("#btnTake").focus()
        await p.keyboard.press("Shift+Enter")
        await p.wait_for_function("document.querySelector('#btnTake').disabled")
        self.assertEqual(self.commands.count("take"),1)
        self.assertNotEqual(self.state.snapshot()["program"]["scene"],old)

    async def test_switching_drawer_section_preserves_external_opener(self):
        p=await self.console_page()
        trigger=p.locator("#btnPreflight")
        await trigger.focus()
        await p.keyboard.press("Enter")
        await p.get_by_role("dialog").get_by_role("button", name="操作记录", exact=True).click()
        self.assertEqual(await p.locator("#drawerTitle").inner_text(),"操作记录")
        await p.keyboard.press("Escape")
        self.assertTrue(await p.locator("#consoleDrawer").is_hidden())
        self.assertTrue(await trigger.evaluate("e=>e===document.activeElement"),
                        await p.evaluate("document.activeElement.tagName"))

if __name__ == "__main__":
    unittest.main()
