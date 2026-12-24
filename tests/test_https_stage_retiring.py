"""Never lose a previously live programme just because the old HTTPS sender is retiring."""
import asyncio
import os
import shutil
from pathlib import Path
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web, WSMsgType, WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer
from playwright.async_api import async_playwright

from server import stage_media as sm
from server.show_routes import SHOW_STAGE

ROOT=Path(os.environ.get("KUNYU_TEST_ROOT", Path(__file__).resolve().parents[1]))


class BusyStageRecovery(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("ffmpeg"):
            raise unittest.SkipTest("ffmpeg required for synthetic stage video")
        cls.clip=subprocess.check_output(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=size=160x90:rate=25",
            "-f","lavfi","-i","anullsrc=r=16000:cl=mono","-t","2","-c:v","libx264","-threads","1","-profile:v","baseline",
            "-pix_fmt","yuv420p","-level","3.1","-g","15","-c:a","aac","-movflags","empty_moov+default_base_moof+frag_keyframe","-f","mp4","pipe:1"])

    async def asyncSetUp(self):
        self.first_ready=asyncio.Event();self.allow_first=asyncio.Event();self.allow_first.set()
        self.keep_first=asyncio.Event();self.keep_first.set()
        self.detach_entered=asyncio.Event();self.finish_detach=asyncio.Event();self.finish_detach.set()
        self.opens=[];self.ws=[];self.ticket_responses=[];self.upgrade_rejections=[];self.sending=0;self.max_sending=0
        async def attach(peer,viewer,resume,strict=False):
            self.opens.append((peer,viewer,resume,strict))
            if len(self.opens)==1:
                self.first_ready.set();await self.allow_first.wait()
            if strict and resume!="programme-one":
                raise LookupError("programme ended")
            return "programme-one",{"sessionid":"programme-one","audio_owner":True,"viewer_instance":len(self.opens)}
        async def detach(sid,peer):
            if peer is self.opens[0][0]:
                self.detach_entered.set()
                # A resource cleanup may finish even if its HTTP request was cancelled.
                while not self.finish_detach.is_set():
                    try:await self.finish_detach.wait()
                    except asyncio.CancelledError:continue
        async def pump(ws,peer):
            self.sending+=1;self.max_sending=max(self.max_sending,self.sending)
            self.ws.append(ws)
            try:
                await ws.send_bytes(self.clip)
                await ws.receive()
                if peer is self.opens[0][0]: await self.keep_first.wait()
            finally:
                self.sending-=1
        fake=patch.object(sm,"_pump",pump);fake.start();self.addCleanup(fake.stop)
        self.owner=SimpleNamespace(closed=False)
        self.bridge=SimpleNamespace(stage_ws=self.owner,online=lambda:True,media_key="fixture",media_viewer=None)
        self.gate=sm.StageMediaGate()
        app=web.Application();app[SHOW_STAGE]=self.bridge;app[sm.GATE]=self.gate
        app["rtc_manager"]=SimpleNamespace(open_stage_stream=attach,close_stage_stream=detach)
        async def ticket(req):
            try: r=await sm.media_ticket(req)
            except web.HTTPException as e:
                self.ticket_responses.append(e.status);raise
            self.ticket_responses.append(r.status);return r
        async def media(req):
            try:return await sm.media_ws(req)
            except web.HTTPException as exc:
                self.upgrade_rejections.append(exc.status);raise
        app.router.add_post("/api/show/media-ticket",ticket);app.router.add_get("/api/show/media",media)
        self.offers=0
        async def surface(req):
            path=req.path
            if path=="/api/show/ws":
                ws=web.WebSocketResponse();await ws.prepare(req)
                await ws.send_json({"type":"hello","data":{"media_key":"fixture","viewer":False}})
                async for _ in ws: pass
                return ws
            if path=="/offer": self.offers+=1
            if path.startswith("/api/") or req.method!="GET":return web.json_response({"code":0,"data":{}})
            p=ROOT/"web"/path.lstrip("/")
            if path=="/index.html":return web.Response(text=p.read_text().replace("<head>",'<head><meta name="kunyu-base-path" content="/">',1),content_type="text/html")
            if p.is_file():return web.FileResponse(p)
            return web.Response(text="",content_type="text/css" if path.endswith(".css") else "text/javascript")
        app.router.add_route("*","/{any:.*}",surface)
        self.client=TestClient(TestServer(app));await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.addCleanup(self.keep_first.set)
        self.addCleanup(self.finish_detach.set)
        self.addCleanup(self.allow_first.set)
        self.origin=str(self.client.make_url("/")).rstrip("/")
        self.headers={"Origin":self.origin,"X-Kunyu-Stage":"fixture",
                      "X-Control-Token":os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or ""}

    async def ticket(self, viewer="stage-one",sid="",key="fixture"):
        r=await self.client.post("/api/show/media-ticket",headers={**self.headers,"X-Kunyu-Stage":key},
            json={"viewer_id":viewer,"resume":sid,"resume_only":bool(sid)})
        return r.status, (await r.json())["ticket"] if r.status==200 else ""

    async def connect(self, token):
        return await self.client.ws_connect("/api/show/media",protocols=[sm.PROTOCOL,token],headers={"Origin":self.origin})

    async def open_first(self):
        _,ticket=await self.ticket(); first=await self.connect(ticket)
        await self.first_ready.wait()
        return first

    async def test_ticket_requires_exact_receiver_and_permission(self):
        first=await self.open_first();await first.receive_json()
        self.assertEqual((await self.ticket(sid="programme-one"))[0],503)
        self.assertEqual((await self.ticket(sid="programme-one",key="not-current"))[0],403)
        for viewer,sid in [("different","programme-one"),("stage-one","different"),("stage-one","")]:
            status,token=await self.ticket(viewer,sid)
            self.assertEqual(status,200)
            with self.assertRaises(WSServerHandshakeError) as ctx:
                await self.connect(token)
            self.assertEqual(ctx.exception.status,409)
        self.assertEqual(len(self.opens),1)
        await first.close()

    async def test_ticket_then_ownership_busy_race_returns_1013_without_second_stream(self):
        self.allow_first.clear()
        first=await self.open_first()
        try:
            status,ticket=await self.ticket(sid="programme-one")
            self.assertEqual(status,200)
        finally:
            self.allow_first.set()
        await first.receive_json()
        second=await self.connect(ticket)
        msg=await second.receive(timeout=2)
        self.assertEqual((msg.type,msg.data),(WSMsgType.CLOSE,1013))
        self.assertEqual(len(self.opens),1)
        self.assertTrue(self.gate.busy)
        await second.close();await first.close()

    async def test_lost_owner_after_busy_upgrade_is_terminal_1008(self):
        self.allow_first.clear()
        first=await self.open_first()
        try:
            status,ticket=await self.ticket(sid="programme-one")
            self.assertEqual(status,200)
        finally:
            self.allow_first.set()
        await first.receive_json()
        original=web.WebSocketResponse.prepare
        async def rotate(ws,req):
            result=await original(ws,req)
            self.bridge.stage_ws=SimpleNamespace(closed=False)
            self.bridge.media_key="rotated"
            return result
        with patch.object(web.WebSocketResponse,"prepare",rotate):
            retry=await self.connect(ticket)
            msg=await retry.receive(timeout=2)
            self.assertEqual((msg.type,msg.data),(WSMsgType.CLOSE,1008))
        self.assertEqual(len(self.opens),1)
        await retry.close();await first.close()

    async def test_slow_old_cleanup_does_not_hold_or_later_unlock_successor(self):
        self.finish_detach.clear()
        try:
            first=await self.open_first();await first.receive_json()
            await first.close();await asyncio.wait_for(self.detach_entered.wait(),2)
            status,t=await self.ticket(sid="programme-one")
            self.assertEqual(status,200)
            second=await self.connect(t);await second.receive_json()
            self.finish_detach.set();await asyncio.sleep(.05)
            self.assertTrue(self.gate.busy)
            self.assertIs(self.bridge.media_viewer,self.opens[1][0])
            self.assertEqual(self.max_sending,1)
            await second.close()
        finally:
            self.finish_detach.set()

    async def test_chromium_recovers_real_presented_frame_when_old_sender_is_slow_to_leave(self):
        pw=await async_playwright().start();self.addAsyncCleanup(pw.stop)
        browser=await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"),args=["--autoplay-policy=no-user-gesture-required"])
        self.addAsyncCleanup(browser.close)
        page=await browser.new_page()
        # Model one asymmetric failure: the audience receives a close event
        # first, while the old receiver still looks live on the server. Keep
        # the actual first socket until the retry reaches the production gate.
        await page.add_init_script("""
          const NativeWS=window.WebSocket;
          window.WebSocket=class extends NativeWS {
            constructor(...args){super(...args);
              if(!window.oldMediaSocket && new URL(this.url).pathname==='/api/show/media')window.oldMediaSocket=this;}
            close(...args){if(this===window.oldMediaSocket && window.laggingClose)return; super.close(...args);}
          };
        """)
        try:
            await page.goto(self.origin+"/index.html?show_control=1")
            await page.wait_for_function("window.ShowAgent?.mediaAvailable() && window.KunyuStageMedia?.supported()")
            await page.evaluate("start()")
            live="connState==='connected' && drivingState==='live' && sessionid==='programme-one' && document.querySelector('#video').videoWidth===160"
            await page.wait_for_function(live,timeout=4500)
            initial=await page.evaluate_handle("document.querySelector('#video').srcObject")
            await page.evaluate("""() => {window.laggingClose=true;
                window.oldMediaSocket.dispatchEvent(new CloseEvent('close',{code:1012}));}""")
            for _ in range(180):
                if 503 in self.ticket_responses or 409 in self.upgrade_rejections:break
                await asyncio.sleep(.025)
            self.assertGreaterEqual(len(self.ticket_responses),2)
            await page.evaluate("() => { window.laggingClose=false; window.oldMediaSocket.close(); }")
            await page.wait_for_function(live,timeout=6000)
            self.assertFalse(await page.evaluate("old => document.querySelector('#video').srcObject === old",initial))
            self.assertEqual(self.ticket_responses,[200,503,200])
            self.assertEqual(len(self.opens),2)
            self.assertEqual(self.opens[-1][2:],("programme-one",True))
            self.assertEqual((self.offers,self.max_sending),(0,1))
        finally:
            self.keep_first.set()

    async def test_hidden_https_stage_proves_decoded_frames_while_all_composited_dropped(self):
        pw=await async_playwright().start();self.addAsyncCleanup(pw.stop)
        browser=await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"),args=["--autoplay-policy=no-user-gesture-required"])
        self.addAsyncCleanup(browser.close)
        page=await browser.new_page()
        await page.goto(self.origin+"/index.html?show_control=1")
        await page.wait_for_function("window.ShowAgent?.mediaAvailable() && window.KunyuStageMedia?.supported()")
        await page.evaluate("start()")
        await page.wait_for_function("pc?.transport==='https' && drivingState==='live' && document.querySelector('#video').videoWidth>2",timeout=6000)
        result=await page.evaluate('''async () => {
          const video=document.querySelector('#video');
          Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});
          Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>'hidden'});
          let total=1000;
          // Hidden Chrome drops every composited frame; only the decoded total moves.
          video.getVideoPlaybackQuality=()=>({totalVideoFrames:total,droppedVideoFrames:total-7});
          const first=window.stageOpeningBackgroundVideo();
          await new Promise(r=>setTimeout(r,120));
          total+=20;
          const second=window.stageOpeningBackgroundVideo();
          return {first,second};
        }''')
        self.assertIsNone(result["first"])
        self.assertIsNotNone(result["second"])
        self.assertGreater(result["second"]["frames"],0)
        self.assertLessEqual(result["second"]["frame_age_ms"],1800)
