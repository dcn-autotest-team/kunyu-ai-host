"""First-frame authorization race using the real stage, path rewriter, RTC + WS."""
import asyncio
import os
import subprocess
import shutil
import socket
import tempfile
import time
import sys
import unittest
from pathlib import Path

from aiohttp import web
from playwright.async_api import async_playwright

ROOT = Path(os.environ.get("KUNYU_TEST_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(os.getenv("KUNYU_PROXY_ROOT", ROOT)) / "deploy" / "relay"))
from kunyu_path_proxy import rewrite_text

MIME = 'video/mp4; codecs="avc1.42C01F,mp4a.40.2"'
ANSWER = """async offer => {
  const sender = window.fixtureRtcSender = new RTCPeerConnection({iceServers:window.KUNYU_ICE_SERVERS || []});
  const track = new MediaStreamTrackGenerator({kind:'video'}), writer = track.writable.getWriter();
  const canvas = document.createElement('canvas'); canvas.width=192; canvas.height=108;
  const ctx=canvas.getContext('2d'); let n=0;
  window.releaseRtcFrames=()=>{window.rtcTimer = setInterval(async()=>{
    ctx.fillStyle=n++%2?'#900':'#099';ctx.fillRect(0,0,192,108);
    const frame = new VideoFrame(canvas, {timestamp:n*40000});
    try {await writer.write(frame);} finally {frame.close();}
  },40);};
  await sender.setRemoteDescription({type:offer.type,sdp:offer.sdp});
  sender.addTrack(track,new MediaStream([track]));
  await sender.setLocalDescription(await sender.createAnswer());
  if(sender.iceGatheringState!=='complete') await new Promise(r=>{
    sender.addEventListener('icegatheringstatechange',()=>{if(sender.iceGatheringState==='complete')r();});});
  return {type:'answer',sdp:sender.localDescription.sdp,sessionid:'programme-one'};
}"""


class LateFirstFrame(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # No public STUN/TURN or remote services: the optional local relay is
        # useful on restricted CI/browser hosts that expose no host candidates.
        cls.turn_port = os.getenv("KUNYU_LOCAL_TURN_PORT")
        turn = os.getenv("KUNYU_TEST_TURN_BIN") or shutil.which("turnserver")
        if not cls.turn_port and turn:
            temp = tempfile.TemporaryDirectory()
            cls.addClassCleanup(temp.cleanup)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            proc = subprocess.Popen([turn, "-n", "--no-cli", "--no-tls", "--no-dtls", "--no-udp",
                "--no-tcp-relay", "--listening-ip=127.0.0.1", "--relay-ip=127.0.0.1",
                "--listening-port=" + str(port), "--allow-loopback-peers",
                "--denied-peer-ip=0.0.0.0-255.255.255.255", "--allowed-peer-ip=127.0.0.1",
                "--denied-peer-ip=::-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff", "--relay-threads=1",
                "--lt-cred-mech", "--realm=local.test", "--user=fixture:local-only",
                "--pidfile=" + temp.name+"/turn.pid", "--userdb="+temp.name+"/turn.db",
                "--log-file=stdout"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            def cleanup():
                proc.terminate()
                proc.wait(timeout=5)
            cls.addClassCleanup(cleanup)
            for _ in range(60):
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.1):
                        break
                except OSError:
                    time.sleep(.05)
            else:
                raise RuntimeError("local TURN fixture failed to listen")
            cls.turn_port = str(port)
        cls.clip = subprocess.check_output(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
            "testsrc2=size=160x90:rate=25", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono",
            "-t", "2", "-c:v", "libx264", "-threads", "1", "-profile:v", "baseline",
            "-pix_fmt", "yuv420p", "-level", "3.1", "-g", "15", "-c:a", "aac",
            "-movflags", "empty_moov+default_base_moof+frag_keyframe", "-f", "mp4", "pipe:1"])

    async def asyncSetUp(self):
        self.offers, self.tickets, self.media = [], [], []
        self.ticket_wait = asyncio.Event()
        self.ticket_wait.set()
        self.ticket_requested = asyncio.Event()
        self.deny = False
        self.ticket_errors = []
        self.grant_key = "fixture-grant"
        app = web.Application()
        async def handle(req):
            if not req.path.startswith("/kunyu/"):
                return web.Response(status=404)
            p = req.path.removeprefix("/kunyu")
            if p == "/api/show/ws":
                self.ctrl = ws = web.WebSocketResponse()
                await ws.prepare(req)
                # Control connection exists; media entitlement isn't confirmed yet.
                await ws.send_json({"type":"hello","data":{"viewer":False,"media_key":""}})
                async for _ in ws: pass
                return ws
            if p == "/offer":
                d = await req.json()
                self.offers.append(d)
                return web.json_response(await self.page.evaluate(ANSWER,d))
            if p == "/api/show/media-ticket":
                data = await req.json()
                self.tickets.append(data)
                self.ticket_requested.set()
                accepted = req.headers.get("X-Kunyu-Stage") == self.grant_key
                await self.ticket_wait.wait()
                if self.ticket_errors:
                    return web.Response(status=self.ticket_errors.pop(0))
                if self.deny or not accepted:
                    return web.Response(status=403)
                return web.json_response({"ticket":"local-ticket","resume_only": bool(data.get("resume_only"))})
            if p == "/api/show/media":
                ws = web.WebSocketResponse(protocols=["kunyu-stage-v1"])
                await ws.prepare(req)
                self.media.append(ws)
                await ws.send_json({"mime":MIME, "session":{"sessionid":"programme-one","viewer_instance":2,"audio_owner":True}})
                await ws.send_bytes(self.clip)
                async for _ in ws: pass
                return ws
            if p.startswith("/api/") or req.method!="GET":
                return web.json_response({"code":0,"data":{}})
            path = ROOT / "web" / p.lstrip("/")
            typ = "text/html" if p.endswith(".html") else ("text/css" if p.endswith(".css") else "application/javascript")
            if path.is_file():
                body = rewrite_text(path.read_bytes(), "/kunyu", typ, f"http://{req.host}/kunyu")
                return web.Response(body=body,content_type=typ)
            return web.Response(text="",content_type=typ)
        app.router.add_route("*","/{rest:.*}",handle)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner,"127.0.0.1",0)
        await site.start()
        url = "http://127.0.0.1:"+str(site._server.sockets[0].getsockname()[1])
        pw=await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        browser=await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"), args=[
            "--no-sandbox","--allow-loopback-in-peer-connection","--disable-features=WebRtcHideLocalIpsWithMdns",
            "--autoplay-policy=no-user-gesture-required","--disable-background-networking","--disable-gpu"])
        self.addAsyncCleanup(browser.close)
        self.page=await browser.new_page()
        if self.turn_port:
            await self.page.add_init_script("window.KUNYU_ICE_SERVERS=[{urls:'turn:127.0.0.1:" + str(int(self.turn_port)) + "?transport=tcp', username:'fixture',credential:'local-only'}]")
        await self.page.clock.install()
        await self.page.goto(url+"/kunyu/index.html?show_control=1")
        await self.page.wait_for_function("window.ShowAgent && window.KunyuStageMedia?.supported()")
        await self.page.evaluate("start()")
        await self.page.wait_for_function("_remoteVideoStream && _answerAppliedAt !== null && pc?.connectionState === 'connected'",timeout=9000)
        await self.page.evaluate("window.originalStageRtc=pc")
        await self.page.clock.fast_forward(26000)
        await self.page.wait_for_function("drivingState === 'delayed'")
        self.assertEqual(await self.page.evaluate("[video.videoWidth,video.videoHeight,bigscreenVideo.videoWidth,bigscreenVideo.videoHeight]"), [0,0,0,0])
        self.assertEqual(len(self.offers),1)
        self.assertFalse(self.tickets)

    async def grant(self, viewer=False):
        await self.ctrl.send_json({"type":"hello","data":{"viewer":viewer,"media_key":self.grant_key}})

    async def test_late_authorization_resumes_same_programme_to_real_frame(self):
        t0 = time.perf_counter()
        await self.grant()
        try:
            await self.page.wait_for_function("drivingState==='live' && video.videoWidth===160 && video.videoHeight===90",timeout=4000)
        finally:
            print("after grant:", round(1000*(time.perf_counter()-t0)), "ms;",
                  await self.page.evaluate("({state:drivingState, width:activeStageVideo().videoWidth,height:activeStageVideo().videoHeight,transport:pc?.transport||'rtc'})"),
                  "tickets",len(self.tickets),"offers",len(self.offers),"media",len(self.media), flush=True)
        self.assertEqual((len(self.offers),len(self.tickets),len(self.media)),(1,1,1))
        self.assertEqual((self.tickets[0]["resume"], self.tickets[0]["resume_only"]),("programme-one",True))

    async def test_late_webrtc_frame_wins_while_ticket_pending(self):
        self.ticket_wait.clear()
        try:
            await self.grant()
            await asyncio.wait_for(self.ticket_requested.wait(),2)
            await self.page.evaluate("releaseRtcFrames()")
            await self.page.wait_for_function("drivingState==='live' && video.videoWidth===192 && video.videoHeight===108",timeout=3000)
        finally:
            self.ticket_wait.set()
        await asyncio.sleep(.3)
        self.assertTrue(await self.page.evaluate("pc===originalStageRtc && pc.connectionState==='connected'"))
        self.assertEqual(len(self.media),0)

    async def test_revoked_grant_while_waiting_never_opens_media(self):
        self.ticket_wait.clear()
        try:
            await self.grant()
            await asyncio.wait_for(self.ticket_requested.wait(),2)
            await self.grant(viewer=True)
            await self.page.wait_for_function("!ShowAgent.mediaAvailable()")
        finally:
            self.ticket_wait.set()
        await asyncio.sleep(.3)
        self.assertEqual(len(self.media),0)
        self.assertTrue(await self.page.evaluate("pc===originalStageRtc && pc.connectionState==='connected'"))

    async def test_duplicate_grants_do_not_take_two_tickets(self):
        self.ticket_wait.clear()
        try:
            await self.grant()
            await asyncio.wait_for(self.ticket_requested.wait(),2)
            await self.grant()
            await asyncio.sleep(.2)
            self.assertEqual(len(self.tickets),1)
        finally:
            self.ticket_wait.set()
        await self.page.wait_for_function("drivingState==='live' && video.videoWidth===160")
        self.assertEqual(len(self.media),1)

    async def test_manual_stop_never_opens_media(self):
        self.ticket_wait.clear()
        try:
            await self.grant()
            await asyncio.wait_for(self.ticket_requested.wait(),2)
            await self.page.evaluate("stop()")
        finally:
            self.ticket_wait.set()
        await self.grant()
        await asyncio.sleep(.3)
        self.assertEqual((len(self.offers),len(self.tickets),len(self.media)),(1,1,0))
        self.assertTrue(await self.page.evaluate("pc === null && manualDisconnect"))

    async def test_rejected_ticket_keeps_original_receiver(self):
        self.deny=True
        await self.grant()
        await asyncio.wait_for(self.ticket_requested.wait(),2)
        await asyncio.sleep(.3)
        self.assertTrue(await self.page.evaluate("pc===originalStageRtc && pc.connectionState==='connected'"))
        self.assertEqual(len(self.media),0)

    async def see_failure(self, status=503):
        # Await the response on this exact path; the response body is never inspected.
        async with self.page.expect_response(lambda r: r.url.endswith("/api/show/media-ticket") and r.status==status):
            await self.grant()
        await asyncio.sleep(.1)

    async def pass_retry_window(self):
        for _ in range(3):
            await self.page.clock.fast_forward(2200)
            await asyncio.sleep(.12)

    async def test_transient_ticket_retries_without_new_offer_or_grant(self):
        self.ticket_errors = [503]
        await self.see_failure()
        await self.pass_retry_window()
        self.assertEqual((len(self.offers),len(self.tickets),len(self.media)), (1,2,1))
        await self.page.wait_for_function("drivingState==='live' && video.videoWidth===160 && video.videoHeight===90")
        self.assertTrue(all(t["resume"]=="programme-one" and t["resume_only"] for t in self.tickets))

    async def test_network_drop_retries_same_receiver_to_first_frame(self):
        attempted = []
        async def drop_once(route):
            attempted.append(route.request.post_data_json)
            if len(attempted) == 1:
                await route.abort("connectionreset")
            else:
                await route.continue_()
        await self.page.route("**/api/show/media-ticket", drop_once)
        async with self.page.expect_event("requestfailed", predicate=lambda r: r.url.endswith("/api/show/media-ticket")):
            await self.grant()
        await asyncio.sleep(.1)
        await self.pass_retry_window()
        self.assertEqual((len(self.offers),len(attempted),len(self.tickets),len(self.media)),(1,2,1,1))
        await self.page.wait_for_function("drivingState==='live' && video.videoWidth===160")
        self.assertTrue(all(t["resume"]=="programme-one" and t["resume_only"] for t in attempted))

    async def test_local_ticket_deadline_is_not_retried_as_an_http_error(self):
        self.ticket_wait.clear()
        try:
            await self.grant()
            await asyncio.wait_for(self.ticket_requested.wait(),2)
            await self.page.clock.fast_forward(4200)
            await asyncio.sleep(.1)
            await self.grant()
            await self.pass_retry_window()
        finally:
            self.ticket_wait.set()
        self.assertEqual((len(self.offers),len(self.tickets),len(self.media)),(1,1,0))
        self.assertTrue(await self.page.evaluate("pc===originalStageRtc"))

    async def test_grant_rotates_while_old_ticket_is_still_pending(self):
        self.ticket_wait.clear()
        try:
            await self.grant()
            await asyncio.wait_for(self.ticket_requested.wait(),2)
            self.ticket_requested.clear()
            self.grant_key = "fixture-new-grant"
            await self.grant()
            await asyncio.wait_for(self.ticket_requested.wait(),2)
            self.assertEqual((len(self.offers),len(self.tickets),len(self.media)),(1,2,0))
        finally:
            self.ticket_wait.set()
        await self.page.wait_for_function("drivingState==='live' && video.videoWidth===160")
        self.assertEqual(len(self.media),1)

    async def test_retry_budget_is_finite_even_with_online_and_duplicate_grants(self):
        self.ticket_errors = [502,503,504,503,503]
        await self.see_failure(502)
        # Neither wakeups nor duplicate hellos replenish this grant's budget.
        for _ in range(4):
            await self.grant()
            await self.page.evaluate("window.dispatchEvent(new Event('online'))")
            await self.page.clock.fast_forward(2500)
            await asyncio.sleep(.12)
        self.assertEqual((len(self.offers),len(self.tickets),len(self.media)), (1,3,0))
        self.assertTrue(await self.page.evaluate("pc===originalStageRtc"))

    async def test_terminal_auth_denial_does_not_retry_on_wakeup(self):
        self.ticket_errors = [401]
        await self.see_failure(401)
        await self.page.evaluate("window.dispatchEvent(new Event('online'))")
        await self.grant()
        await self.pass_retry_window()
        self.assertEqual((len(self.offers),len(self.tickets),len(self.media)),(1,1,0))

    async def test_new_authority_can_make_one_fresh_attempt_after_denial(self):
        self.ticket_errors = [403]
        await self.see_failure(403)
        self.grant_key = "fixture-new-grant"
        await self.grant()
        await self.page.wait_for_function("drivingState==='live' && video.videoWidth===160")
        self.assertEqual((len(self.offers),len(self.tickets),len(self.media)),(1,2,1))

    async def test_webrtc_frame_cancels_retry_after_transient(self):
        self.ticket_errors = [504]
        await self.see_failure(504)
        await self.page.evaluate("releaseRtcFrames()")
        await self.page.wait_for_function("drivingState==='live' && video.videoWidth===192")
        await self.pass_retry_window()
        self.assertEqual((len(self.offers),len(self.tickets),len(self.media)),(1,1,0))

    async def test_standby_cancels_retry_after_transient(self):
        self.ticket_errors = [502]
        await self.see_failure(502)
        await self.grant(viewer=True)
        await self.page.wait_for_function("!ShowAgent.mediaAvailable()")
        await self.pass_retry_window()
        self.assertEqual((len(self.offers),len(self.tickets),len(self.media)),(1,1,0))

    async def test_manual_stop_cancels_retry_after_transient(self):
        self.ticket_errors = [503]
        await self.see_failure()
        await self.page.evaluate("stop()")
        await self.pass_retry_window()
        self.assertEqual((len(self.offers),len(self.tickets),len(self.media)),(1,1,0))

    async def test_readonly_viewer_is_not_a_fallback_authority(self):
        await self.grant(viewer=True)
        await asyncio.sleep(.3)
        self.assertFalse(self.tickets)
        self.assertTrue(await self.page.evaluate("pc===originalStageRtc && pc.connectionState==='connected'"))


if __name__=="__main__":
    unittest.main()
