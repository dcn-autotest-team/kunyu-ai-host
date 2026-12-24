"""Owning stage media is independent of viewport. Real aiohttp/Chromium, no venue."""
import asyncio
import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from server.show_routes import StageBridge, SHOW_STAGE, setup_show_routes
from server.show_state import ShowState
from server.stage_media import StageViewer


class OwnerPolicy(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 1000000
        self.s = ShowState(state_path="", audit_path="", clock=lambda: self.now)
        self.b = StageBridge(self.s)
        self.old = SimpleNamespace(closed=False, close=AsyncMock())
        self.new = SimpleNamespace(closed=False, close=AsyncMock())
        self.peer = StageViewer()
        self.peer.programme_sid = "show-one"
        await self.b.attach(self.old, owner="original", visible=True)
        self.b.media_viewer = self.peer
        self.lease = (await self.s.execute({"actor":"director","action":"lease_acquire","command_id":"take"}))["lease_id"]
        await self.command("avatar_start")

    async def command(self, act):
        await self.s.execute({"actor":"director","action":act,"command_id":act,
              "lease_id":self.lease,"expected_revision":self.s.snapshot()["revision"]})

    def report(self, width=160, height=90, visible=False, viewport_width=0):
        self.s.update_stage_status({"sessionid":"show-one","conn":"connected",
            "video":{"presented":True,"width":width,"height":height},
            "viewport":{"width":viewport_width,"height":600,"visible":visible}})

    async def enter(self, owner="visitor", *, visible=True):
        return await self.b.attach(self.new, owner=owner, visible=visible)

    async def test_zero_sized_live_primary_keeps_its_media_even_against_unnamed_challenger(self):
        self.report(visible=True)
        key=self.b.media_key
        self.assertFalse(await self.enter(None))
        self.assertIs(self.b.stage_ws,self.old)
        self.assertEqual(self.b.media_key,key)
        self.assertFalse(self.peer.closed.is_set()); self.old.close.assert_not_awaited()

    async def test_hidden_rtc_primary_yields_only_to_a_visible_successor(self):
        self.report(viewport_width=1920)
        self.b.media_viewer = None  # RTC, not the HTTPS fallback
        for visible in (False, None):
            self.assertFalse(await self.enter(visible=visible))
            self.assertIs(self.b.stage_ws, self.old)
            self.old.close.assert_not_awaited()
        self.assertTrue(await self.enter(visible=True))
        self.assertIs(self.b.stage_ws, self.new)
        self.old.close.assert_awaited_once_with(code=4009, message=b"stage taken over")

    async def test_slow_js_heartbeat_but_matching_sender_keeps_media(self):
        self.report(visible=True, viewport_width=1920)
        self.now+=60000
        self.peer.last_video_send=time.monotonic()
        self.assertFalse(await self.enter())
        self.assertFalse(self.peer.closed.is_set()); self.old.close.assert_not_awaited()

    async def test_dead_primary_without_recent_bytes_can_yield(self):
        self.report(visible=True, viewport_width=1920)
        self.now+=60000
        self.peer.last_video_send=time.monotonic()-10
        self.assertTrue(await self.enter())
        self.assertTrue(self.peer.closed.is_set())

    async def test_other_programme_bytes_do_not_hold_dead_owner(self):
        self.report(visible=True, viewport_width=1920)
        self.now+=60000
        self.peer.programme_sid="not-this-programme"
        self.peer.last_video_send=time.monotonic()
        self.assertTrue(await self.enter())

    async def test_never_presented_placeholder_yields(self):
        self.report(width=2,height=2)
        self.assertTrue(await self.enter())

    async def test_self_refresh_is_still_allowed(self):
        self.report(visible=True, viewport_width=1920)
        self.assertTrue(await self.enter("original"))
        self.assertTrue(self.peer.closed.is_set())

    async def watchdog(self, step, *, frames=20, presented=True):
        from unittest.mock import Mock
        if not self.b.viewers:
            self.b.viewers.add(Mock(closed=False, send_json=AsyncMock()))
        self.s.update_stage_status({"sessionid":"show-one","conn":"connected",
            "video":{"presented":presented,"width":160,"height":90,"frames":frames},
            "viewport":{"width":0,"height":0,"visible":False}})
        return await self.b.check_stage_presence(now=step)

    async def test_watchdog_keeps_sending_primary_but_not_stale_bytes(self):
        self.peer.control_ws = self.old
        self.peer.last_video_send = time.monotonic()
        self.assertFalse(await self.watchdog(1))
        self.assertFalse(await self.watchdog(20, presented=False))
        self.assertIs(self.b.stage_ws, self.old)
        self.peer.last_video_send -= 30
        self.assertFalse(await self.watchdog(25, presented=False))
        self.assertTrue(await self.watchdog(40, presented=False))

    async def test_watchdog_keeps_decoding_rtc_but_not_a_frozen_receiver(self):
        self.b.media_viewer = None
        for t in (1, 10, 21):
            self.assertFalse(await self.watchdog(t, frames=42+t, presented=t==1))
        self.assertIs(self.b.stage_ws, self.old)
        self.assertFalse(await self.watchdog(30, frames=63, presented=False))
        self.assertTrue(await self.watchdog(45, frames=63, presented=False))

    async def test_watchdog_still_yields_after_explicit_stop(self):
        self.peer.control_ws = self.old
        self.peer.last_video_send = time.monotonic()
        self.report()
        await self.command("avatar_stop")
        self.assertFalse(await self.watchdog(1, presented=False))
        self.assertTrue(await self.watchdog(20, presented=False))

    async def test_explicit_stop_still_yields(self):
        self.report(); await self.command("avatar_stop")
        self.assertTrue(await self.enter())
        self.assertTrue(self.peer.closed.is_set())


class ActualStage(unittest.IsolatedAsyncioTestCase):
    async def test_visible_contender_does_not_drop_media_on_visible_projector(self):
        await self._observe_programme()

    async def test_recover_control_without_replacing_a_playing_media_receiver(self):
        await self._observe_programme(control_gaps=3)

    async def test_fullscreen_exit_keeps_primary_through_hidden_viewport_watchdog(self):
        await self._observe_programme(fullscreen_exit=True)

    async def _observe_programme(self, control_gaps=0, fullscreen_exit=False):
        from aiortc import AudioStreamTrack, VideoStreamTrack
        from av import AudioFrame
        from fractions import Fraction
        class ProgrammeAudio(AudioStreamTrack):
            async def recv(self):
                source = await super().recv()  # real 20ms pace, transformed to production PCM
                out = AudioFrame(format="s16", layout="mono", samples=320)
                out.sample_rate, out.time_base = 16000, Fraction(1,16000)
                out.pts = round(float(source.pts * source.time_base) * 16000)
                out.planes[0].update(bytes(out.planes[0].buffer_size))
                return out
        from playwright.async_api import async_playwright
        webroot=Path(os.getenv("KUNYU_TEST_STAGE_WEB",str(Path(__file__).resolve().parents[1]/"web")))
        state=ShowState(state_path="",audit_path="")
        opened=[]; detached=[]
        async def attach(peer,viewer,resume,strict=False):
            peer.tracks.update(video=VideoStreamTrack(),audio=ProgrammeAudio())
            opened.append(peer)
            return "show-one",{"sessionid":"show-one","viewer_instance":1,"audio_owner":True}
        async def detach(sid,peer):
            detached.append(sid)
        app=web.Application()
        app["rtc_manager"]=SimpleNamespace(open_stage_stream=attach,close_stage_stream=detach)
        setup_show_routes(app,state=state)
        async def static(req):
            p=req.path
            if p.startswith("/api/") or req.method!="GET":
                return web.json_response({"code":0,"data":{}})
            if p=="/index.html":
                return web.Response(text=(webroot/"index.html").read_text().replace("<head>",'<head><meta name="kunyu-base-path" content="/">',1),content_type="text/html")
            path=webroot/p.lstrip("/")
            if path.is_file(): return web.FileResponse(path)
            return web.Response(text="",content_type="text/css" if p.endswith(".css") else "text/javascript")
        app.router.add_route("*","/{p:.*}",static)
        lease=(await state.execute({"action":"lease_acquire","actor":"op","command_id":"a"}))["lease_id"]
        await state.execute({"action":"avatar_start","actor":"op","command_id":"b","lease_id":lease,"expected_revision":state.snapshot()["revision"]})
        client=TestClient(TestServer(app)); await client.start_server()
        self.addAsyncCleanup(client.close)
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"),args=["--no-sandbox","--autoplay-policy=no-user-gesture-required"])
            try:
                page=await browser.new_page()
                await page.goto(str(client.make_url("/index.html?show_control=1")))
                await page.wait_for_function("window.ShowAgent?.mediaAvailable() && window.KunyuStageMedia?.supported()")
                await page.evaluate("() => { if(!pc) start() }")
                # 舞台 WS 刚接上时同源媒体通道可能还没就绪，此时 start() 会落到 /offer，
                # 而隔离 app 不提供 /offer（空 SDP → drivingState='error'）。像现场一样
                # 等通道可用后按「重新连接」重试，避免把偶发的启动竞态记成产品失败。
                await page.wait_for_function("""() => {
                    const v=document.getElementById('video');
                    if(drivingState==='live'&&v.videoWidth>2)return true;
                    if(drivingState==='error'&&canSwitchStageMedia()&&(window.__retries||0)<3){
                        window.__retries=(window.__retries||0)+1;start();
                    }
                    return false;
                }""",timeout=25000)
                await page.evaluate("""() => {window.fcount=0;const v=document.getElementById('video');
                    const cb=(_,m)=>{window.fcount=m.presentedFrames;v.requestVideoFrameCallback(cb)};v.requestVideoFrameCallback(cb)}""")
                await page.wait_for_function("fcount>0")
                before=await page.evaluate("fcount")

                async def wait_for_presented():
                    # The media callback can precede the first validated stage
                    # heartbeat. Require evidence through the real control WS.
                    for _ in range(100):
                        if state.presented_stage_sid() == "show-one":
                            return
                        await asyncio.sleep(.05)
                    self.fail("Stage did not confirm presentation of show-one")

                if fullscreen_exit:
                    # Native browser transition, not a mocked fullscreenElement.
                    await page.locator("button.brand").click()
                    await page.wait_for_function("document.fullscreenElement===document.documentElement")
                    await page.wait_for_function("bigscreenVideo.videoWidth>2")
                    await page.evaluate("document.exitFullscreen()")
                    await page.wait_for_function("!document.fullscreenElement && bigscreen.hidden")
                    await page.wait_for_function("n=>fcount>n+2",arg=before,timeout=3500)
                    bridge = app[SHOW_STAGE]
                    incumbent = bridge.stage_ws
                    await wait_for_presented()
                    standby = await client.ws_connect("/api/show/ws?role=viewer",
                                                      headers={"X-Kunyu-Stage": "1"})
                    try:
                        await standby.receive_json(timeout=3)
                        # WMs do not all report hidden/0 on native exit. Reproduce
                        # that report deterministically, with *real* sender bytes.
                        state.update_stage_status({"sessionid":"show-one","conn":"connected",
                            "video":{"presented":False},
                            "viewport":{"width":0,"height":0,"visible":False}})
                        now = time.monotonic()
                        self.assertFalse(await bridge.check_stage_presence(now=now))
                        self.assertFalse(await bridge.check_stage_presence(now=now+20))
                        before = await page.evaluate("fcount")
                        await page.wait_for_function("n=>fcount>n+5",arg=before,timeout=5000)
                        self.assertIs(bridge.stage_ws,incumbent)
                        self.assertEqual((len(opened),len(detached)),(1,0))
                        self.assertEqual(await page.evaluate("[drivingState,sessionid]"),["live","show-one"])
                    finally:
                        await standby.close()
                    return
                if control_gaps:
                    # Drop *only* the control socket after independent real video
                    # presentation; leave the real HTTPS H.264/AAC stream untouched.
                    for _ in range(control_gaps):
                        await wait_for_presented()
                        old = app[SHOW_STAGE].stage_ws
                        self.assertIsNotNone(old)
                        before = await page.evaluate("fcount")
                        await old.close(code=1012, message=b"temporary control disconnect")
                        await page.wait_for_function("n => fcount >= n+5", arg=before, timeout=5000)
                        for _wait in range(100):
                            control = app[SHOW_STAGE].stage_ws
                            if control is not None and control is not old and state.presented_stage_sid() == "show-one":
                                break
                            await asyncio.sleep(.05)
                        self.assertIsNotNone(app[SHOW_STAGE].stage_ws)
                        self.assertIsNot(app[SHOW_STAGE].stage_ws, old)
                        self.assertEqual((len(opened),len(detached)),(1,0),
                                         "losing only control must not replace the media receiver")
                        self.assertEqual(await page.evaluate("[drivingState,sessionid]"),["live","show-one"])
                    return
                # A real visible projector must never lose the programme to
                # another visible window. Hidden + zero size is exercised above
                # by the separate fullscreen/watchdog case (no new operator).
                await wait_for_presented()
                viewport = state.snapshot()["stage"]["viewport"]
                self.assertIs(viewport["visible"], True)
                self.assertGreater(viewport["width"], 0)
                incumbent=app[SHOW_STAGE].stage_ws
                second=await client.ws_connect("/api/show/ws?role=stage&owner=other&visible=1",
                                               headers={"X-Kunyu-Stage": "1"})
                result=await second.receive_json(timeout=3)
                self.assertEqual(result["type"],"error", "contender replaced the confirmed presenter")
                msg=await second.receive(timeout=3); self.assertEqual(msg.data,4008)
                await second.close()
                await page.wait_for_function("n=>fcount>n+5",arg=before,timeout=5000)
                self.assertIs(app[SHOW_STAGE].stage_ws,incumbent)
                self.assertEqual((len(opened),len(detached)),(1,0))
                self.assertGreater(getattr(opened[0],"last_video_send",0) or 0,0)
            finally:
                await browser.close()

