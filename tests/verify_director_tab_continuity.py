"""Real Chromium navigation + ShowState + stage H.264 receiver. No venue dependency."""
import asyncio
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from playwright.async_api import async_playwright
from server.show_state import ShowState, ShowCommandError

ROOT = Path(os.environ.get("KUNYU_TEST_ROOT",Path(__file__).resolve().parents[1]))
WEB = Path(os.environ.get("KUNYU_TEST_STAGE_WEB",ROOT/"web"))
MIME = 'video/mp4; codecs="avc1.42C01F,mp4a.40.2"'


class DirectorTab(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.clip = subprocess.check_output(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=size=160x90:rate=25",
            "-f","lavfi","-i","anullsrc=r=16000:cl=mono","-t","12","-c:v","libx264","-threads","1","-profile:v","baseline",
            "-pix_fmt","yuv420p","-g","15","-c:a","aac","-movflags","empty_moov+default_base_moof+frag_keyframe","-f","mp4","pipe:1"])

    async def asyncSetUp(self):
        self.s = ShowState(state_path="",audit_path="")
        self.writes, self.tickets, self.media, self.ws = [], [], [], None
        self.offers = 0
        app = web.Application()
        async def handle(req):
            p=req.path
            if p == "/api/show/state":
                return web.json_response({"code":0,"data":self.s.snapshot()})
            if p == "/api/show/command":
                body=await req.json()
                self.writes.append(body["action"])
                try: data=await self.s.execute(body)
                except ShowCommandError as e: return web.json_response({"code":e.code,"message":e.message},status=e.status)
                if self.ws is not None and not self.ws.closed:
                    await self.ws.send_json({"type":"state","data":self.s.snapshot()})
                return web.json_response({"code":0,"data":data})
            if p == "/api/show/ws":
                ws=web.WebSocketResponse()
                await ws.prepare(req); self.ws=ws
                await ws.send_json({"type":"hello","data":{"viewer":False,"media_key":"fixture-key"}})
                await ws.send_json({"type":"state","data":self.s.snapshot()})
                async for _ in ws: pass
                return ws
            if p == "/api/show/media-ticket":
                self.tickets.append(await req.json())
                return web.json_response({"ticket":"fixture-ticket"})
            if p == "/api/show/media":
                ws=web.WebSocketResponse(protocols=["kunyu-stage-v1"])
                await ws.prepare(req); self.media.append(ws)
                await ws.send_json({"session":{"sessionid":"show-1","viewer_instance":1,"audio_owner":True},"mime":MIME})
                await ws.send_bytes(self.clip)
                async for _ in ws: pass
                return ws
            if p == "/offer": self.offers+=1
            if p.startswith("/api/") or req.method!="GET": return web.json_response({"code":0,"data":{}})
            if p=="/director":
                return web.Response(text="""<a href="/away">away</a><script src="/assets/js/console-rehearsal.js"></script>
                    <script>KunyuRehearsal.start()</script>""",content_type="text/html")
            if p=="/away": return web.Response(text='<a href="/director">back</a>',content_type="text/html")
            if p=="/assets/js/console-rehearsal.js": return web.FileResponse(ROOT / "web" / p.lstrip("/"))
            if p=="/index.html":
                return web.Response(text=(WEB/"index.html").read_text().replace("<head>",'<head><meta name="kunyu-base-path" content="/">',1),content_type="text/html")
            path=WEB/p.lstrip("/")
            if path.is_file(): return web.FileResponse(path)
            return web.Response(text="",content_type="text/css" if p.endswith(".css") else "text/javascript")
        app.router.add_route("*","/{path:.*}",handle)
        runner=web.AppRunner(app); await runner.setup(); self.addAsyncCleanup(runner.cleanup)
        site=web.TCPSite(runner,"127.0.0.1",0); await site.start()
        self.url="http://127.0.0.1:"+str(site._server.sockets[0].getsockname()[1])
        pw=await async_playwright().start();self.addAsyncCleanup(pw.stop)
        browser=await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"),args=["--no-sandbox","--autoplay-policy=no-user-gesture-required","--disable-renderer-backgrounding"])
        self.addAsyncCleanup(browser.close)
        self.ctx=await browser.new_context()
        self.pg=await self.ctx.new_page()
        await self.pg.goto(self.url+"/director")
        await self.ready(self.pg)
        await self.pg.evaluate("KunyuRehearsal.acquire()")

    async def ready(self,page):
        await page.wait_for_function("window.KunyuRehearsal?.status().connected")
    async def owns(self,page):
        return await page.evaluate("KunyuRehearsal.status().writable")

    async def test_same_tab_refresh_and_back_only_read(self):
        lease=self.s.active_lease()["id"]
        await self.pg.reload(); await self.ready(self.pg)
        self.assertTrue(await self.owns(self.pg))
        await self.pg.locator('a').click(); await self.pg.locator('a').click(); await self.ready(self.pg)
        self.assertTrue(await self.owns(self.pg))
        self.assertEqual(self.s.active_lease()["id"],lease)
        self.assertEqual(self.writes,["lease_acquire"])

    async def test_new_tab_and_opener_require_confirmation(self):
        for method in ("fresh", "opener"):
            if method=="fresh":
                tab=await self.ctx.new_page(); await tab.goto(self.url+"/director")
            else:
                async with self.pg.expect_popup() as event: await self.pg.evaluate("window.open('/director')")
                tab=await event.value
            await self.ready(tab)
            self.assertFalse(await self.owns(tab),method)
            await tab.close()
        self.assertEqual(self.writes,["lease_acquire"])

    async def test_media_stop_preserves_live_lease_without_restart(self):
        old=self.s.active_lease()["id"]
        await self.s.execute({"action":"avatar_stop","command_id":"stop-show","lease_id":old,"actor":"director",
            "expected_revision":self.s.snapshot()["revision"]})
        await self.pg.reload(); await self.ready(self.pg)
        self.assertTrue(await self.owns(self.pg)); self.assertEqual(self.writes,["lease_acquire"])

    async def test_handover_or_no_lease_never_auto_acquires(self):
        old=self.s.active_lease()["id"]
        other=await self.s.execute({"action":"lease_takeover","command_id":"other-take","actor":"other","args":{"expected_lease_id":old}})
        await self.s.execute({"action":"lease_release","command_id":"other-handback","actor":"other","lease_id":other["lease_id"]})
        await self.pg.reload(); await self.ready(self.pg)
        self.assertFalse(await self.owns(self.pg))
        self.assertEqual(self.writes,["lease_acquire"])

    async def test_director_expiry_and_manual_regain_do_not_cut_stage(self):
        stage=await self.ctx.new_page()
        await stage.goto(self.url+"/index.html?show_control=1")
        await stage.wait_for_function("window.ShowAgent?.mediaAvailable() && window.KunyuStageMedia?.supported()")
        await stage.evaluate("start()")
        await stage.wait_for_function("drivingState==='live' && document.getElementById('video').videoWidth===160")
        await stage.evaluate("""() => {window.ticks=0;const v=document.getElementById('video');
            const cb=(_,m)=>{window.ticks=m.presentedFrames;v.requestVideoFrameCallback(cb)};v.requestVideoFrameCallback(cb)}""")
        await stage.wait_for_function("ticks>0")
        before=await stage.evaluate("ticks")
        self.s._lease["expires_at"] = int(time.time()*1000)-1
        await self.pg.evaluate("KunyuRehearsal.refresh()")
        self.assertFalse(await self.owns(self.pg)); self.assertEqual(self.writes,["lease_acquire"])
        await self.ws.send_json({"type":"state","data":self.s.snapshot()})
        await stage.wait_for_function("n=>ticks>n+2",arg=before)
        after=await stage.evaluate("ticks")
        await self.pg.evaluate("KunyuRehearsal.acquire()")
        await stage.wait_for_function("n=>ticks>n+2",arg=after)
        self.assertTrue(await self.owns(self.pg)); self.assertEqual(self.writes,["lease_acquire","lease_acquire"])
        self.assertEqual((len(self.media),len(self.tickets),self.offers),(1,1,0))
        self.assertFalse(self.media[0].closed)

    async def test_formal_host_replacement_same_sid_invalidates_consent(self):
        runner=SimpleNamespace(brain=SimpleNamespace(state="discussing"),started_at=10)
        with patch.dict(sys.modules,{"host.runner":SimpleNamespace(runner=runner)}):
            self.s.snapshot()
            runner.brain=SimpleNamespace(state="discussing"); runner.started_at=20
            await self.pg.reload(); await self.ready(self.pg)
            self.assertFalse(await self.owns(self.pg))
            self.assertEqual(self.writes,["lease_acquire"])
