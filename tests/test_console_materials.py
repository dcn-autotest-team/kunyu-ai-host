"""Real ordinary-mode console + scoped KB HTTP API on an isolated loopback port."""
import asyncio
import os
import unittest
from urllib.parse import urlsplit

from tests.test_show_materials import ANSWER, QUESTION, MaterialsFixture
try:
    from playwright.async_api import async_playwright, expect
except ImportError:
    async_playwright = None


@unittest.skipUnless(async_playwright, "Playwright required for console checks")
class ConsoleMaterialsTest(MaterialsFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        options = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        browser = await pw.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page(viewport={"width": 390, "height": 844})
        self.page.set_default_timeout(5000)
        self.posts, self.errors = [], []
        self.page.on("request", lambda r: self.posts.append(urlsplit(r.url).path) if r.method == "POST" else None)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        url = str(self.client.make_url("/console-legacy.html?actor=test&token=desk-test"))
        origin = urlsplit(url).netloc
        await self.page.route("**/*", lambda r: r.continue_() if urlsplit(r.request.url).netloc == origin else r.abort())
        await self.page.goto(url)
        self.box = self.page.get_by_role("textbox", name="你想查什么？")

    async def open_lookup(self):
        # 专家台没有常驻的「现场助手」面板：从「屏幕资料」抽屉进入资料检索。
        await self.page.locator("#btnGraphicSource").click()
        await self.page.get_by_role("button", name="查本场资料", exact=True).click()
        await expect(self.box).to_be_focused()

    async def search(self, text=QUESTION):
        await self.box.fill(text)
        await self.page.get_by_role("button", name="查找", exact=True).click()

    async def test_normal_entry_rejects_a_weak_hit_and_clears_previous_draft_action(self):
        self.host = None
        self.seed_reference()
        self.add_pack("sample", "demo", "演练会议")
        await self.page.goto(str(self.client.make_url("/console.html?event_pack=sample&token=desk-test")))
        await self.page.get_by_role("button", name="仅查看", exact=True).click()
        await self.page.get_by_role("button", name="工具与诊断").click()
        await self.page.get_by_role("button", name="查看本场资料").click()
        box = self.page.locator(".kb-search")
        await expect(box).to_contain_text("资料索引已就绪")
        use = box.get_by_role("button", name="用这段资料")
        for q, expected in [("联调验收谁负责？", "李娜"), ("会议室 WiFi 密码是多少？", ""),
                            (QUESTION, "周三"), ("今天北京的天气怎么样？", "")]:
            await box.get_by_role("textbox").fill(q)
            await expect(use).to_be_hidden()
            await box.get_by_role("button", name="检索", exact=True).click()
            if expected:
                await expect(box.locator("p")).to_contain_text(expected)
                await expect(use).to_be_visible()
            else:
                await expect(box).to_contain_text("资料里没有直接答案")
                await expect(use).to_be_hidden()
                await expect(box.locator("p")).to_have_count(0)
        self.assertEqual(self.posts, ["/api/show/materials"] * 4)
        self.assertFalse(self.state.audit_items())
        self.assertFalse(self.errors)

    async def test_search_no_lease_then_spoken_draft_never_auto_sends_or_overwrites(self):
        await self.open_lookup()
        await self.search()
        await expect(self.page.locator("#materialExcerpt")).to_have_text(ANSWER)
        await expect(self.page.locator("#materialSource")).to_contain_text("现场手册 · 验收安排")
        await self.page.get_by_text("查看原文", exact=False).click()
        await expect(self.page.locator("#materialPassage")).to_contain_text("请随身携带工作证")
        for selector in ("#materialQuestion", "#btnMaterialFind", "#btnMaterialSpeech", "#btnMaterialGraphic"):
            rect = await self.page.locator(selector).bounding_box()
            self.assertGreaterEqual(rect["x"], 0)
            self.assertLessEqual(rect["x"] + rect["width"], 391)
        await self.page.get_by_role("button", name="放入播报草稿").click()
        say = self.page.get_by_role("textbox", name="播报内容")
        await expect(say).to_have_value(ANSWER)
        self.assertEqual(self.posts, ["/api/show/materials"])
        await say.fill("原来准备好的开场白")
        await self.page.locator("#sayType").select_option("chat")
        await self.page.locator("#sayInterrupt").check()
        await self.page.get_by_role("button", name="关闭面板").click()
        await self.open_lookup()
        await self.search()
        put = self.page.get_by_role("button", name="放入播报草稿")
        await put.click()
        await self.page.get_by_role("button", name="取消", exact=True).click()
        # Cancelling stays in research; the speech textbox is intentionally hidden.
        await expect(self.page.locator("#sayText")).to_have_value("原来准备好的开场白")
        await put.click()
        await self.page.get_by_role("button", name="替换草稿", exact=True).click()
        await expect(say).to_have_value(ANSWER)
        await expect(self.page.locator("#sayType")).to_have_value("echo")
        await expect(self.page.locator("#sayInterrupt")).not_to_be_checked()
        self.assertEqual(set(self.posts), {"/api/show/materials"})
        self.assertEqual(self.state.audit_items(), [])
        self.assertFalse(self.errors)

    async def test_rehearsal_by_name_and_meeting_change_blocks_old_graphic(self):
        host, self.host = self.host, None
        self.add_pack("pm", "afternoon", "下午场")
        await self.open_lookup()
        picker = self.page.get_by_label("选择要准备的会议")
        await expect(picker).to_have_value("")
        await expect(self.page.get_by_role("button", name="查找", exact=True)).to_be_disabled()
        await picker.select_option(label="下午场 · 2026-12-05")
        await self.search()
        await expect(self.page.locator("#materialExcerpt")).to_have_text("联调验收改在周五。")
        self.host = host
        await self.page.get_by_role("button", name="放入上屏草稿").click()
        await expect(self.page.locator("#materialStatus")).to_contain_text("会议已经变化")
        await expect(self.page.locator("#graphicText")).to_have_value("")
        await self.page.get_by_role("button", name="重新读取当前会议").click()
        await expect(self.page.locator("#materialMeeting")).to_have_text("当前会议：上午场")
        await self.search("海豚游泳")
        await expect(self.page.locator("#materialStatus")).to_contain_text("没找到")
        await expect(self.page.locator("#materialResult")).to_be_hidden()
        self.assertEqual(set(self.posts), {"/api/show/materials"})
        self.assertFalse(self.errors)

    async def test_graphic_stays_local_until_explicit_preview_and_keeps_citation(self):
        await self.page.locator("#btnLeaseAcquire").click()
        await self.open_lookup()
        await self.search()
        await self.page.get_by_role("button", name="放入上屏草稿").click()
        await expect(self.page.locator("#graphicText")).to_have_value("请随身携带工作证。" + ANSWER)
        await expect(self.page.get_by_role("button", name="确认上屏", exact=True)).to_be_disabled()
        self.assertIsNone(self.state.snapshot()["graphic"]["preview"])
        self.assertEqual(self.posts.count("/api/show/command"), 1)  # only explicit lease acquisition
        await self.page.get_by_role("button", name="预览资料", exact=True).click()
        await expect(self.page.locator("#graphicStatus")).to_contain_text("预览就绪")
        graphic = self.state.snapshot()["graphic"]
        self.assertIsNone(graphic["program"])
        self.assertEqual(graphic["preview"]["citations"][0]["title"], "现场手册")
        self.assertEqual(self.posts.count("/api/show/command"), 2)
        self.assertFalse(self.errors)

    async def test_editing_question_discards_a_late_reply(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def delay(route):
            if route.request.method == "POST":
                entered.set()
                await release.wait()
            await route.fallback()

        await self.page.route("**/api/show/materials*", delay)
        await self.open_lookup()
        await self.search()
        await asyncio.wait_for(entered.wait(), 2)
        await self.box.fill("另一个问题")
        async with self.page.expect_response(lambda r: "/api/show/materials" in r.url and r.request.method == "POST"):
            release.set()
        await expect(self.page.locator("#materialResult")).to_be_hidden()
        await expect(self.page.locator("#materialStatus")).to_contain_text("再点")
        self.assertEqual(set(self.posts), {"/api/show/materials"})
        self.assertFalse(self.errors)
