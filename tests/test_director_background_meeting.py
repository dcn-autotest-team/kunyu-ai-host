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
        self.offers.append(body)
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
        self.offers = []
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
                                           args=["--autoplay-policy=no-user-gesture-required",
                                                 "--disable-features=WebRtcHideLocalIpsWithMdns"])
        self.addAsyncCleanup(browser.close)
        ctx = await browser.new_context(viewport=dict(width=1366, height=768), locale="zh-CN")
        self.addAsyncCleanup(ctx.close)
        await ctx.add_init_script("""if(window===top && location.hostname==='127.0.0.1'){
            localStorage.setItem('kunyu_control_token_v1','fixture-only');
            localStorage.setItem('kunyu.last-rundown.v1','run-1'); window.KUNYU_ICE_SERVERS=[];
        }""")
        extra = {"/api/host/voices": dict(voices=self.catalog["voices"], default="zh_meet_f01"),
                 "/api/avatar": dict(avatars=[]), "/api/programme": dict(voice="zh_meet_f01"),
                 "/api/show/fixed-cache": {}, "/api/show/prewarm-agenda": {}, "/api/sessions": [],
                 "/api/admin/sessions": dict(sessions=[{"sessionid": self.sid, "REF_FILE": "***"}])}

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
        await self.hide_page(self.screen)
        await expect(p.locator("#guideStage")).to_contain_text("大屏已连接", timeout=8000)
        self.advance = p.locator("#guideNext")
        await expect(self.advance).to_have_text("下一步：嘉宾致辞", timeout=10000)
        await expect(self.advance).to_be_enabled(timeout=10000)
        self.assertFalse(self.state.snapshot()["stage"]["viewport"]["visible"])

    async def hide_page(self, page):
        await page.evaluate("""() => {
            window.__qaHidden = true;
            Object.defineProperty(document,'hidden',{configurable:true,get:()=>window.__qaHidden});
            Object.defineProperty(document,'visibilityState',{configurable:true,
                get:()=>window.__qaHidden?'hidden':'visible'});
            window.requestAnimationFrame = () => 0;
            document.dispatchEvent(new Event('visibilitychange'));
        }""")

    async def wait_show(self, predicate, timeout=10000):
        last = None
        for _ in range(max(1, timeout // 250)):
            last = await self.page.evaluate(
                "fetch('/api/show/state').then(r=>r.json()).then(b=>b.data)")
            if predicate(last):
                return last
            await self.page.wait_for_timeout(250)
        self.fail("show state condition not met: %r" % (last,))

    async def wait_console_state(self):
        await self.page.wait_for_function(
            """() => window.KunyuRehearsal?.state?.stage?.online === true &&
                     window.KunyuRehearsal?.state?.stage?.applied_revision ===
                     window.KunyuRehearsal?.state?.revision""", timeout=8000)

    async def wait_guide_ready(self, title="嘉宾致辞", timeout=15000):
        deadline = asyncio.get_running_loop().time() + timeout / 1000.0
        acquire = self.page.locator("#rbAcquire")
        nxt = self.page.locator("#guideNext")
        last = ""
        while True:
            if await acquire.count() and await acquire.is_visible():
                await acquire.click()
            if await nxt.count() and await nxt.is_visible():
                last = (await nxt.inner_text()).strip()
                if ("下一步：" + title) in last and await nxt.is_enabled():
                    self.advance = nxt
                    return
            if asyncio.get_running_loop().time() >= deadline:
                self.fail("guideNext not ready: %r" % (last,))
            await self.page.wait_for_timeout(200)


    async def test_hidden_stage_survives_watchdog_while_console_mirror_visible(self):
        # 2026-12-25 生产回归：新版编导台直播预览把只读监视器 iframe 作为
        # 可见 viewer 连上控制面。若看护器把只读监视器当成“有人接班”，后台
        # 大屏每 ~12s 被 4009 踢一次，RTC 关闭导致播报无声、编导台反复要求
        # 打开大屏。真实 ShowState/WS 下等过宽限期仍必须保持同一主舞台。
        ws_before = self.show_bridge.stage_ws
        self.assertIsNotNone(ws_before)
        self.assertFalse(self.state.snapshot()["stage"]["viewport"]["visible"])
        await expect(self.page.locator("#guideSurface")).to_be_visible(timeout=8000)
        await expect(self.page.locator("#guideSurfaceTag")).to_have_text("后台大屏 · 实况")
        self.assertEqual(await self.page.locator("#guideLive").count(), 0)
        await self.page.wait_for_timeout(16000)
        snap = self.state.snapshot()
        self.assertTrue(snap["stage"]["online"])
        self.assertFalse(snap["stage"]["viewport"]["visible"])
        self.assertIs(self.show_bridge.stage_ws, ws_before)
        self.assertEqual(self.runner.brain.current, 0)

    async def test_hidden_frozen_audio_clock_still_advances(self):
        await self.screen.locator("#audio").evaluate("""a => {
            Object.defineProperty(a, 'currentTime', {configurable: true, get: () => 0});
        }""")
        self.assertEqual(await self.click_advance(), 200)
        await expect(self.advance).to_have_text("下一步：总结")
        self.assertEqual(self.runner.brain.current, 1)

    async def test_hidden_visibility_hide_race_advances_without_waiting_for_heartbeat(self):
        # Stage was visible for a moment, then hidden and the operator clicks
        # immediately: the HTTP advance can overtake the viewport report.
        await self.screen.evaluate("""() => {
            window.__qaHidden = false;
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        await self.wait_show(lambda s: s["stage"].get("viewport", {}).get("visible") is True)
        await self.screen.evaluate("""() => {
            window.__qaHidden = true;
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        self.assertEqual(await self.click_advance(), 200)
        self.assertEqual(self.runner.brain.current, 1)

    async def test_reload_stage_midmeeting_resumes_masked_voice_and_advances_hidden(self):
        await self.screen.reload()
        await self.hide_page(self.screen)
        await self.wait_show(lambda s: (
            s["stage"]["online"] and s["stage"].get("applied_revision") == s["revision"]
            and s["avatar"]["conn"] == "connected"))
        self.assertTrue(self.offers)
        last = self.offers[-1]
        self.assertEqual(last.get("resume"), self.sid)
        self.assertNotIn("new_session", last)
        await self.wait_console_state()
        await self.page.wait_for_timeout(300)
        self.assertEqual(await self.click_advance(), 200)
        self.assertEqual(self.runner.brain.current, 1)

    async def test_muted_stage_audio_blocks_and_recovers_after_unmute(self):
        before = self.state.snapshot()["program"]
        # Mute through the stage's real surface control path (the video's
        # native mute indicator drives pageAudioMuted/applyViewerAudio).
        await self.screen.locator("#video").evaluate("""v => {
            v.muted = false; v.dispatchEvent(new Event('volumechange'));
            v.muted = true; v.dispatchEvent(new Event('volumechange'));
        }""")
        self.assertTrue(await self.screen.locator("#video").evaluate("v => v.muted"))
        # The visible Next confirm gesture restores the muted stage surface
        # before submitting the advance, so the show advances once.
        self.assertEqual(await self.click_advance(), 200)
        self.assertEqual(self.runner.brain.current, 1)
        self.assertFalse(await self.screen.locator("#video").evaluate("v => v.muted"))
        self.assertNotEqual(self.state.snapshot()["program"]["data"], before["data"])

    async def test_console_reload_midmeeting_recovers_and_advances_hidden(self):
        await self.page.reload()
        await self.page.wait_for_load_state("domcontentloaded")
        # The reloaded console may be read-only until it reacquires the lease;
        # the stage page and its hidden media stay untouched.
        await self.wait_guide_ready("嘉宾致辞")
        self.assertEqual(await self.click_advance(), 200)
        self.assertEqual(self.runner.brain.current, 1)

    async def test_reloaded_console_resumes_paused_stage_audio_via_named_window(self):
        # 编导台整页刷新后不再持有大屏 window 句柄；仍需通过具名窗口恢复被
        # 浏览器暂停的大屏声音，否则后台回执会一直拒绝“下一步”。
        await self.screen.locator("#audio").evaluate("a => a.pause()")
        self.assertTrue(await self.screen.locator("#audio").evaluate("a => a.paused"))
        await self.page.reload()
        await self.page.wait_for_load_state("domcontentloaded")
        await self.wait_guide_ready("嘉宾致辞")
        self.assertEqual(await self.click_advance(), 200)
        self.assertEqual(self.runner.brain.current, 1)
        self.assertFalse(await self.screen.locator("#audio").evaluate("a => a.paused"))

    async def test_stage_closed_then_reopened_from_console_advances(self):
        ctx = self.screen.context
        await self.screen.close()
        await self.wait_show(lambda s: s["stage"]["online"] is False)
        self.assertEqual(self.runner.brain.current, 0)
        await self.page.wait_for_function(
            "() => window.KunyuRehearsal?.state?.stage?.online === false", timeout=8000)
        await expect(self.advance).to_have_text("打开大屏", timeout=8000)
        await self.advance.click()
        fresh = None
        for _ in range(40):
            fresh = next((p for p in ctx.pages if not p.is_closed() and "index.html" in p.url), None)
            if fresh:
                break
            await self.page.wait_for_timeout(100)
        self.assertIsNotNone(fresh)
        await fresh.wait_for_load_state("domcontentloaded")
        await self.hide_page(fresh)
        await self.wait_show(lambda s: (
            s["stage"]["online"] and s["stage"].get("applied_revision") == s["revision"]))
        await self.wait_console_state()
        await expect(self.advance).to_have_text("下一步：嘉宾致辞", timeout=8000)
        await expect(self.advance).to_be_enabled(timeout=8000)
        self.assertEqual(await self.click_advance(), 200)
        self.assertEqual(self.runner.brain.current, 1)

    async def test_double_click_advance_only_advances_once(self):
        revision = self.state.snapshot()["revision"]
        await self.advance.click()
        await expect(self.page.locator("#guideNextDialog")).to_be_visible()
        await self.page.locator("#guideNextConfirm").evaluate("b => { b.click(); b.click(); }")
        await expect(self.advance).to_have_text("下一步：总结", timeout=10000)
        await self.page.wait_for_timeout(500)
        self.assertEqual(self.runner.brain.current, 1)
        self.assertEqual(self.state.snapshot()["revision"], revision + 1)

    async def click_advance(self):
        dialog = self.page.locator("#guideNextDialog")
        async with self.page.expect_response("**/api/show/rundown/advance") as pending:
            for _ in range(3):
                await self.advance.click()
                if await dialog.is_visible():
                    break
                # 暂停/静音的大屏在首次点击时可能只恢复声音，第二次才进入确认。
                await self.page.wait_for_timeout(150)
            if await dialog.is_visible():
                for _ in range(3):
                    await self.page.locator("#guideNextConfirm").click()
                    await self.page.wait_for_timeout(300)
                    if not await dialog.is_visible():
                        break
        return (await pending.value).status

    async def test_reloaded_stage_paused_audio_resumes_on_live_advance(self):
        # 真实浏览器刷新大屏后会丢失自动播放授权，#audio 停在 paused；
        # 后台回执必须失败，但用户点“下一步”应能用这次手势恢复声音并推进。
        await self.screen.reload()
        await self.hide_page(self.screen)
        await self.wait_show(lambda s: (
            s["stage"]["online"] and s["stage"].get("applied_revision") == s["revision"]
            and s["avatar"]["conn"] == "connected"))
        await self.wait_console_state()
        await self.screen.locator("#audio").evaluate("a => a.pause()")
        self.assertTrue(await self.screen.locator("#audio").evaluate("a => a.paused"))
        self.assertEqual(await self.click_advance(), 200)
        self.assertEqual(self.runner.brain.current, 1)
        self.assertFalse(await self.screen.locator("#audio").evaluate("a => a.paused"))

    async def test_guest_and_host_cues_without_animation_frames(self):
        self.assertEqual(await self.click_advance(), 200)
        await expect(self.advance).to_have_text("下一步：总结")
        self.assertEqual(await self.click_advance(), 200)
        self.assertEqual(self.runner.brain.current, 2)
        self.assertEqual(self.speak.call_count, 3)

    async def test_paused_audio_cannot_advance_or_replay(self):
        before_program = self.state.snapshot()["program"]
        # Simulate an autoplay-blocked stage whose audio cannot be resumed:
        # the guide must not offer or submit the next-cue advance.
        await self.screen.locator("#audio").evaluate("""a => {
            a.__qaPlay = a.play.bind(a);
            a.play = () => Promise.reject(new DOMException('blocked', 'NotAllowedError'));
            a.pause();
        }""")
        await expect(self.advance).to_have_text("继续", timeout=5000)
        await expect(self.page.locator("#guideStatus")).to_contain_text("大屏声音尚未播放")
        await self.page.wait_for_timeout(300)
        after_program = self.state.snapshot()["program"]
        self.assertEqual(after_program["data"].get("cue_id"), before_program["data"].get("cue_id"),
                         "unresumable paused audio must not advance the next cue")
        self.assertEqual(self.runner.brain.current, 0)
        self.assertEqual(self.speak.call_count, 1)
        # Once playback is allowed again, the visible Next action recovers
        # without reloading and advances the host.
        await self.screen.locator("#audio").evaluate("""a => {
            a.play = a.__qaPlay;
            return a.play();
        }""")
        await expect(self.advance).to_have_text("下一步：嘉宾致辞", timeout=8000)
        self.assertEqual(await self.click_advance(), 200)
        await expect(self.advance).to_have_text("下一步：总结")
        self.assertEqual(self.runner.brain.current, 1)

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
        renewed = await self.state.execute({
            "command_id": "d" * 32,
            "actor": "console-next-other",
            "action": "lease_renew",
            "args": {"ttl_sec": 300, "rundown_id": "run-1"},
            "lease_id": taken["lease_id"],
        }, deliver=bridge)
        self.assertEqual(renewed["lease_id"], taken["lease_id"])
        self.assertEqual(self.state.snapshot()["revision"], snap["revision"])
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
        await self.hide_page(fresh)
        st = await self.wait_show(lambda s: (
            s["stage"]["online"] and s["avatar"]["conn"] == "connected"
            and s["stage"].get("viewport", {}).get("visible") is False
            and s["stage"].get("applied_revision") == s["revision"]))
        self.assertEqual(st["stage"]["applied_revision"], st["revision"])
        await self.wait_console_state()
        await self.page.wait_for_timeout(300)
        self.assertEqual(await self.click_advance(), 200)
        self.assertEqual(self.runner.brain.current, 1)
