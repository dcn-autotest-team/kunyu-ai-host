"""Real Chromium, real /offer or authenticated /kunyu/ proxy; no production endpoints."""
import asyncio
import base64
import hashlib
import json
import ssl
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from playwright.async_api import async_playwright

from deploy.relay.kunyu_path_proxy import Handler, ProxyConfig, _drop_upstream_connection, build_ice_script
from server import rtc_manager, show_routes
from server.session_manager import SessionManager
from server.show_routes import setup_show_routes
from tests.test_console_background_preview import PGM_COLOR

ROOT = Path(__file__).resolve().parents[1]


class ColourProgramme:
    """Replace only the model/renderer. The production HumanPlayer, relay and encoder run."""
    def __init__(self):
        self.output = SimpleNamespace()
        self.opt = SimpleNamespace(REF_FILE="fixture", programme_voice="fixture")
        self.msgqueues = []
        self.colour_channel = None

    def render(self, quit_event):
        i = 0
        pcm = (np.sin(np.arange(320) * (2 * np.pi * 400 / 16000)) * 14000).astype("int16")
        while not quit_event.wait(.02):
            self.output._player.push_audio(pcm)
            if i % 2 == 0:
                rgb = np.zeros((96, 160, 3), dtype=np.uint8)
                channel = self.colour_channel
                rgb[:, :, channel if channel is not None else (2 if i % 50 < 24 else 1)] = 245
                self.output._player.push_video(rgb)
            i += 1

    def add_msgqueue(self, q):
        self.msgqueues.append(q)

    def put_msg_txt(self, text, info):
        for q in self.msgqueues:
            q.put(json.dumps({"status":"start","text":text,"cue_id":"test"}))

    def flush_talk(self):
        pass


class Proxy(Handler):
    def log_message(self, *_):
        pass

    def finish(self):
        try:
            super().finish()
        finally:
            _drop_upstream_connection('https', *self.config.app)


class DualEntry(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        directory = Path(self.tmp.name)
        cert, key = directory / "cert", directory / "key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-out", str(cert), "-keyout", str(key)], check=True, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        spki = x509.load_pem_x509_certificate(cert.read_bytes()).public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        sessions = object.__new__(SessionManager)
        sessions.__init__()
        sessions.init_builder(lambda *_: ColourProgramme())
        for module in (rtc_manager, show_routes):
            patcher = patch.object(module, "session_manager", sessions)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.rtc = rtc_manager.RTCManager(SimpleNamespace(stun=""))
        self.rtc._meeting_active_session = lambda: None
        self.rtc._sync_brain_session = lambda sid: None
        self.rtc._programme_voice_now = lambda: "fixture"
        self.hold_ticket = None

        @web.middleware
        async def hold_ticket_response(req, handler):
            response = await handler(req)
            if req.path == "/api/show/media-ticket" and self.hold_ticket:
                entered, proceed = self.hold_ticket
                entered.set()
                await proceed.wait()
            return response

        app = web.Application(middlewares=[hold_ticket_response])
        app["rtc_manager"] = self.rtc
        self.state = setup_show_routes(app, state_path=str(directory / "state"), audit_path=str(directory / "audit"))
        self.offers = 0
        self.sessions = sessions

        async def offer(req):
            self.offers += 1
            return await self.rtc.handle_offer(req)

        app.router.add_post("/offer", offer)
        app.router.add_post("/api/rtc/viewer-leave", self.rtc.handle_viewer_leave)
        async def programme(_):
            return web.json_response({"code": 0, "data": {"voice": "fixture"}})

        app.router.add_get("/api/programme", programme)
        app.router.add_static("/", ROOT / "web")
        self.origin = TestServer(app, scheme="https")
        await self.origin.start_server(ssl=tls)
        self.addAsyncCleanup(self.origin.close)
        self.addAsyncCleanup(self.rtc.shutdown)
        self.lan = str(self.origin.make_url("/")).rstrip("/")
        upstream = ("127.0.0.1", self.origin.port)
        conf = ProxyConfig("/kunyu", upstream, ("127.0.0.1", 1), "fixture", "isolated-test")
        self.proxy = ThreadingHTTPServer(("127.0.0.1", 0), type("FixtureProxy", (Proxy,), {"config": conf}))
        self.proxy.socket = tls.wrap_socket(self.proxy.socket, server_side=True)
        self.proxy_url = "https://127.0.0.1:" + str(self.proxy.server_port)
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()
        self.addCleanup(self.proxy.server_close)
        self.addAsyncCleanup(asyncio.to_thread, self.proxy.shutdown)
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        browser = await pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required",
            "--ignore-certificate-errors-spki-list=" + base64.b64encode(hashlib.sha256(spki).digest()).decode()])
        self.addAsyncCleanup(browser.close)
        self.context = await browser.new_context(http_credentials={"username": "fixture", "password": "isolated-test",
                                                                    "origin": self.proxy_url})
        self.addAsyncCleanup(self.context.close)
        self.errors = []

    async def desk_and_stage(self, base):
        stage = await self.context.new_page()
        stage.on("pageerror", lambda e: self.errors.append(str(e)))
        await stage.goto(base + "/index.html")
        await stage.wait_for_function("window.ShowAgent?.mediaAvailable()", timeout=8000)
        desk = await self.context.new_page()
        await desk.goto(base + "/console-legacy.html")
        await desk.wait_for_function("!document.querySelector('#btnStageToggle').disabled || !document.querySelector('#btnLeaseAcquire').disabled")
        if await desk.locator("#btnStageToggle").is_disabled():
            await desk.locator("#btnLeaseAcquire").click()
        await desk.locator("#btnStageToggle").click(timeout=8000)
        return desk, stage

    async def verify_playout(self, desk, stage, transport):
        try:
            await stage.wait_for_function("drivingState === 'live' && activeStageVideo().videoWidth === 160", timeout=18000)
        except Exception:
            print("stage status:", await stage.evaluate("() => [connState,drivingState,document.getElementById('videoStatusSub').textContent]"), "page errors:", self.errors)
            raise
        self.assertEqual(await stage.evaluate("pc.transport || 'webrtc'"), transport)
        # Only rVFC for the visible remote frame counts. Check changing programme pixels, too.
        frames = await stage.evaluate("""() => new Promise(resolve => {
            const v = activeStageVideo(), c = document.createElement('canvas').getContext('2d');
            const colors = new Set(); let count = 0;
            function next(now, meta) {
                c.drawImage(v, 0, 0, 1, 1); const [r,g] = c.getImageData(0,0,1,1).data;
                if (r > 150) colors.add('red'); if (g > 150) colors.add('green');
                if (++count >= 14 && colors.size === 2) resolve({count, time:meta.mediaTime});
                else v.requestVideoFrameCallback(next);
            } v.requestVideoFrameCallback(next);
            setTimeout(() => resolve({count, time:0}), 4000);
        })""")
        self.assertGreater(frames["time"], 0, frames)
        # Measure the actual audio track feeding the stage <audio>, not the muxer's input.
        peak = await stage.evaluate("""async () => {
            const a = document.querySelector('#audio'), ctx = new AudioContext();
            await ctx.resume();
            const s = ctx.createMediaStreamSource(a.srcObject), meter = ctx.createAnalyser(); s.connect(meter);
            const data = new Float32Array(2048); let peak=0;
            for(let i=0;i<20&&!peak;i++){await new Promise(r=>setTimeout(r,50));meter.getFloatTimeDomainData(data);
                peak=Math.max(...data.map(x=>Math.abs(x)));}
            await ctx.close();return peak;
        }""")
        self.assertGreater(peak, .02)
        await desk.get_by_text("已出画 · 待机", exact=True).wait_for(timeout=7000)
        self.assertEqual(len(self.rtc._programs), 1)
        self.assertFalse(self.errors, self.errors)
        # The user is on the desk, not the stage: verify two successive real
        # PGM pixels through the stage thumbnail relay, not just the status badge.
        source = self.sessions.get_session(await stage.evaluate("sessionid"))
        try:
            for channel in (0, 1):
                source.colour_channel = 2 - channel  # BGR programme -> RGB canvas
                await desk.wait_for_function(PGM_COLOR, arg=channel, timeout=6500)
        finally:
            source.colour_channel = None
        print(transport, "presented", frames, "audio peak", round(peak, 3), "PGM red -> green", flush=True)

    async def test_blocked_ice_falls_back_without_replacing_other_viewer(self):
        # A native LAN viewer is already receiving this programme. Only the
        # external stage is put behind an unavailable TURN/relay-only policy.
        # A read-only observer can join a programme but cannot create it.
        await self.rtc.ensure_program_session("fixture-live")
        observer = await self.context.new_page()
        await observer.goto(self.lan + "/assets/kutai-logo.png")
        sid = await observer.evaluate("""async () => {
            const peer = window.observer = new RTCPeerConnection({iceServers: []});
            peer.addTransceiver('video',{direction:'recvonly'});
            peer.addTransceiver('audio',{direction:'recvonly'});
            await peer.setLocalDescription(await peer.createOffer());
            if(peer.iceGatheringState!=='complete') await new Promise(r=>peer.onicegatheringstatechange=()=>{
                if(peer.iceGatheringState==='complete')r();});
            const body = {...peer.localDescription.toJSON(),viewer_id:'unchanged-observer',role:'viewer'};
            const a = await (await fetch('/offer',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();
            await peer.setRemoteDescription(a);return a.sessionid;
        }""")
        await observer.wait_for_function("observer.connectionState === 'connected'")
        original = self.rtc._programs[sid]["player"]
        conf = self.proxy.RequestHandlerClass.config
        conf.ice_script = build_ice_script(json.dumps([{"urls": "turn:127.0.0.1:1?transport=tcp",
                                                        "username": "fixture", "credential": "unavailable"}]))
        await self.context.add_init_script("""if (location.pathname.endsWith('/kunyu/index.html')) {
            window.RTCPeerConnection = class extends RTCPeerConnection {
                constructor(cfg) { super({...cfg, iceTransportPolicy:'relay'}); }
            };
        }""")
        desk, stage = await self.desk_and_stage(self.proxy_url + "/kunyu")
        await stage.wait_for_function("_answerAppliedAt !== null && pc?.transport !== 'https'", timeout=12000)
        self.assertFalse(await stage.evaluate("ShowAgent.status().video.presented"))
        self.assertNotIn("已出画", await desk.locator("#avatarStatus").inner_text())
        # Keep the real first-frame deadline. An HTTP answer is not success.
        await stage.wait_for_function("pc?.transport === 'https'", timeout=32000)
        await self.verify_playout(desk, stage, "https")
        self.assertEqual(await stage.evaluate("sessionid"), sid)
        self.assertEqual(self.offers, 2)  # 1 observer, 1 native attempt; no retry loop
        self.assertIs(self.rtc._programs[sid]["player"], original)
        # 只数真正在收流的连接：被 relay-only 策略卡死的原生那一路还没
        # failed（处于 connecting，靠 30s 未连通回收退出队列），而 HTTPS
        # 续接按设计“不驱逐别的观众”，不会顺手清掉同 viewer 的旧 pc。
        # 要紧的是老观众和 HTTPS 舞台各一路、都没被顶掉。
        connected = [pc for pc in self.rtc.pcs_by_session[sid] if pc.connectionState == "connected"]
        self.assertEqual(len(connected), 2, [(self.rtc._viewer_roles.get(pc), pc.connectionState)
                                             for pc in self.rtc.pcs_by_session[sid]])
        self.assertIn("unchanged-observer", {self.rtc._viewer_ids.get(pc) for pc in connected})
        await desk.locator("#btnStageToggle").click()
        await stage.wait_for_function("connState === 'idle'")
        await observer.wait_for_function("""async () => {
            const s=await observer.getStats();return [...s.values()].some(x=>x.type==='inbound-rtp'&&x.kind==='video'&&x.framesReceived>5)
                && observer.connectionState==='connected';
        }""")
        await observer.evaluate("observer.close()")

    async def test_cancel_while_ticket_is_pending_never_restarts(self):
        entered, proceed = asyncio.Event(), asyncio.Event()

        self.hold_ticket = entered, proceed
        self.addCleanup(proceed.set)
        desk, stage = await self.desk_and_stage(self.proxy_url + "/kunyu")
        await asyncio.wait_for(entered.wait(), timeout=5)
        await desk.get_by_role("button", name="取消连接", exact=True).click(timeout=6000)
        await stage.wait_for_function("pc === null && drivingState === 'idle'")
        proceed.set()
        await stage.wait_for_timeout(350)
        self.assertFalse(self.rtc.pcs)
        self.assertFalse(await stage.evaluate("ShowAgent.status().video.presented"))
        self.assertEqual(self.offers, 0)
        self.hold_ticket = None
        await desk.get_by_role("button", name="连接画面", exact=True).click(timeout=6000)
        await self.verify_playout(desk, stage, "https")

    async def test_authenticated_prefix_keeps_working_native_media(self):
        # Native host candidates are viable on loopback. Configuring a TURN
        # server must not force media onto HTTPS if WebRTC already works.
        conf = self.proxy.RequestHandlerClass.config
        conf.ice_script = build_ice_script(json.dumps([{"urls": "turn:127.0.0.1:1?transport=tcp",
                                                        "username": "fixture", "credential": "unused"}]))
        desk, stage = await self.desk_and_stage(self.proxy_url + "/kunyu")
        await self.verify_playout(desk, stage, "webrtc")
        self.assertEqual(self.offers, 1)

    async def test_mobile_director_same_tab(self):
        desk=await self.context.new_page()
        await desk.set_viewport_size({"width":360,"height":680})
        desk.on("pageerror",lambda e: self.errors.append(str(e)))
        await desk.goto(self.proxy_url+"/kunyu/console-next.html?rehearsal=1&remote=1&workspace=full")
        await desk.locator("#directorConsentAllow").click(timeout=6000)
        await desk.locator("#localStageButton").click(timeout=5000)
        await desk.wait_for_selector("#localStage",timeout=4000)
        stage=await (await desk.query_selector("#localStage")).content_frame()
        await stage.wait_for_url("**/index.html?**",timeout=5000)
        await stage.wait_for_function("window.ShowAgent && drivingState==='live' && activeStageVideo().videoWidth===160",timeout=15000)
        self.assertEqual(len(self.context.pages),1)
        self.assertTrue(await stage.evaluate("""() => {
            const r=activeStageVideo().getBoundingClientRect();
            return r.width>=innerWidth*.9 && r.height>=innerHeight*.8 &&
                r.top>=-2 && r.bottom<=innerHeight+2;
        }"""))
        sid=await stage.evaluate("sessionid")
        await desk.wait_for_function("sid=>KunyuRehearsal.state.avatar.sessionid===sid",arg=sid,timeout=6000)
        await desk.locator("#speech").fill("字幕验收",timeout=4000)
        await desk.locator("#say").click(timeout=4000)
        await desk.locator("#programMonitorName").scroll_into_view_if_needed()
        await stage.locator("#vcLine",has_text="字幕验收").wait_for(timeout=4000)
        self.assertEqual(self.errors,[])
        await desk.locator("#localStageButton").click()
        self.assertEqual(await desk.locator("#localStage").count(),0)

    async def test_lan_native_webrtc(self):
        desk, stage = await self.desk_and_stage(self.lan)
        await self.verify_playout(desk, stage, "webrtc")
        self.assertEqual(self.offers, 1)

    async def test_authenticated_prefix_without_turn(self):
        desk, stage = await self.desk_and_stage(self.proxy_url + "/kunyu")
        await self.verify_playout(desk, stage, "https")
        self.assertEqual(self.offers, 0)
        sid = await stage.evaluate("sessionid")
        for status in ("start", "end"):
            for q in self.sessions.get_session(sid).msgqueues:
                q.put(json.dumps({"status": status, "text": "字幕验收", "cue_id": "test"}))
        await stage.wait_for_function("document.querySelector('#captionAnnounce').textContent.includes('字幕验收')")
        previous = await stage.evaluate("viewerInstance")
        player = self.rtc._programs[sid]["player"]
        await desk.get_by_text("工具与诊断", exact=True).click(timeout=5000)
        await desk.get_by_text("维护与录像", exact=True).click(timeout=5000)
        await desk.get_by_role("button", name="重连画面", exact=True).click(timeout=5000)
        await stage.wait_for_function("old => viewerInstance > old && drivingState === 'live'", arg=previous, timeout=16000)
        self.assertIs(self.rtc._programs[sid]["player"], player)
        self.assertEqual(len(self.rtc.pcs_by_session[sid]), 1)
        # 舞台侧已经 live 不代表编导台的 ShowState 追上了；按钮文案还是
        # 「连接画面」时点下去会再发一次 avatar_start，舞台永远不会 idle。
        await desk.wait_for_function(
            "document.getElementById('btnStageToggle').textContent.trim() === '断开画面'", timeout=8000)
        await desk.locator("#btnStageToggle").click()
        await stage.wait_for_function("connState === 'idle' && pc === null")
        for _ in range(40):
            if not self.rtc.pcs:
                break
            await asyncio.sleep(.05)
        self.assertFalse(self.rtc.pcs)
