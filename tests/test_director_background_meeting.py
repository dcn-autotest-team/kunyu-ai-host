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

import asyncio
from host import runner
from server import host_routes, meeting_routes, rehearsal_plan, show_routes
from tests import test_rundown_start as opening


class IdleAudioTrack(AudioStreamTrack):
    """Like the production show audio track: no RTP frames while nobody speaks."""
    async def recv(self):
        await asyncio.Event().wait()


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
        pc.addTrack(IdleAudioTrack())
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
        self.show_bridge = app[show_routes.SHOW_STAGE]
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
        await p.locator("#guideNext").click()
        await expect(p.locator("#guideStageDialog")).to_be_visible(timeout=5000)
        async with ctx.expect_page() as opening_page:
            await p.locator("#guideStageOpen").click()
        self.screen = await opening_page.value
        await expect(p.locator("#guideNext")).to_be_enabled(timeout=12000)
        await p.locator("#guideNext").click()
        await expect(p.locator("#guideMode")).to_have_text("会议进行中", timeout=18000)
        await p.bring_to_front()
        await self.screen.evaluate("""() => {
            Object.defineProperty(document,'hidden',{value:true});
            Object.defineProperty(document,'visibilityState',{value:'hidden'});
            window.requestAnimationFrame = () => 0;
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        await expect(p.locator("#guideStage")).to_contain_text("大屏已连接", timeout=8000)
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
        self.assertEqual(self.runner.brain.current, 0)
        self.assertEqual(self.speak.call_count, 1)
        # A definitive 409 clears the pending-check state: the next click is
        # offered again (and is rejected again while audio stays paused), not
        # trapped behind a stale "核对当前环节" button.
        await expect(self.advance).to_have_text("进入：嘉宾致辞", timeout=5000)
        self.assertEqual(await self.click_advance(), 409)
        self.assertEqual(self.runner.brain.current, 0)

    async def test_lease_takeover_then_hidden_rundown_take(self):
        bridge = self.show_bridge
        snap = self.state.snapshot()
        self.assertEqual(bridge.stage_plan, "run-1")
        self.assertTrue(snap["stage"]["online"])
        self.assertFalse(snap["stage"]["viewport"]["visible"])
        lease = snap["lease"]
        self.assertIsNotNone(lease)
        taken = await self.state.execute({
            "command_id": "b" * 32,
            "actor": "console-next-other",
            "action": "lease_takeover",
            "args": {"expected_lease_id": lease["id"], "ttl_sec": 300, "rundown_id": "run-1"},
            "lease_id": None,
            "expected_revision": snap["revision"],
        }, deliver=bridge)
        # Takeover keeps the stage bound to the same plan and pushes the new
        # lease to it without bumping the programme revision.
        self.assertEqual(self.state.snapshot()["revision"], snap["revision"])
        self.assertEqual(bridge.stage_plan, "run-1")
        self.assertTrue(self.state.snapshot()["stage"]["online"])
        out = await self.state.execute({
            "command_id": "c" * 32,
            "actor": "console-next-other",
            "action": "rundown_take",
            "args": {"scene": "avatar_live",
                     "data": {"rundown_id": "run-1", "cue_id": "cue-x"}},
            "lease_id": taken["lease_id"],
            "expected_revision": snap["revision"],
        }, deliver=bridge, internal=True)
        self.assertFalse(out.get("degraded"))
        self.assertTrue(out["ack"].get("acked"))
        self.assertTrue(out["ack"].get("background"))

    async def test_fresh_stage_reopened_hidden_midmeeting_advance(self):
        ctx = self.screen.context
        url = self.screen.url
        await self.screen.close()
        fresh = await ctx.new_page()
        await fresh.goto(url)
        await fresh.evaluate("""() => {
            Object.defineProperty(document,'hidden',{value:true});
            Object.defineProperty(document,'visibilityState',{value:'hidden'});
            window.requestAnimationFrame = () => 0;
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        st = None
        for _ in range(80):
            st = await self.page.evaluate(
                "fetch('/api/show/state').then(r=>r.json()).then(b=>b.data)")
            if (st["stage"]["online"] and st["avatar"]["conn"] == "connected"
                    and st["stage"].get("viewport", {}).get("visible") is False
                    and st["stage"].get("applied_revision") == st["revision"]):
                break
            await self.page.wait_for_timeout(250)
        self.assertTrue(st["stage"]["online"])
        self.assertEqual(st["stage"]["applied_revision"], st["revision"])
        # Let the console's own state poll settle on the fresh hidden stage.
        await self.page.wait_for_function(
            """() => window.KunyuRehearsal?.state?.stage?.online === true &&
                     window.KunyuRehearsal?.state?.stage?.applied_revision ===
                     window.KunyuRehearsal?.state?.revision""", timeout=8000)
        await self.page.wait_for_timeout(300)
        self.assertEqual(await self.click_advance(), 200)
        self.assertEqual(self.runner.brain.current, 1)
