"""Isolated real-index regression: real WS + locally generated H.264/AAC, no venue/TTS."""
import asyncio
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from aiohttp import web
from playwright.async_api import async_playwright

ROOT = Path(os.environ.get("KUNYU_TEST_ROOT", Path(__file__).resolve().parents[1]))
MIME = 'video/mp4; codecs="avc1.42C01F,mp4a.40.2"'


class StageMediaRecovery(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("ffmpeg"):
            raise unittest.SkipTest("ffmpeg required to generate the synthetic programme")
        cls.clip = subprocess.check_output([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25",
            "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "3", "-c:v", "libx264",
            "-threads", "1", "-profile:v", "baseline", "-pix_fmt", "yuv420p", "-level", "3.1",
            "-g", "15", "-c:a", "aac", "-movflags", "empty_moov+default_base_moof+frag_keyframe",
            "-f", "mp4", "pipe:1"
        ])

    async def asyncSetUp(self):
        self.tickets, self.media, self.offers, self.acks = [], [], 0, {}
        self.deny, self.old, self.unavailable = False, False, False
        self.quiet_sid = None
        self.quiet_served = asyncio.Event()
        app = web.Application()
        async def handle(request):
            if request.path == "/api/show/ws":
                ws = web.WebSocketResponse()
                await ws.prepare(request)
                self.ctrl = ws
                await ws.send_json({"type": "hello", "data": {"media_key": "fixture-stage", "viewer": False}})
                async for message in ws:
                    if message.type == 1:
                        payload = message.json()
                        if payload.get("type") == "ack":
                            self.acks[payload["id"]] = payload
                return ws
            if request.path == "/api/show/media-ticket":
                body = await request.json()
                self.tickets.append(body)
                if self.unavailable:
                    return web.json_response({}, status=503)
                if self.deny or request.headers.get("X-Kunyu-Stage") != "fixture-stage":
                    return web.json_response({}, status=403)
                data = {"ticket": "fixture-token"}
                if body.get("resume_only") and not self.old:
                    data["resume_only"] = True
                return web.json_response(data)
            if request.path == "/api/show/media":
                ws = web.WebSocketResponse(protocols=["kunyu-stage-v1"])
                await ws.prepare(request)
                self.media.append(ws)
                quiet = self.quiet_sid if len(self.media) == 2 else None
                if len(self.media) == 1 and self._testMethodName == "test_first_attach_without_a_frame_resumes_the_acknowledged_programme":
                    quiet = "test-programme"
                await ws.send_json({"session": {"sessionid": quiet or "test-programme", "viewer_instance": 1, "audio_owner": True},
                                    "mime": MIME})
                if quiet is None:
                    await ws.send_bytes(self.clip)
                else:
                    self.quiet_served.set()
                async for _ in ws:
                    pass
                return ws
            if request.path == "/offer":
                self.offers += 1
            if request.path.startswith("/api/") or request.method != "GET":
                return web.json_response({"code": 0, "data": {}})
            p = ROOT / "web" / request.path.lstrip("/")
            if request.path == "/index.html":
                return web.Response(text=p.read_text().replace("<head>", '<head><meta name="kunyu-base-path" content="/">', 1), content_type="text/html")
            if p.is_file():
                return web.FileResponse(p)
            return web.Response(text="", content_type=("text/css" if request.path.endswith(".css") else "text/javascript"))
        app.router.add_route("*", "/{tail:.*}", handle)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url = "http://127.0.0.1:" + str(site._server.sockets[0].getsockname()[1])
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        browser = await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
        self.addAsyncCleanup(browser.close)
        page = self.page = await browser.new_page()
        if self._testMethodName == "test_rapid_flapping_is_bounded_despite_successful_frames":
            await page.clock.install()
        await page.goto(url + "/index.html?show_control=1")
        await page.wait_for_function("window.ShowAgent?.mediaAvailable() && window.KunyuStageMedia?.supported()", timeout=3500)
        await page.evaluate("start()")
        if self._testMethodName != "test_first_attach_without_a_frame_resumes_the_acknowledged_programme":
            await self.live()
        self.assertEqual(self.offers, 0)

    async def live(self):
        await self.page.wait_for_function("connState === 'connected' && drivingState === 'live' && document.querySelector('#video').videoWidth === 160", timeout=4500)

    async def lose(self, code=1012):
        await self.media[-1].close(code=code)
        await self.page.wait_for_function("connState !== 'connected'", timeout=2000)

    async def test_first_attach_without_a_frame_resumes_the_acknowledged_programme(self):
        await self.page.wait_for_function("sessionid === 'test-programme' && pc?.transport === 'https'")
        # A session the server already granted is evidence of attachment even before
        # the first frame, so the 15s deadline retries the SAME programme instead of
        # ending terminal. The retry is a strict resume: no fresh /offer.
        await self.page.wait_for_function(
            "connState === 'connected' && drivingState === 'live' && document.querySelector('#video').videoWidth === 160",
            timeout=22000)
        self.assertEqual((len(self.media), len(self.tickets), self.offers), (2, 2, 0))
        self.assertTrue(self.tickets[1]["resume_only"])
        self.assertEqual(self.tickets[1]["resume"], "test-programme")

    async def start_quiet_resume(self, sid):
        self.quiet_sid = sid
        await self.lose()
        await self.page.wait_for_function("sid => pc?.transport === 'https' && sessionid === sid && drivingState !== 'live'", arg=sid, timeout=4000)
        self.assertEqual((len(self.media), len(self.tickets), self.offers), (2, 2, 0))

    async def test_resumed_socket_without_media_retries_same_live_programme(self):
        await self.start_quiet_resume("test-programme")
        # Real timer; a real 160×90 frame must be presented after timeout without a click.
        await self.page.wait_for_function("drivingState === 'live' && document.querySelector('#video').videoWidth === 160", timeout=22000)
        self.assertEqual((len(self.media), len(self.tickets), self.offers), (3, 3, 0))
        self.assertTrue(all(t.get("resume_only") is True and t["resume"] == "test-programme" for t in self.tickets[1:]))

    async def test_resumed_socket_with_different_session_timeout_is_terminal(self):
        self.quiet_sid = "not-the-original"
        await self.lose()
        await asyncio.wait_for(self.quiet_served.wait(), 4)
        # Some server/client versions reject the mismatch before the deadline;
        # both must finish terminally without opening another stream.
        await self.page.wait_for_function("!pc && !httpsStageRoute.pending", timeout=18000)
        await self.page.evaluate("dispatchEvent(new Event('online'))")
        await asyncio.sleep(2.3)
        self.assertEqual((len(self.media), len(self.tickets), self.offers), (2, 2, 0))

    async def test_end_meeting_during_first_frame_wait_cancels_recovery(self):
        await self.start_quiet_resume("test-programme")
        await self.ctrl.send_json({"type": "command", "id": "end-wait", "action": "avatar_stop"})
        await self.page.wait_for_function("manualDisconnect && !pc")
        await asyncio.sleep(16)
        await self.page.evaluate("dispatchEvent(new Event('online'))")
        await asyncio.sleep(2.2)
        self.assertEqual((len(self.media), len(self.tickets), self.offers), (2, 2, 0))

    async def test_deck_turn_and_return_to_host_keep_original_socket(self):
        deckid = "ab" * 16
        for revision, number in ((10, 1), (11, 2), (12, None)):
            graphic = {"kind":"deck", "id":deckid, "page":number, "title":"彩排"} if number else None
            await self.ctrl.send_json({"type":"state", "data":{"revision":revision, "program":{"scene":"avatar_live"},
                "graphic":{"program":graphic}, "avatar":{"desired":"connected"}, "lease":{"active":number == 1}}})
            await self.page.wait_for_function("""p => {
                const slide = document.getElementById('stageDeckPage');
                return p ? !slide.hidden && slide.getAttribute('src').endsWith('/' + p + '.jpg') : slide.hidden;
            }""", arg=number)
            await self.live()
        self.assertFalse(self.media[0].closed)
        self.assertEqual((len(self.media), len(self.tickets), self.offers), (1, 1, 0))

    async def test_recovers_same_programme_real_presented_frame(self):
        await self.lose()
        await self.live()
        self.assertEqual(len(self.media), 2)
        self.assertEqual(self.tickets[1], dict(self.tickets[0], resume="test-programme", resume_only=True))
        self.assertEqual(self.offers, 0)

    async def backlog(self):
        # Simulate a proxy releasing a burst of valid H.264/AAC faster than the
        # receiver can play. The source must actually cross the MSE time limit.
        burst = await asyncio.to_thread(subprocess.check_output, [
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25",
            "-f", "lavfi", "-i", "sine=frequency=523:sample_rate=16000", "-t", "12",
            "-c:v", "libx264", "-threads", "1", "-profile:v", "baseline", "-pix_fmt",
            "yuv420p", "-level", "3.1", "-g", "15", "-c:a", "aac", "-movflags",
            "empty_moov+default_base_moof+frag_keyframe", "-f", "mp4", "pipe:1",
        ])
        last = burst.rindex(b"moof") - 4
        await self.media[0].send_bytes(burst[:last])
        await self.page.wait_for_function("""() => {
            const s = document.querySelector('video[aria-hidden="true"][src^="blob:"]');
            return s && s.buffered.length && s.buffered.end(s.buffered.length - 1) - s.currentTime > 8;
        }""", timeout=2000)
        # A strict reconnect receives audible fixture media, never a fresh /offer.
        self.clip = burst[:last]
        await self.media[0].send_bytes(burst[last:])
        await self.page.wait_for_function("connState !== 'connected'", timeout=2000)

    async def test_backlog_recovers_same_programme_with_decoded_audio(self):
        await self.backlog()
        await self.live()
        self.assertEqual((len(self.media), len(self.tickets), self.offers), (2, 2, 0))
        self.assertEqual(self.tickets[1], dict(self.tickets[0], resume="test-programme", resume_only=True))
        self.assertTrue(await self.page.evaluate("""async () => {
            const ctx = new AudioContext();
            try {
                const input = ctx.createMediaStreamSource(document.getElementById('audio').srcObject);
                const meter = ctx.createAnalyser();
                input.connect(meter);
                await ctx.resume();
                const samples = new Float32Array(meter.fftSize);
                for (let i = 0; i < 25; i++) {
                    await new Promise(r => setTimeout(r, 40));
                    meter.getFloatTimeDomainData(samples);
                    if (samples.some(x => Math.abs(x) > .01)) return true;
                }
                return false;
            } finally { await ctx.close(); }
        }"""))

    async def test_backlog_does_not_reconnect_after_stop(self):
        await self.backlog()
        await self.page.evaluate("stop()")
        await asyncio.sleep(1.4)
        self.assertEqual((len(self.media), len(self.tickets), self.offers), (1, 1, 0))

    async def test_backlog_does_not_reconnect_after_permission_loss(self):
        await self.backlog()
        await self.ctrl.send_json({"type": "hello", "data": {"viewer": True}})
        await self.page.wait_for_function("!ShowAgent.mediaAvailable()")
        await asyncio.sleep(1.4)
        self.assertEqual((len(self.media), len(self.tickets), self.offers), (1, 1, 0))

    async def test_stale_stop_cannot_cut_connected_successor_and_stale_start_cannot_reopen(self):
        async def command_and_ack(action, revision, key):
            await self.ctrl.send_json({"type": "command", "action": action, "revision": revision, "id": key})
            for _ in range(100):
                if key in self.acks:
                    return self.acks[key]
                await asyncio.sleep(.02)
            self.fail("no stage acknowledgment")
        await self.ctrl.send_json({"type": "state", "data": {"revision": 42, "avatar": {"desired": "connected"}}})
        self.assertFalse((await command_and_ack("avatar_stop", 41, "old-end"))["ok"])
        await self.live()
        self.assertFalse(self.media[0].closed)
        await self.ctrl.send_json({"type": "state", "data": {"revision": 43, "avatar": {"desired": "disconnected"}}})
        self.assertTrue((await command_and_ack("avatar_stop", 43, "current-end"))["ok"])
        self.assertFalse((await command_and_ack("avatar_start", 42, "old-start"))["ok"])
        self.assertFalse((await command_and_ack("avatar_reconnect", 42, "old-reconnect"))["ok"])
        await asyncio.sleep(.8)
        self.assertEqual((len(self.tickets), self.offers), (1, 0))

    async def test_online_after_network_loss_resumes_when_control_returns(self):
        # Browser's network returns before the primary control socket is ready.
        await self.ctrl.send_json({"type": "hello", "data": {"media_key": "", "viewer": False}})
        await self.page.wait_for_function("!ShowAgent.mediaAvailable()")
        await self.lose()
        await asyncio.sleep(1.2)
        await self.page.evaluate("window.dispatchEvent(new Event('online'))")
        self.assertEqual(len(self.tickets), 1)
        await self.ctrl.send_json({"type": "hello", "data": {"media_key": "fixture-stage", "viewer": False}})
        await self.live()
        self.assertTrue(self.tickets[-1]["resume_only"])

    async def test_gateway_503_can_recover_without_manual_click(self):
        self.unavailable = True
        await self.lose()
        await asyncio.sleep(1.5)
        self.assertEqual((len(self.tickets), len(self.media)), (2, 1))
        self.unavailable = False
        await self.live()
        self.assertEqual((len(self.tickets), len(self.media), self.offers), (3, 2, 0))

    async def test_console_stop_cancels_recovery_even_after_return_of_network(self):
        await self.lose()
        await self.ctrl.send_json({"type":"command", "id":"end-1", "action":"avatar_stop", "args":{}})
        await self.page.wait_for_function("manualDisconnect")
        await self.page.evaluate("window.dispatchEvent(new Event('online'))")
        await self.ctrl.send_json({"type":"hello", "data":{"media_key":"fixture-stage"}})
        await asyncio.sleep(1.4)
        self.assertEqual((len(self.tickets), self.offers), (1, 0))

    async def test_control_only_loss_restore_preserves_actually_advancing_frames(self):
        async def snapshot():
            return await self.page.locator("#video").evaluate(
                "v=>({t:v.currentTime,n:v.getVideoPlaybackQuality().totalVideoFrames,w:v.videoWidth,h:v.videoHeight})")
        await self.page.wait_for_function("document.querySelector('#video').getVideoPlaybackQuality().totalVideoFrames > 3")
        first=await snapshot()
        track=self.media[0]
        for revision, lease_id in ((4,"lease-before"),(5,None),(6,"lease-returned")):
            before=await snapshot()
            await self.ctrl.send_json({"type":"state","data":{"revision":revision,
                "program":{"scene":"avatar_live"},"avatar":{"desired":"connected"},
                "stage":{"monitor_seq":revision,"monitor_active":bool(lease_id)},
                "lease":{"active":True,"id":lease_id,"actor":"original-director"} if lease_id else None}})
            await self.page.wait_for_function("rev => window.ShowAgent?.status()?.applied_revision===rev", arg=revision, timeout=1600)
            await self.page.wait_for_function("""start=>{
                const v=document.querySelector('#video');
                return v.currentTime > start.t+.12 && v.getVideoPlaybackQuality().totalVideoFrames > start.n+2;
            }""", arg=before, timeout=1400)
            after=await snapshot()
            self.assertEqual((after["w"],after["h"]),(160,90))
            self.assertEqual((len(self.media),len(self.tickets),self.offers),(1,1,0))
            self.assertFalse(track.closed)
            print(revision,lease_id or "NO_CONTROL",before,after,flush=True)
        self.assertGreater((await snapshot())["n"],first["n"]+8)

    async def test_console_lease_release_monitor_and_tab_do_not_cut_connected_picture(self):
        for revision, present in ((4, True), (5, False)):
            await self.ctrl.send_json({"type": "state", "data": {"revision": revision, "program": {},
                "stage": {"monitor_seq":revision, "monitor_active":present},
                "lease": {"active":present}}})
        await self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        await asyncio.sleep(.4)
        await self.live()
        self.assertFalse(self.media[0].closed)
        self.assertEqual((len(self.media), len(self.tickets), self.offers), (1, 1, 0))

    async def test_manual_disconnect_cancels_pending_resume(self):
        await self.lose()
        await self.page.evaluate("stop()")
        await asyncio.sleep(1.4)
        self.assertEqual((len(self.tickets), self.offers), (1, 0))

    async def test_permission_loss_before_retry(self):
        await self.lose()
        await self.ctrl.send_json({"type": "hello", "data": {"viewer": True}})
        await self.page.wait_for_function("!ShowAgent.mediaAvailable()")
        await asyncio.sleep(1.4)
        self.assertEqual((len(self.tickets), self.offers), (1, 0))

    async def test_permission_rejected_at_ticket_is_terminal(self):
        self.deny = True
        await self.lose()
        await asyncio.sleep(1.6)
        await self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        await asyncio.sleep(3.3)
        self.assertEqual((len(self.tickets), len(self.media), self.offers), (2, 1, 0))

    async def test_clean_close_stays_closed_even_on_visibilitychange(self):
        await self.lose(code=1000)
        await self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        await asyncio.sleep(3.3)
        self.assertEqual((len(self.tickets), self.offers), (1, 0))

    async def test_old_server_must_not_downgrade_to_fresh_attach(self):
        self.old = True
        await self.lose()
        await asyncio.sleep(1.5)
        self.assertEqual((len(self.tickets), len(self.media), self.offers), (2, 1, 0))

    async def test_rapid_flapping_is_bounded_despite_successful_frames(self):
        for _ in range(3):
            await self.lose()
            await self.live()
        await self.lose()
        await asyncio.sleep(4.4)
        self.assertEqual((len(self.tickets), len(self.media), self.offers), (4, 4, 0))
        await self.page.clock.fast_forward(61000)
        await self.live()
        self.assertEqual((len(self.tickets), len(self.media), self.offers), (5, 5, 0))
        self.assertTrue(self.tickets[-1]["resume_only"])


if __name__ == "__main__":
    unittest.main()
