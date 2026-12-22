"""Isolated director and stage, real ShowState, HostRunner and loopback RTC.

Headless Chromium can keep both pages visible, so emulate the hidden page
and suspended animation callbacks. No physical projection or TTS required.
"""
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer

try:
    from aiortc import (AudioStreamTrack, RTCConfiguration, RTCPeerConnection,
                        RTCSessionDescription, VideoStreamTrack)
    from playwright.async_api import async_playwright, expect
except ImportError as exc:
    raise unittest.SkipTest(f"Loopback browser dependencies unavailable: {exc}") from exc

from host import runner
from server import host_routes, meeting_routes, rehearsal_plan, show_routes
from tests import test_rundown_start as opening


class BackgroundMeeting(unittest.IsolatedAsyncioTestCase):
    patched = opening.OpeningTest.patched
    dispose = opening.OpeningTest.dispose
    update = opening.OpeningTest.update
    save = opening.OpeningTest.save

    async def offer(self, request):
        body = await request.json()
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(pc.close)
        await pc.setRemoteDescription(RTCSessionDescription(sdp=body["sdp"], type="offer"))
        pc.addTrack(AudioStreamTrack())
        pc.addTrack(VideoStreamTrack())
        await pc.setLocalDescription(await pc.createAnswer())
        return web.json_response(dict(sdp=pc.localDescription.sdp, type="answer",
                                      sessionid=self.sid, audio_owner=True, voice="zh_meet_f01"))

    async def asyncSetUp(self):
        await opening.OpeningTest.asyncSetUp(self)
        root = self.path.parent
        self.patched(patch.dict(os.environ, KUNYU_REHEARSAL_ROOT=str(root / "liveplans")))
        self.patched(patch.object(host_routes, "runner", self.runner))
        for module in (runner, host_routes):
            self.patched(patch.object(module, "MINUTES_DIR", root))
        app = web.Application()
        self.state = show_routes.setup_show_routes(
            app, state_path=str(root / "room.json"), audit_path=str(root / "room.jsonl"))
        self.store = app[rehearsal_plan.REHEARSAL_READER][0]
        for key in ("opt", "rtc_manager", meeting_routes.REGISTRY_KEY, meeting_routes.LIFECYCLE_LOCK):
            app[key] = self.app[key]
        self.plan["cues"] = self.plan["cues"][1:]
        self.plan["cues"][1]["title"] = "嘉宾致辞"
        self.plan["cues"].append(dict(self.plan["cues"][0], id="last", title="总结", content="谢谢各位。"))
        await self.save(0)
        app.router.add_post("/offer", self.offer)
        host_routes.setup_host_routes(app)
        app.router.add_static("/", Path(__file__).resolve().parents[1] / "web")
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)

        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        browser = await pw.chromium.launch(executable_path=os.getenv("KUNYU_TEST_CHROMIUM") or None,
                                           args=["--autoplay-policy=no-user-gesture-required"])
        self.addAsyncCleanup(browser.close)
        ctx = await browser.new_context(viewport=dict(width=1366, height=768), locale="zh-CN")
        self.addAsyncCleanup(ctx.close)
        await ctx.add_init_script("""if(window===top && location.hostname==='127.0.0.1'){
            localStorage.setItem('kunyu_control_token_v1','fixture-only');
            localStorage.setItem('kunyu.last-rundown.v1','run-1'); window.KUNYU_ICE_SERVERS=[];
        }""")
        extra = {"/api/host/voices": dict(voices=self.catalog["voices"], default="zh_meet_f01"),
                 "/api/avatar": dict(avatars=[]), "/api/programme": dict(voice="zh_meet_f01"),
                 "/api/show/fixed-cache": {}, "/api/show/prewarm-agenda": {}, "/api/sessions": []}

        async def route(r):
            url = urlsplit(r.request.url)
            if url.hostname != "127.0.0.1" or url.port != server.port:
                return await r.abort()
            if url.path in extra:
                return await r.fulfill(json=dict(code=0, data=extra[url.path]))
            await r.continue_()

        await ctx.route("**/*", route)
        p = self.page = await ctx.new_page()
        await p.goto(str(server.make_url("/console-next.html?rehearsal=1&remote=1")))
        await expect(p.locator("#guideNext")).to_have_text("开始会议", timeout=12000)
        await expect(p.locator("#guideNext")).to_be_enabled(timeout=10000)
        async with ctx.expect_page() as opening_page:
            await p.locator("#guideNext").click()
        self.screen = await opening_page.value
        await expect(p.locator("#guideMode")).to_have_text("会议进行中", timeout=18000)
        await p.bring_to_front()
        await self.screen.evaluate("""() => {
            Object.defineProperty(document,'hidden',{value:true});
            Object.defineProperty(document,'visibilityState',{value:'hidden'});
            window.requestAnimationFrame = () => 0;
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        await expect(p.locator("#guideStage")).to_contain_text("后台", timeout=8000)
        await p.locator("#guideDetailTitle").click()
        await p.get_by_role("button", name="打开完整编导台", exact=True).click(timeout=5000)
        self.advance = p.locator("#list [data-a=advance]")
        await expect(self.advance).to_have_text("进入：嘉宾致辞", timeout=10000)
        self.assertFalse(self.state.snapshot()["stage"]["viewport"]["visible"])

    async def click_advance(self):
        async with self.page.expect_response("**/api/show/rundown/advance") as pending:
            await self.advance.click()
        return (await pending.value).status

    async def test_guest_and_host_cues_without_animation_frames(self):
        self.assertEqual(await self.click_advance(), 200)
        await expect(self.advance).to_have_text("进入：总结")
        self.assertEqual(await self.click_advance(), 200)
        self.assertEqual(self.runner.brain.current, 2)
        self.assertEqual(self.speak.call_count, 3)

    async def test_paused_audio_cannot_advance_or_replay(self):
        await self.screen.locator("#audio").evaluate("a => a.pause()")
        self.assertEqual(await self.click_advance(), 409)
        await expect(self.advance).to_have_text("核对状态")
        await self.advance.click()
        await expect(self.advance).to_have_text("进入：嘉宾致辞")
        self.assertEqual(self.runner.brain.current, 0)
        self.assertEqual(self.speak.call_count, 1)
