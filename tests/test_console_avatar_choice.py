"""Real remote-rehearsal UI with isolated in-memory show and avatar API."""
import asyncio
import os
import unittest
from pathlib import Path

try:
    from playwright.async_api import async_playwright
except ImportError:  # optional browser suite
    async_playwright = None


@unittest.skipUnless(async_playwright, "playwright 未安装")
class AvatarChoiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(
            executable_path=os.environ.get("CHROMIUM_EXECUTABLE") or None,
            args=["--no-sandbox"])
        self.page = await self.browser.new_page(viewport={"width": 1500, "height": 1000})
        self.root = Path(__file__).resolve().parents[1] / "web"
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.posts = []
        self.reject = False
        self.choices = [("tpl_t16", "会议室"), ("tpl_t22", "深蓝主持"),
                        ("tpl_t23", "另一形象"), ("custom", "自定义")]
        self.active = "tpl_t16"
        await self.page.route("**/*", self.route)
        await self.page.add_init_script("""sessionStorage.setItem('kunyu_show_actor_v1','tester');
            localStorage.setItem('kunyu_show_lease_v1','{"id":"lease","actor":"tester"}')""")
        await self.page.goto("http://127.0.0.1/console-next.html?rehearsal=1&remote=1")
        self.page.set_default_timeout(4000)
        await self.page.locator('[data-tab="sources"]').click()
        await self.page.get_by_text("会议室", exact=True).first.wait_for()
        self.enable = self.page.get_by_role("button", name="启用此形象", exact=True)

    async def asyncTearDown(self):
        self.release.set()
        await self.browser.close()
        await self.pw.stop()

    async def route(self, r):
        from urllib.parse import urlparse
        path = urlparse(r.request.url).path
        if path == "/api/avatar":
            data = [{"avatar_id": key, "name": name, "in_use": key == self.active,
                     "status": "completed", "renderable": key == self.active}
                    for key, name in self.choices]
            await r.fulfill(json={"code": 0, "data": {"avatars": data}})
        elif path == "/api/show/state":
            await r.fulfill(json={"code": 0, "data": {"revision": 1,
                "program": {"scene": "avatar_live"}, "preview": {"scene": "avatar_live"},
                "lease": {"actor": "tester", "id": "lease", "expires_at": 9000000000000},
                "stage": {"online": True}, "avatar": {"desired": "connected", "conn":"connected"}}})
        elif path == "/api/avatar/activate":
            body = r.request.post_data_json
            self.posts.append(body)
            self.started.set()
            await self.release.wait()
            if self.reject:
                await r.fulfill(status=409, json={"code": -1, "msg": "会议进行中，请结束后再切换"})
            else:
                self.active = body["avatar_id"]
                await r.fulfill(json={"code": 0, "data": {"avatar_id": self.active, "changed": True}})
        elif (self.root / path.lstrip("/")).is_file():
            await r.fulfill(path=self.root / path.lstrip("/"))
        else:
            await r.fulfill(status=404, body="Not found")

    async def select(self, key):
        await self.page.get_by_role("button", name="更换形象", exact=True).click()
        await self.page.locator('#hostLibrary [data-id="%s"]' % key).click()

    async def test_selected_before_activation_is_not_a_programme_source(self):
        await self.select("tpl_t22")
        self.assertFalse(await self.enable.is_disabled())
        self.assertTrue(await self.page.locator("#apply").is_disabled())
        self.assertEqual(self.posts, [])

    async def test_inflight_reply_cannot_activate_new_selection(self):
        await self.select("tpl_t22")
        await self.enable.click()
        await asyncio.wait_for(self.started.wait(), timeout=3)
        await self.select("tpl_t23")
        self.release.set()
        await self.page.locator(".avatar-link small").filter(has_text="已切换").wait_for()
        self.assertEqual(self.posts, [{"avatar_id": "tpl_t22", "force": False}])
        meta = await self.page.locator(".host-identity > span").inner_text()
        self.assertIn("待启用", meta)
        self.assertIn("深蓝主持", meta)
        self.assertIn("舞台重连未确认", await self.page.locator(".avatar-link small").inner_text())
        self.assertFalse(await self.enable.is_disabled())
        await self.select("tpl_t22")
        self.assertTrue(await self.enable.is_disabled())

    async def test_preview_only_never_offers_switch(self):
        await self.select("custom")
        self.assertTrue(await self.enable.is_disabled())
        self.assertTrue(await self.page.get_by_role("button", name="强制切换（会中断画面）").is_disabled())
        self.assertEqual(self.posts, [])

    async def test_meeting_rejection_never_falls_back_to_force(self):
        self.reject = True
        self.release.set()
        await self.select("tpl_t22")
        await self.enable.click()
        await self.page.locator(".avatar-link small").filter(has_text="会议进行中").wait_for()
        self.assertEqual(self.posts, [{"avatar_id": "tpl_t22", "force": False}])
        self.assertIn("会议室", await self.page.locator(".host-identity > span").inner_text())
