"""Loopback: real console, index, ShowState and primary WS, synthetic slide.
KUNYU_TEST_CHROMIUM=... python -m unittest tests.verify_director_take_receipt
"""
import asyncio
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright
from server import show_routes
from server.show_state import ShowState

WEB = Path(__file__).resolve().parents[1] / "web"
SLIDE = '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"><rect width="1280" height="720" fill="#c00"/></svg>'


async def wait_js(page, script):
    async with asyncio.timeout(6):
        while not await page.evaluate(script):
            await asyncio.sleep(.03)


class TakeReceipt(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env = patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "take-fixture"})
        env.start()
        self.addCleanup(env.stop)
        self.state = s = ShowState(state_path="", audit_path="")
        self.bridge = show_routes.StageBridge(s)
        s._preview = {"scene":"lower_third", "data":{"name":"年度战略发布","note":"kunyu:title-card"}}
        s._graphic["preview"] = s._graphic_args({"kind":"deck", "layout":"full", "id":"a"*32,
            "title":"主讲资料","text":"主讲资料", "page":3,"pages":7}, s._now())
        self.actions, self.acks, self.errors = [], [], []
        self.failure = ""
        self.offline = False
        self.hold, self.release = asyncio.Event(), asyncio.Event()
        app = web.Application()
        app[show_routes.SHOW_STATE], app[show_routes.SHOW_STAGE] = s, self.bridge

        async def state(q):
            if self.offline:
                return web.json_response({"message":"offline"}, status=503)
            response = await show_routes.show_state_get(q)
            if self.failure == "slow":
                self.failure = ""
                self.hold.set()
                await self.release.wait()
            return response

        async def command(q):
            payload = await q.json()
            action = payload["action"]
            if action != "lease_acquire":
                self.actions.append(action)
            if action == "graphic_take" and self.failure in ("before", "offline"):
                self.offline = self.failure == "offline"
                self.failure = ""
                return web.json_response({"message":"资料服务未响应"}, status=503)
            if self.failure == "queue" and action == "preview_set":
                self.hold.set()
                await self.release.wait()
            result = await show_routes.show_command_post(q)
            if action in ("take", "graphic_take"):
                self.acks.append(json.loads(result.text).get("data",{}).get("ack",{}).get("acked"))
            if (self.failure == "after" and action == "graphic_take" or
                    self.failure == "scene" and action == "take"):
                self.failure = ""
                return web.json_response({"message":"回执丢失"}, status=502)
            return result

        async def fixture(q):
            if q.path.startswith("/api/show/decks/"):
                if self.failure == "decode":
                    return web.Response(status=503)
                return web.Response(text=SLIDE, content_type="image/svg+xml")
            return web.json_response({"code":0,"data":{}})

        app.router.add_get("/api/show/state", state)
        app.router.add_post("/api/show/command", command)
        app.router.add_get("/api/show/ws", show_routes.show_ws)
        app.router.add_route("*","/api/{tail:.*}", fixture)
        app.router.add_static("/", str(WEB))
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        self.addCleanup(self.release.set)
        base = str(server.make_url("/"))
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        browser = await pw.chromium.launch(executable_path=os.getenv("KUNYU_TEST_CHROMIUM") or None)
        self.addAsyncCleanup(browser.close)
        self.stage = await browser.new_page()
        self.p = await browser.new_page(viewport={"width":1366,"height":900})
        for page in (self.stage, self.p):
            page.set_default_timeout(4500)
            page.on("pageerror", lambda err: self.errors.append(str(err)))
            await page.route("**/*", lambda r:r.continue_() if r.request.url.startswith(base) else r.abort())
        await self.stage.goto(base+"index.html?show_control=1&token=take-fixture")
        await self.p.goto(base+"console-next.html?rehearsal=1&token=take-fixture")
        await wait_js(self.p, "window.KunyuRehearsal?.status().connected")
        await self.p.evaluate("KunyuRehearsal.stop();KunyuRehearsal.acquire()")
        await wait_js(self.p, "KunyuRehearsal.status().writable && KunyuRehearsal.status().stageOnline")
        self.take = self.p.locator("#take")
        self.status = self.p.locator("#takeOutcome")
        self.slide = self.stage.locator("#stageDeckPage")

    async def receipt(self):
        await wait_js(self.p, """document.querySelector('#message')?.textContent.length>0 &&
            document.querySelector('#take').getAttribute('aria-busy')!=='true'""")
        return await self.p.inner_text("#message")

    async def test_partial_scene_is_visible_retry_only_the_slide(self):
        self.failure = "before"
        await self.take.click()
        msg = await self.receipt()
        self.assertEqual(self.actions, ["take", "graphic_take"])
        self.assertEqual(self.acks, [True])
        self.assertTrue(await self.stage.locator("#showLowerThird").is_visible())
        self.assertTrue(await self.slide.is_hidden())
        self.assertIn("场景已上屏",msg)
        self.assertIn("资料未上屏",await self.status.inner_text())
        self.assertEqual(await self.take.inner_text(),"仅重试资料")
        await self.take.click()
        await wait_js(self.stage, "document.querySelector('#stageDeckPage').naturalWidth>0")
        await wait_js(self.p, "document.querySelector('#take').getAttribute('aria-busy')!=='true'")
        self.assertEqual(self.actions,["take","graphic_take","graphic_take"])
        self.assertEqual(self.acks,[True,True])
        self.assertEqual(len(self.state.snapshot()["program"]["prev"]),1)
        self.assertTrue(await self.status.is_hidden())
        self.assertTrue(await self.take.is_disabled())
        self.assertEqual(self.errors,[])

    async def test_lost_reply_after_commit_does_not_offer_duplicate(self):
        self.failure = "after"
        await self.take.click()
        msg = await self.receipt()
        self.assertIn("资料已提交",msg)
        self.assertIn("未确认",msg)
        self.assertTrue(await self.take.is_disabled())
        self.assertTrue(await self.slide.is_visible())
        self.assertEqual(self.actions,["take","graphic_take"])

    async def test_uncertain_state_rechecks_without_writing(self):
        self.failure = "offline"
        await self.take.click()
        msg = await self.receipt()
        self.assertIn("待核对",msg)
        self.assertEqual(await self.take.inner_text(),"核对状态")
        self.offline = False
        await self.take.click()
        await wait_js(self.p, "document.querySelector('#take').textContent==='仅重试资料'")
        self.assertEqual(self.actions,["take","graphic_take"])

    async def test_failed_decode_is_not_success(self):
        self.failure = "decode"
        await self.take.click()
        msg = await self.receipt()
        self.assertEqual(self.acks,[True,False])
        self.assertIn("资料已提交",msg)
        self.assertIn("大屏未确认",await self.status.inner_text())
        self.assertTrue(await self.take.is_disabled())

    async def test_slow_poll_and_repeated_click_dont_replay_or_roll_back(self):
        self.failure = "slow"
        await self.p.evaluate("() => {window.slow = KunyuRehearsal.refresh()}")
        await asyncio.wait_for(self.hold.wait(),2)
        try:
            await self.take.dblclick()
            await self.receipt()
        finally:
            self.release.set()
        await self.p.evaluate("window.slow")
        self.assertEqual(self.actions,["take","graphic_take"])
        self.assertEqual(await self.p.evaluate("KunyuRehearsal.state.graphic?.program?.page"),3)
        self.assertTrue(await self.take.is_disabled())
        self.assertTrue(await self.slide.is_visible())

    async def test_lost_scene_reply_retries_only_graphic_then_loses_lease(self):
        self.failure = "scene"
        await self.take.click()
        msg = await self.receipt()
        self.assertEqual(self.actions,["take"])
        self.assertIn("场景已提交",msg)
        self.assertIn("大屏未确认",msg)
        self.assertEqual(await self.take.inner_text(),"仅重试资料")
        await self.p.evaluate("KunyuRehearsal.forgetControl()")
        self.assertTrue(await self.take.is_disabled())
        await self.take.evaluate("b=>b.onclick()")
        self.assertEqual(self.actions,["take"])

    async def test_queue_cannot_publish_a_replacement_preview(self):
        self.failure = "queue"
        await self.p.evaluate("""() => { window.edit = KunyuRehearsal.command('preview_set',
            {scene:'lower_third',data:{name:'替换稿'}}) }""")
        await asyncio.wait_for(self.hold.wait(),2)
        await self.take.click()
        self.release.set()
        await self.p.evaluate("window.edit")
        await self.receipt()
        self.assertEqual(self.actions,["preview_set"])
        self.assertEqual(self.state.snapshot()["program"]["scene"],"avatar_live")
