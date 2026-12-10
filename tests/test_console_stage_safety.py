"""Click the real console against the real, in-memory ShowState (no stage I/O)."""
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from server.show_state import ShowCommandError, ShowState
try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"


@unittest.skipIf(async_playwright is None, "Playwright is required for console browser checks")
class ConsoleSafety(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = ShowState(state_path="", audit_path="")
        self.state.set_stage_online(True, page="index.html")
        self.applied = 0

        class Bridge:
            def online(self):
                return True

            async def push_state(self, state):
                # Delivery deliberately happens before a stage reports application.
                return True
        self.bridge = Bridge()
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        options = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        self.browser = await pw.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(self.browser.close)
        self.page = await self.browser.new_page(viewport={"width": 1600, "height": 1000})
        await self.page.route("**/*", self.route)
        self.page.set_default_timeout(5000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        await self.page.goto("http://console.test/console-legacy.html?actor=regression")
        await self.page.locator("#btnLeaseAcquire").click()
        await self.page.wait_for_function("!document.getElementById('btnFtb').disabled")

    async def route(self, route):
        u = urlsplit(route.request.url)
        path = u.path
        if u.hostname != "console.test":
            return await route.abort()
        if path.startswith("/api/"):
            if path == "/api/show/state":
                self.state.update_stage_status({"applied_revision": self.applied})
            if path == "/api/show/command":
                try:
                    data = await self.state.execute(route.request.post_data_json, deliver=self.bridge)
                except ShowCommandError as e:
                    return await route.fulfill(status=e.status, json={"code": e.code, "msg": str(e)})
            elif path == "/api/show/preflight":
                data = self.state.preflight()
            elif path == "/api/show/audit":
                data = {"items": self.state.audit_items()}
            elif path == "/api/show/state":
                data = self.state.snapshot()
            else:
                data = {}
            return await route.fulfill(json={"code": 0, "data": data})
        if path in {"/console-legacy.html", "/assets/console.css", "/assets/console.js"}:
            return await route.fulfill(path=str(WEB / path[1:]))
        # Only the actual console and its stylesheet are required by these cases.
        return await route.fulfill(status=204, body="")

    async def external(self, action, args):
        snap = self.state.snapshot()
        return await self.state.execute({"command_id": f"seed-{snap['revision']}-{action}",
                                         "actor": "regression", "action": action, "args": args,
                                         "expected_revision": snap["revision"],
                                         "lease_id": snap["lease"]["id"]}, deliver=self.bridge)

    async def test_black_then_reload_then_restore_card(self):
        await self.external("program_set", {"scene": "qa_card", "confirm": True,
                                            "data": {"question": "谁先演示？", "asker": "主持人"}})
        self.applied = self.state.snapshot()["revision"]
        await self.page.reload()
        await self.page.locator("#btnFtb").click()
        self.assertEqual(self.state.snapshot()["program"]["scene"], "blackout")
        self.assertFalse(self.state.snapshot()["audio"]["muted"])  # Visual-only FTB.
        await self.page.reload()
        await self.page.wait_for_function("!document.getElementById('btnFtb').disabled")
        self.assertEqual(await self.page.locator("#btnFtb").get_attribute("aria-pressed"), "true")
        await self.page.locator("#btnFtb").click()
        p = self.state.snapshot()["program"]
        self.assertEqual((p["scene"], p["data"]["question"]), ("qa_card", "谁先演示？"))
        self.assertFalse(self.errors)

    async def test_ftb_restores_lower_third_without_reauthoring(self):
        await self.external("program_set", {"scene": "lower_third", "confirm": True,
                                            "data": {"name": "演示嘉宾", "title": "发言人"}})
        await self.page.reload()
        await self.page.locator("#btnFtb").click()
        await self.page.locator("#btnFtb").click()
        p = self.state.snapshot()["program"]
        self.assertEqual((p["scene"], p["data"].get("name")), ("lower_third", "演示嘉宾"))
        self.assertFalse(self.errors)

    async def test_hiding_captions_preserves_host_only_across_reload(self):
        await self.external("captions_set", {"visible": True, "mode": "host_only"})
        await self.page.reload()
        switch = self.page.locator("#btnCaptionsToggle")
        await switch.click()
        caps = self.state.snapshot()["captions"]
        self.assertEqual((caps["visible"], caps["mode"]), (False, "host_only"))
        await self.page.reload()
        await switch.click()
        caps = self.state.snapshot()["captions"]
        self.assertEqual((caps["visible"], caps["mode"]), (True, "host_only"))
        await self.page.get_by_label("字幕发言范围").select_option("all")
        await self.page.wait_for_function("!document.getElementById('btnCaptionsToggle').disabled")
        self.assertEqual(self.state.snapshot()["captions"]["mode"], "all")
        self.assertIn("待确认", await self.page.locator("#stateCaptions").inner_text())
        self.applied = self.state.snapshot()["revision"]
        await self.page.wait_for_function("document.getElementById('stateCaptions').textContent === '已开启'")
        self.assertFalse(self.errors)

    async def test_regular_black_cue_is_not_an_ftb(self):
        await self.external("program_set", {"scene": "blackout", "data": {"note": "换场"}})
        self.applied = self.state.snapshot()["revision"]
        await self.page.reload()
        await self.page.wait_for_function("!document.getElementById('btnFtb').disabled")
        self.assertEqual(await self.page.locator("#btnFtb").get_attribute("aria-pressed"), "false")

    async def test_recover_does_not_claim_live_before_stage_ack(self):
        await self.external("panic", {})
        self.applied = self.state.snapshot()["revision"]
        await self.page.reload()
        await self.page.locator("#btnRecover").click()
        rev = self.state.snapshot()["revision"]
        self.assertLess(self.applied, rev)
        self.assertEqual(self.state.snapshot()["program"]["scene"], "avatar_live")
        await self.page.wait_for_function("document.getElementById('toast').textContent.trim() !== ''")
        text = await self.page.locator("#toast").text_content()
        self.assertIn("等待舞台确认", text)
        self.applied = rev
        await self.page.wait_for_function("document.getElementById('toast').textContent.includes('舞台已确认')")
        self.assertIn("直播已恢复", await self.page.locator("#toast").text_content())
        self.assertFalse(self.errors)


if __name__ == "__main__":
    unittest.main()
