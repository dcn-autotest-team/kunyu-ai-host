"""Browser-level operator path; all requests stay inside the in-memory ShowState fixture."""
import shutil
import subprocess
import unittest
from pathlib import Path

from tests import test_console_stage_safety as safety

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "the offline JS controller suite needs Node")
class DirectorController(unittest.TestCase):
    def test_offline_controller(self):
        subprocess.run(["node", "--test", str(ROOT / "tests/console_director.test.cjs")],
                       check=True, cwd=ROOT)


@unittest.skipIf(safety.async_playwright is None, "Playwright required")
class DirectorJourney(unittest.IsolatedAsyncioTestCase):
    # Real page and in-memory command service, identical to our stage safety checks.
    async def asyncSetUp(self):
        self.commands = []
        await safety.ConsoleSafety.asyncSetUp(self)

    async def route(self, route):
        if route.request.url.endswith("/api/show/command"):
            self.commands.append(route.request.post_data_json["action"])
        await safety.ConsoleSafety.route(self, route)

    async def test_first_screen_and_chinese_status_copy(self):
        # The first screen is a live desk, not an open tutorial or decorative instruments.
        page = self.page
        await page.set_viewport_size({"width": 1366, "height": 768})
        await page.evaluate("scrollTo(0,0)")
        for selector in ("#directorOutput", ".pvw-monitor", "#btnFtb", "#btnPanic",
                         "#avatarStatus", "#stateAudio", "#stateCaptions"):
            box = await page.locator(selector).bounding_box()
            self.assertIsNotNone(box, selector)
            self.assertGreaterEqual(box["y"], 0, selector)
            self.assertLessEqual(box["y"] + box["height"], 768, selector)
        # 专家台是唯一工作区：大屏与录制常显，不再需要展开折叠面板。
        self.assertTrue(await page.locator("#btnRecToggle").is_visible())
        self.assertTrue(await page.locator("#btnBigToggle").is_visible())
        self.assertIn("只黑画面，不静音", await page.locator("#btnFtb").inner_text())
        self.assertIn("静音", await page.locator("#btnPanic").inner_text())
        self.assertIn("本机监听", await page.locator(".monitor-switch").inner_text())
        jargon = r"\b(?:PGM|PVW|TAKE|FTB|PANIC|ROLLBACK|RECOVER|STANDBY|FRAME|SYNC|GO|REV)\b"
        self.assertNotRegex(await page.locator("body").inner_text(), jargon)
        await page.locator("#btnPreflight").click()
        self.assertNotRegex(await page.locator("#consoleDrawer").inner_text(), jargon + r"|媒体连接 idle|舞台 WS")
        await page.locator("#drawerClose").click()
        self.assertEqual(self.commands, ["lease_acquire"])
        self.assertFalse(self.errors)

    async def test_first_visit_preview_take_verify_and_clear(self):
        page = self.page
        # Fixture acquires the lease through the ordinary button. No other startup command.
        self.assertEqual(self.commands, ["lease_acquire"])
        self.assertTrue(await page.locator("#directorGuide").is_hidden())
        await page.locator("#directorGuideToggle").click()
        await page.locator("#directorGuideNext").press("Shift+Enter")
        await page.locator("#directorGuideNext").click()
        self.assertIn("嘉宾名牌", await page.locator("#directorGuideText").inner_text())
        # 专家台常驻诊断区，但默认收起；键盘展开后可见。
        summary = page.locator("#expertDetails > summary")
        self.assertTrue(await page.locator(".trace-strip").is_hidden())
        await summary.focus()
        await summary.press("Shift+Enter")
        self.assertFalse(await page.locator("#expertDetails").evaluate("e => e.open"))
        await summary.press("Enter")
        self.assertTrue(await page.locator(".trace-strip").is_visible())
        self.assertEqual(self.commands, ["lease_acquire"])
        await page.locator("#directorGuideClose").click()
        # A normal scene: dirty editing cannot cut; PVW and PGM are independent.
        await page.locator('.source[data-scene="lower_third"]').click()
        await page.locator("#pvName").fill("测试嘉宾")
        self.assertTrue(await page.locator("#btnTake").is_disabled())
        await page.locator("#btnPreviewSet").click()
        await page.wait_for_function("!document.querySelector('#btnTake').disabled")
        self.assertNotEqual(self.state.snapshot()["program"]["scene"], "lower_third")
        await page.locator("#btnTake").click()
        await page.wait_for_function("document.querySelector('#programSync').textContent.includes('等待舞台确认')")
        self.applied = self.state.snapshot()["revision"]
        await page.wait_for_function("document.querySelector('#programSync').textContent === '舞台已应用'")
        self.assertEqual(self.state.snapshot()["program"]["data"]["name"], "测试嘉宾")
        # DSK overlay is separate from scene TAKE; clear must not undo that scene.
        await page.locator("#btnGraphicSource").click()
        await page.locator("#graphicText").fill("演示资料 A")
        await page.locator("#btnGraphicPreview").click()
        await page.wait_for_function("!document.querySelector('#btnGraphicTake').disabled")
        await page.locator("#graphicText").fill("演示资料 B")
        self.assertTrue(await page.locator("#btnGraphicTake").is_disabled())
        await page.locator("#btnGraphicPreview").click()
        await page.locator("#btnGraphicTake").click()
        await page.locator("#btnGraphicSource").click()
        await page.locator("#btnGraphicClear").click()
        await page.wait_for_function("document.querySelector('#consoleDrawer').hidden")
        snapshot = self.state.snapshot()
        self.assertIsNone(snapshot["graphic"]["program"])
        self.assertIsNone(snapshot["graphic"]["preview"])
        self.assertEqual(snapshot["program"]["scene"], "lower_third")
        self.assertEqual([c for c in self.commands if c != "lease_renew"],
                         ["lease_acquire", "preview_set", "take", "graphic_preview",
                          "graphic_preview", "graphic_take", "graphic_clear"])
        self.assertFalse(self.errors)

    async def test_drawer_focus_and_return_without_sending(self):
        page = self.page
        opener = page.locator("#btnGraphicSource")
        await opener.click()
        self.assertEqual(await page.evaluate("document.activeElement.id"), "graphicText")
        await page.locator('#consoleDrawer [data-drawer-jump="speech"]').click()
        self.assertEqual(await page.evaluate("document.activeElement.id"), "sayText")
        await page.keyboard.press("Escape")
        self.assertTrue(await opener.evaluate("b => document.activeElement === b"))
        self.assertEqual(self.commands, ["lease_acquire"])

    async def test_speech_shortcut_obeys_the_same_session_guard_as_send(self):
        page = self.page
        await page.locator("#btnGraphicSource").click()
        await page.locator('#consoleDrawer [data-drawer-jump="speech"]').click()
        speech = page.locator("#sayText")
        await speech.fill("隔离播报")
        self.assertTrue(await page.locator("#btnSay").is_disabled())
        await speech.press("Control+Enter")
        self.assertEqual(self.commands, ["lease_acquire"])
        self.assertIn("连接数字人", await page.locator("#sayHint").inner_text())
        self.state.update_stage_status({"sessionid": "4242", "conn": "connected"})
        await page.wait_for_function("!document.getElementById('btnSay').disabled")
        async with page.expect_request(lambda r: r.url.endswith("/api/show/command")):
            await speech.press("Control+Enter")
        self.assertEqual(self.commands, ["lease_acquire", "say_text"])

    async def test_drawer_keeps_emergency_hold_and_recovery(self):
        page = self.page
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.locator("#btnGraphicSource").click()
        drawer = page.get_by_role("dialog", name="屏幕资料")
        panic = drawer.locator("#btnPanic")
        self.assertTrue(await panic.is_visible())
        await panic.click()
        self.assertEqual(self.commands, ["lease_acquire"])
        await panic.focus()
        await page.keyboard.down("Space")
        try:
            await drawer.locator("#btnRecover").wait_for()
        finally:
            await page.keyboard.up("Space")
        self.assertTrue(self.state.snapshot()["audio"]["muted"])
        await drawer.locator('[data-drawer-jump="speech"]').click()
        self.state.update_stage_status({"sessionid": "4242", "conn": "connected"})
        await page.wait_for_function("document.getElementById('sayHint').textContent.includes('紧急遮断')")
        self.assertTrue(await page.locator("#btnSay").is_disabled())
        await page.locator("#sayText").fill("尚未恢复，不应播报")
        await page.locator("#sayText").press("Control+Enter")
        drawer = page.get_by_role("dialog", name="数字人播报")
        panic = drawer.locator("#btnPanic")
        await drawer.locator("#btnRecover").click()
        await panic.wait_for()
        self.assertFalse(self.state.snapshot()["audio"]["muted"])
        await page.keyboard.press("Escape")
        self.assertTrue(await page.locator(".deck-keys #btnPanic").is_visible())
        self.assertEqual(self.commands, ["lease_acquire", "panic", "recover"])
        self.assertFalse(self.errors)

    async def test_small_viewport_safety_and_preferences(self):
        await self.page.set_viewport_size({"width": 390, "height": 844})
        await self.page.locator("#directorGuideToggle").click()
        await self.page.locator("#directorGuideClose").click()
        await self.page.reload()
        # 工作区固定为专家台，刷新后不会退回别的模式。
        self.assertEqual(await self.page.locator("#directorMode").count(), 0)
        self.assertEqual(
            await self.page.locator("body").get_attribute("data-director-view"), "expert")
        self.assertFalse(await self.page.locator("#directorGuide").is_visible())
        await self.page.locator("#directorGuideToggle").click()
        for sel in ["#directorGuideStep", "#btnPanic", "#btnFtb", "#programSync"]:
            self.assertTrue(await self.page.locator(sel).is_visible(), sel)
        self.assertTrue(await self.page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth + 1"))

    async def test_expert_first_view_and_mobile_safety_dock(self):
        page = self.page
        for width, height in [(1440, 900), (1024, 768), (390, 844), (320, 700)]:
            await page.set_viewport_size({"width": width, "height": height})
            await page.evaluate("window.scrollTo(0,0)")
            for selector in ["#btnTake", "#btnPanic", "#btnFtb", "#btnRollback"]:
                # 视口切换后让布局落一帧再判定，避免读到切换中途的坐标。
                try:
                    await page.wait_for_function("""sel => {
                        const e = document.querySelector(sel);
                        if (!e) return false;
                        const r = e.getBoundingClientRect(), x = r.x+r.width/2, y = r.y+r.height/2;
                        return x >= 0 && x < innerWidth && y >= 0 && y < innerHeight &&
                              e.contains(document.elementFromPoint(x,y));
                    }""", arg=selector, timeout=2000)
                except Exception as exc:  # noqa: BLE001
                    self.fail("%s 在 %spx 宽度下不可点：%s" % (selector, width, exc))
            if width <= 700:
                await page.evaluate("window.scrollTo(0,document.body.scrollHeight)")
                try:
                    await page.wait_for_function("""() => {
                        const e = document.getElementById('btnPanic'), r = e.getBoundingClientRect();
                        return r.top > innerHeight - 130 && r.bottom <= innerHeight &&
                            e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
                    }""", timeout=2000)
                except Exception as exc:  # noqa: BLE001
                    self.fail("移动端安全坞在 %spx 宽度下没有贴底：%s" % (width, exc))
                await page.evaluate("window.scrollTo(0,0)")
            self.assertTrue(await page.locator("#eventLogPanel").is_hidden())
            self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"), width)
        visible = await page.locator("body").inner_text()
        for jargon in ["STANDBY", "ARMED", "NO SIGNAL", "ROLLBACK", "PGM", "PVW", "待编排环节"]:
            self.assertNotIn(jargon, visible)
        self.assertEqual(self.commands, ["lease_acquire"])
