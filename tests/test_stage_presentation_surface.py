"""Chromium with the real index/ShowAgent and a local canvas track. No remote service or PA."""
import os
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get('KUNYU_TEST_ROOT', Path(__file__).resolve().parents[1]))


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class Surface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        srv = ThreadingHTTPServer(('127.0.0.1', 0), partial(Quiet, directory=ROOT/'web'))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        cls.addClassCleanup(srv.server_close)
        cls.addClassCleanup(srv.shutdown)
        cls.base = 'http://127.0.0.1:'+str(srv.server_port)
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=os.getenv('KUNYU_TEST_CHROMIUM'),
                                         args=['--autoplay-policy=no-user-gesture-required'])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page=self.browser.new_page(viewport={'width':1280,'height':820})
        self.addCleanup(self.page.close)

    def video(self):
        p=self.page
        p.goto(self.base+'/index.html?show_control=1')
        p.wait_for_function('window.ShowAgent && typeof visibleStageVideoStalled==="function"')
        # Local media only; hold the synthetic sender still on demand.
        p.evaluate("""async()=>{
          const el=document.querySelector('#video'),c=document.createElement('canvas');
          c.width=160;c.height=90; window.fixtureCanvas=c;
          const ctx=c.getContext('2d');let t=0;
          window.paintFixture=()=>{ctx.fillStyle=(++t)%2?'#319':'#f82';ctx.fillRect(0,0,c.width,c.height)};
          paintFixture();const stream=c.captureStream(20);el.srcObject=stream;el.muted=true;
          _remoteVideoStream=stream; drivingState='live';connState='connected';sessionid='isolated-canvas';
          window.paintTimer=setInterval(paintFixture,40);
          await el.play();
        }""")
        p.wait_for_function("document.querySelector('#video').videoWidth===160")
        p.wait_for_function('() => { visibleStageVideoStalled(); return ShowAgent.status().video.presented; }')

    def test_collapsed_hidden_and_ppt_do_not_trigger_stall(self):
        self.video(); p=self.page
        results=p.evaluate("""()=>{
          const v=document.querySelector('#video'), frame=document.querySelector('#videoFrame');
          const deck=document.querySelector('#stageDeckPage'), result=[];
          for(const mode of ['none','zero','css','deck']){
            frame.classList.remove('has-graphic','graphic-full'); v.style.width='';deck.hidden=true;
            resetStageFrameWatch();visibleStageVideoStalled();
            // Enter under the same previously live session, independent of wall clock.
            stageFrameWatch.observed=true;stageFrameWatch.at=performance.now()-12000;
            if(mode==='zero')v.style.setProperty('width','0','important');
            if(mode==='css')frame.classList.add('has-graphic','graphic-full');
            if(mode==='deck')deck.hidden=false;
            const reported=ShowAgent.status();
            result.push([mode, visibleStageVideoStalled(),reported.video.presented,
                       reported.conn,reported.video.width,Math.round(v.getBoundingClientRect().width)]);
          }
          return result;
        }""")
        self.assertEqual([r[:5] for r in results],[
            ['none',True,True,'connected',160], ['zero',False,False,'connected',160],
            ['css',False,False,'connected',160], ['deck',False,False,'connected',160]],results)
        self.assertEqual(results[1][5],0)

    def test_no_first_callback_is_not_a_frozen_frame(self):
        self.video()
        report=self.page.evaluate("""()=>{
          // loadeddata may already have made the transport live; no compositor callback
          // has yet corroborated the pixels on this newly selected surface.
          resetStageFrameWatch();visibleStageVideoStalled();
          stageFrameWatch.at=performance.now()-12000;
          return [visibleStageVideoStalled(),ShowAgent.status().video.presented]
        }""")
        self.assertEqual(report,[False,False])

    def test_placeholder_pause_end_never_report_presented(self):
        self.video();p=self.page
        p.evaluate('fixtureCanvas.width=2;fixtureCanvas.height=2;paintFixture()')
        p.wait_for_function('document.querySelector("#video").videoWidth===2')
        status=p.evaluate('ShowAgent.status()')
        self.assertEqual([status['conn'],status['video']['width'],status['video']['height'],status['video']['presented']],
                         ['connected',2,2,False])
        p.evaluate('fixtureCanvas.width=160;fixtureCanvas.height=90;paintFixture()')
        p.wait_for_function('ShowAgent.status().video.width===160&&ShowAgent.status().video.presented')
        p.evaluate('document.querySelector("#video").pause()')
        self.assertFalse(p.evaluate('ShowAgent.status().video.presented'))
        p.evaluate("""() => {clearInterval(paintTimer);
           document.querySelector('#video').srcObject.getVideoTracks()[0].stop();}""")
        self.assertFalse(p.evaluate('visibleStageVideoStalled()'))

    def test_geometry_cannot_grant_control_or_veto_explicit_prepare(self):
        p=self.page
        p.goto(self.base+'/console-next.html?rehearsal=1&remote=1')
        p.wait_for_function('typeof directorStageEntry==="function"')
        rows=p.evaluate("""()=>{
          const base={stage:{online:true,page:'index.html'},avatar:{desired:'disconnected',conn:'idle'}};
          const st={connected:true,writable:true,lastError:''};
          const row=(vp,extra={},c={})=>directorStageEntry({...st,...c},{...base,stage:{...base.stage,viewport:vp,...extra}}).prepare;
          return [row({width:0,height:720,visible:true}),row({width:0,height:0,visible:false}),
           row({width:640,height:0,visible:true}),row({}, {stale:true}),row({},{},{writable:false}),
           row({},{page:'viewer'}),row({},{online:false}),row({},{},{lastError:'lost'})]
        }""")
        self.assertEqual(rows,[True,True,True,False,False,False,False,False])

if __name__=='__main__':
    unittest.main()
