"""Loopback Chromium: exercise the operator's actual agenda -> console -> host clicks.
The 12-item/180-minute program is fixture data. No three-hour soak, mic, avatar,
LLM, or physical PA: the formal start boundary records the payload and acknowledges it without starting a host.
Run: PYTHONPATH=. KUNYU_TEST_CHROMIUM=... python tests/verify_run_show_handoff.py
"""
import asyncio
import json
import os
import socket
import subprocess
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from server import show_routes
from server.show_state import ShowState

ROOT = Path(__file__).resolve().parents[1]
MINUTES = [5,20,15,25,10,25,15,25,15,15,4,6]
TITLES = ['正式开场','领导致辞','战略发布','业务重点分享','茶歇','重点项目','受控问答','执行计划','启动仪式','领导总结','正式收尾','机动时间']


class FormalStartHandoff(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(patch.dict(os.environ, KUNYU_REHEARSAL_ROOT=self.tmp.name,
                                     KUNYU_CONTROL_TOKEN='', EVENT_CONTROL_TOKEN=''))
        self.started=asyncio.Queue()
        turn=os.getenv('KUNYU_TEST_TURN_BIN') or shutil.which('turnserver')
        self.ice=[]
        if turn:
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
            proc=subprocess.Popen([turn,'-n','--no-cli','--no-tls','--no-dtls','--no-udp',
                '--no-tcp-relay','--listening-ip=127.0.0.1','--relay-ip=127.0.0.1',
                '--listening-port='+str(port),'--allow-loopback-peers',
                '--denied-peer-ip=0.0.0.0-255.255.255.255','--allowed-peer-ip=127.0.0.1',
                '--denied-peer-ip=::-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff','--relay-threads=1',
                '--lt-cred-mech','--realm=qa.local','--user=fixture:local-only',
                '--pidfile='+self.tmp.name+'/turn.pid','--userdb='+self.tmp.name+'/turn.db','--log-file=stdout'],
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            def stop_turn():
                proc.terminate();proc.wait(timeout=5)
            self.addCleanup(stop_turn)
            self.ice=[dict(urls='turn:127.0.0.1:%d?transport=tcp'%port,username='fixture',credential='local-only')]
        async def capture_start(req):
            await self.started.put(await req.json())
            return web.json_response({'code':0,'data':{'source_frames':0}})
        async def status(req):
            return web.json_response({'code':0,'data':{'brain':None,'running':False}})
        async def devices(req):
            return web.json_response({'code':0,'server_capture':True,'devices':[]})
        async def offer(req):
            src=await req.json()
            ans=await self.sender.evaluate("""async ({sdp,type})=>{
              const pc=new RTCPeerConnection({iceServers:window.KUNYU_ICE_SERVERS}); window.qaPc=pc;
              const canvas=document.createElement('canvas'); canvas.width=160;canvas.height=90;
              const ctx=canvas.getContext('2d');let tick=0;
              const draw=()=>{ctx.fillStyle='#ac1234';ctx.fillRect(0,0,160,90);
                  ctx.fillStyle='#ffffff';ctx.fillRect(tick++%100,4,8,8)};
              draw(); window.qaTick=setInterval(draw,80);const stream=canvas.captureStream(12);
              await pc.setRemoteDescription({sdp,type});pc.addTrack(stream.getVideoTracks()[0],stream);
              await pc.setLocalDescription(await pc.createAnswer());
              if(pc.iceGatheringState!=='complete') await new Promise(resolve=>{
                pc.addEventListener('icegatheringstatechange',()=>{if(pc.iceGatheringState==='complete')resolve()})});
              return pc.localDescription.toJSON();
            }""",src)
            return web.json_response({**ans,'sessionid':1601})
        self.app=web.Application()
        async def sender_page(req):
            return web.Response(text='<title>QA synthetic video</title>',content_type='text/html')
        self.app.router.add_get('/qa-source',sender_page)
        self.app.router.add_post('/offer',offer)
        show_routes.setup_show_routes(self.app,state=ShowState(state_path='',audit_path=''))
        self.app.router.add_post('/api/meeting/start',capture_start)
        self.app.router.add_post('/api/host/start',capture_start)
        self.app.router.add_get('/api/host/status',status)
        self.app.router.add_get('/api/host/devices',devices)
        self.app.router.add_static('/',ROOT/'web')
        self.srv=TestServer(self.app)
        await self.srv.start_server()
        self.addAsyncCleanup(self.srv.close)
        self.base=str(self.srv.make_url('/'))
        pw=await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        browser=await pw.chromium.launch(executable_path=os.getenv('KUNYU_TEST_CHROMIUM'),args=['--allow-loopback-in-peer-connection','--disable-features=WebRtcHideLocalIpsWithMdns'])
        self.addAsyncCleanup(browser.close)
        self.ctx=await browser.new_context(viewport={'width':1440,'height':950})
        self.addAsyncCleanup(self.ctx.close)
        await self.ctx.add_init_script('window.KUNYU_ICE_SERVERS='+json.dumps(self.ice))
        # Block third-party calls including any legacy metrics or RTC resources.
        async def loopback_only(route):
            if route.request.url.startswith(self.base): await route.continue_()
            else: await route.abort()
        await self.ctx.route('**/*',loopback_only)
        self.sender=await self.ctx.new_page()
        await self.sender.goto(self.base+'qa-source')
        self.p=await self.ctx.new_page()

    async def formal_start(self,host):
        await host.wait_for_load_state('domcontentloaded')
        await host.locator('#btnConnect').click(timeout=6000)
        try:
            await host.wait_for_function("document.querySelector('#video').videoWidth>0",timeout=12000)
        except Exception:
            print('HOST',await host.evaluate("({phase:stagePhase,status:pc?.connectionState,err:document.querySelector('#stageHint')?.textContent})"))
            print('PEER',await self.sender.evaluate("window.qaPc?.connectionState"))
            raise
        await host.locator('#btnStart').click(timeout=8000)
        req=await asyncio.wait_for(self.started.get(),8)
        await host.wait_for_function('typeof starting!=="undefined" && !starting',timeout=3500)
        return req

    async def test_plain_host_keeps_explicitly_edited_free_agenda(self):
        # An unrelated host tab must not silently adopt a previous meeting's plan.
        host=self.p
        await host.goto(self.base+'host.html')
        title=host.locator('#agendaList .kt-agenda-title').first
        await title.fill('不绑定节目单的独立会议')
        await title.press('Tab')
        req=await self.formal_start(host)
        self.assertEqual(req['agenda'][0]['title'],'不绑定节目单的独立会议')
        self.assertNotIn('rundown_id',req.get('event') or {})

    async def test_edited_twelve_cue_handoff_enters_actual_start_payload(self):
        cues=[dict(id='qa-%02d'%i,title=t,minutes=m,kind='qa' if i==7 else 'human',
                   owner='编导',content='第%d项串词'%i,backup='') for i,(m,t) in enumerate(zip(MINUTES,TITLES),1)]
        self.assertEqual(sum(MINUTES),180)
        raw=json.dumps({'schema':'kunyu-kickoff-plan/1','cues':cues},ensure_ascii=False)
        await self.p.goto(self.base+'meeting-agenda.html#plan='+quote(raw,safe=''))
        editor=self.p.locator('#meetingAgendaDesk')
        await editor.locator('[data-a=editor]').click(timeout=10000)
        await editor.locator('[data-v=name]').fill('现场修改的正式开场')
        await editor.locator('[data-a=save]').click()
        await editor.locator('[data-a=close]').click()
        await self.p.get_by_text('交给正式编导台 →',exact=True).click(timeout=7000)
        await self.p.get_by_role('dialog').get_by_role('button',name='载入节目单').click(timeout=5000)
        await self.p.wait_for_url('**/console-next.html**')
        await expect(self.p.locator('#list')).to_contain_text('现场修改的正式开场')
        await self.p.locator('#guideDetails summary').click(timeout=6000)
        await self.p.locator('#guideAdvanced').click(timeout=6000)
        await expect(self.p.locator('.director-agenda [data-v=summary]')).to_contain_text('180 分钟')
        async with self.ctx.expect_page() as ep:
            await self.p.locator('.director-agenda [data-v=hostlink]').click(timeout=6000)
        host=await ep.value
        req=await self.formal_start(host)
        observed=req['agenda']
        self.assertEqual([c.get('id') for c in observed],[c['id'] for c in cues],
            'The actual start request did not receive the same ordered IDs: '+repr([(c.get('id'),c.get('title')) for c in observed]))
        self.assertEqual(observed[0]['title'],'现场修改的正式开场')
        self.assertEqual([c['minutes'] for c in observed],MINUTES)
        self.assertEqual([c['script'] for c in observed],[x['content'] for x in cues])
        self.assertEqual(len(req['event']['plan_sha256']),64)
        self.assertTrue(req['event']['rundown_id'])

if __name__=='__main__':
    unittest.main()
