"""Real index/ShowAgent and a local canvas track. No remote service or PA.

Run also with KUNYU_STAGE_SURFACE_ENGINE=firefox to exercise native MediaStream counters.
"""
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
        engine = os.getenv('KUNYU_STAGE_SURFACE_ENGINE', 'chromium')
        if engine not in ('chromium', 'firefox'):
            raise ValueError('Expected chromium or firefox')
        cls.browser = getattr(pw, engine).launch(
            executable_path=os.getenv('KUNYU_TEST_' + engine.upper()),
            args=['--autoplay-policy=no-user-gesture-required'] if engine == 'chromium' else [])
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

    def test_current_compositor_count_when_quality_is_zero(self):
        self.video()
        p = self.page
        # Firefox can decode and display a MediaStream while reporting zero in
        # getVideoPlaybackQuality. Also reproduce it deterministically on Chromium.
        p.evaluate("""() => {
          const v=document.querySelector('#video');
          v.getVideoPlaybackQuality=()=>({totalVideoFrames:0,droppedVideoFrames:0});
        }""")
        p.wait_for_function('ShowAgent.status().video.frames > 0', timeout=1800)
        count = p.evaluate('ShowAgent.status().video.frames')
        p.wait_for_function('n=>ShowAgent.status().video.frames > n', arg=count, timeout=1800)
        # Stop only the sender. Neither status reads nor the clock may add frames.
        p.evaluate('clearInterval(paintTimer)')
        # In-flight frames may still be composited after clearInterval. Wait
        # until the last genuine callback is stale, then read within one task.
        p.wait_for_function('ShowAgent.status().video.last_frame_age_ms > 420', timeout=3000)
        stable = p.evaluate("""() => {
          const snap=ShowAgent.status().video;
          return snap.frames>0 && Array.from({length:20},()=>ShowAgent.status().video)
            .every(x=>x.frames===snap.frames && x.last_frame_age_ms>=snap.last_frame_age_ms);
        }""")
        self.assertTrue(stable)
        # A covered surface must retire the receipt even if the track remains live.
        retired = p.evaluate("""() => {
          const deck=document.getElementById('stageDeckPage');
          deck.hidden=false;
          const hidden=ShowAgent.status().video;
          deck.hidden=true;
          const restored=ShowAgent.status().video;
          return [hidden.frames,hidden.presented,restored.frames,restored.presented];
        }""")
        self.assertEqual(retired, [0, False, 0, False])

    def test_no_compositor_evidence_crosses_stream_or_session(self):
        self.video()
        p = self.page
        p.evaluate("""() => {
          const v=document.querySelector('#video');
          v.getVideoPlaybackQuality=()=>({totalVideoFrames:0,droppedVideoFrames:0});
        }""")
        p.wait_for_function('ShowAgent.status().video.frames > 0', timeout=1800)
        for change in ('session', 'receiver', 'track', 'stream'):
            with self.subTest(change=change):
                row = p.evaluate("""change => {
                  const v=document.querySelector('#video'), s=v.srcObject;
                  if(change==='session')sessionid='replacement';
                  if(change==='receiver')pc={};
                  if(change==='track'){
                    const track=s.getVideoTracks()[0];
                    s.removeTrack(track);s.addTrack(track.clone());
                  }
                  if(change==='stream') v.srcObject=_remoteVideoStream=new MediaStream(s.getVideoTracks());
                  const report=ShowAgent.status().video;
                  return [report.frames,report.presented,report.last_frame_age_ms];
                }""", change)
                self.assertEqual(row, [0, False, None])
                p.wait_for_function('ShowAgent.status().video.frames > 0', timeout=1800)

    def test_https_repeated_frames_do_not_prove_a_new_picture(self):
        self.video()
        p = self.page
        p.evaluate("""() => {
          const v=document.querySelector('#video');
          v.getVideoPlaybackQuality=()=>({totalVideoFrames:0,droppedVideoFrames:0});
          window.sourceCount=43;
          pc={transport:'https',sourceFrames:()=>sourceCount};
          visibleStageVideoStalled();
        }""")
        # Keep the outer captureStream advancing with a frozen upstream decoder.
        p.wait_for_function('stageFrameWatch?.source===43', timeout=1800)
        p.wait_for_timeout(160)
        self.assertFalse(p.evaluate('ShowAgent.status().video.presented'))
        p.evaluate('sourceCount++')
        p.wait_for_function('ShowAgent.status().video.frames > 0', timeout=1800)
        p.wait_for_function('ShowAgent.status().video.last_frame_age_ms > 250', timeout=1800)
        # A session change cannot let the frozen baseline prove presentation.
        p.evaluate("sessionid='new-https'; ShowAgent.status()")
        p.wait_for_function('stageFrameWatch?.source===44', timeout=1800)
        self.assertFalse(p.evaluate('ShowAgent.status().video.presented'))
        p.evaluate('sourceCount++')
        p.wait_for_function('ShowAgent.status().video.presented', timeout=1800)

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

    def test_return_from_ppt_arms_one_observer_before_output_receipt(self):
        self.video()
        p=self.page
        # Emulate the normal watchdog tick with a deck covering the host. Return
        # before its next 2 s tick: output_applied has a shorter 1.8 s deadline.
        result=p.evaluate("""()=>{
          const deck=document.getElementById('stageDeckPage');
          deck.hidden=false;
          visibleStageVideoStalled();
          const covered=ShowAgent.status().video.presented;
          const cleared=stageFrameWatch===null;
          deck.hidden=true;
          const first=ShowAgent.status().video.presented;
          const pending=stageFrameWatch, token=pending?.callback;
          const next=ShowAgent.status().video.presented;
          return [covered,cleared,first,next,token!=null,pending===stageFrameWatch&&token===stageFrameWatch?.callback];
        }""")
        self.assertEqual(result,[False,True,False,False,True,True])
        p.wait_for_function('ShowAgent.status().video.presented',timeout=1800)
        self.assertTrue(p.evaluate("""()=>activeStageVideo().srcObject===_remoteVideoStream &&
          sessionid==='isolated-canvas' && stagePresentedFrameAgeMs()!==null"""))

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

    def apply_show_scene(self, scene):
        p = self.page
        snapshot = {'code': 0, 'data': {'revision': self.revision,
                                      'program': {'scene': scene, 'data': {}}}}
        self.revision += 1
        p.route('**/api/show/state', lambda route: route.fulfill(json=snapshot))
        try:
            p.evaluate('ShowAgent.syncNow()')
            p.wait_for_function('s=>document.body.dataset.showScene===s', arg=scene)
        finally:
            p.unroute('**/api/show/state')

    def test_safety_overlays_are_not_lost_avatar_video(self):
        self.video()
        self.revision = 100
        rows = {}
        for scene, overlay in [('holding','guestStandby'), ('emergency_line','guestStandby'),
                               ('blackout','showBlackout'), ('qa_card','showQaCard'),
                               ('lower_third','showLowerThird'), ('avatar_live',None)]:
            self.apply_show_scene(scene)
            rows[scene] = self.page.evaluate("""id=>{
              const v=document.querySelector('#video');
              const top=document.elementFromPoint(innerWidth/2, innerHeight/2);
              const el=id && document.getElementById(id);
              // Simulate compositor callbacks being throttled by an opaque overlay.
              // Do not change the receiver or playback state.
              resetStageFrameWatch(); visibleStageVideoStalled();
              if(stageFrameWatch){stageFrameWatch.observed=true;stageFrameWatch.at=performance.now()-12000;}
              return {top:!!(el && el.contains(top)), stalled:visibleStageVideoStalled(),
                      eligible:stageSurfaceCanPresent(v), conn:ShowAgent.status().conn};
            }""", overlay)
        for scene in ('holding','emergency_line','blackout','qa_card'):
            self.assertEqual(rows[scene],{'top':True,'eligible':False,'stalled':False,'conn':'connected'},rows)
        for scene in ('lower_third','avatar_live'):
            self.assertTrue(rows[scene]['eligible'] and rows[scene]['stalled'], rows)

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

    def projection(self, legacy=False):
        self.video()
        p=self.page
        return p.evaluate("""legacy => {
          const main=document.querySelector('#video'), bs=document.querySelector('#bigscreenVideo');
          document.querySelector('#bigscreen').hidden=false;
          if (legacy) bs.requestVideoFrameCallback=undefined;
          else {
            const native=bs.requestVideoFrameCallback.bind(bs);
            bs.requestVideoFrameCallback=cb => {window.lastProjectionCallback=cb;return native(cb);};
          }
          bs.srcObject=null;bs.load();syncBigscreenVideo();
          return [main.videoWidth,bs.videoWidth,document.querySelector('#bigscreenEmpty').style.display];
        }""",legacy)

    def test_projection_waits_for_its_own_frame_and_covers_paused_target(self):
        self.assertEqual(self.projection(), [160,0,'flex'])
        p=self.page
        p.wait_for_function("bigscreenVideo.videoWidth===160 && bigscreenEmpty.style.display==='none'")
        p.evaluate('bigscreenVideo.pause()')
        p.wait_for_function("bigscreenEmpty.style.display==='flex' && video.paused===false")
        p.evaluate('bigscreenVideo.play()')
        p.wait_for_function("bigscreenVideo.videoWidth===160 && bigscreenEmpty.style.display==='none'")

    def test_projection_stop_fences_late_frame_without_restarting(self):
        self.assertEqual(self.projection(), [160,0,'flex'])
        p=self.page
        result=p.evaluate("""() => {
          const stale=window.lastProjectionCallback;const sid=connectSeq;
          stop();if(stale)stale(performance.now(),{width:160,height:90});
          return [typeof stale, connectSeq>sid,manualDisconnect, bigscreenVideo.srcObject===null,
                  bigscreenEmpty.style.display,document.querySelector('#bigscreen').classList.contains('is-standby')];
        }""")
        self.assertEqual(result,['function',True,True,True,'flex',True])

    def test_projection_without_frame_callback_waits_for_target_progress(self):
        self.assertEqual(self.projection(True), [160,0,'flex'])
        self.page.wait_for_function("bigscreenVideo.currentTime>0 && bigscreenEmpty.style.display==='none'")

if __name__=='__main__':
    unittest.main()
