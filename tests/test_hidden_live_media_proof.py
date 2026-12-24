"""Background meeting proof when a minimized browser freezes video decode counters.

A real hidden/minimized Chrome tab can keep the RTC link, live video track,
video element and audio clock healthy while totalVideoFrames/decoder counters
stop. Live meetings must still pass the background proof; pre-meeting strict
receiver proof is unchanged.
"""
from pathlib import Path
import unittest

WEB = Path(__file__).resolve().parent.parent / "web"


class HiddenLiveMediaProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest("playwright not installed") from exc
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(headless=True)
        cls.page = cls.browser.new_page()
        cls.page.set_content("<html><body></body></html>")
        cls.page.add_script_tag(path=str(WEB / "assets/js/director-audience-opening.js"))

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()

    def read(self, *, running=True, paused=False, frames=144, frozen_clock=False,
             muted=False, status_session='sid-1'):
        return self.page.evaluate("""async ({running,paused,frames,frozen_clock,muted,status_session}) => {
          const href='https://example.test/index.html?show_control=1&rundown_id=plan-1';
          const targetUrl=new URL(href);
          const t0=performance.now();
          const audioTrack={readyState:'live',enabled:true,muted:false};
          const videoTrack={readyState:'live',enabled:true};
          const audio={paused,ended:false,muted,volume:1,readyState:4,
            get currentTime(){return frozen_clock?10:10+(paused?0:(performance.now()-t0)/1000)},
            srcObject:{getAudioTracks:()=>[audioTrack]}};
          const video={paused:false,ended:false,readyState:4,videoWidth:1920,videoHeight:1080,
            srcObject:{getVideoTracks:()=>[videoTrack]}};
          const doc={hidden:true,getElementById:id=>id==='audio'?audio:id==='video'?video:null};
          const win={closed:false,location:{href},document:doc,
            ShowAgent:{status:()=>({page:'index.html',role:'stage',viewer:false,accepted:true,transport:'ws',
              viewport:{visible:false,width:2048,height:695},applied_revision:7,conn:'connected',sessionid:status_session,
              video:{width:1920,height:1080,frames,dropped:53,last_frame_age_ms:51,ready_state:4,paused:false,presented:false,stalled:false},
              opening_background:null,server_muted:false,output_local_muted:false,muted:false})},
            __kunyuViewerAudio:{avatarOwnerMuted:false,owner:true,override:false,localMuted:false,serverMuted:false,silent:false}};
          const target={win,target:targetUrl,plan:'plan-1',clock:null};
          const state={revision:7,meeting:{running,instance_id:'inst'},
            avatar:{desired:'connected',conn:'connected',sessionid:'sid-1',stalled:false,
              video:{frames,width:1920,height:1080,last_frame_age_ms:51}},
            audio:{muted:false},stage:{online:true,applied_revision:7,viewport:{visible:false,width:2048,height:695}},
            graphic:{program:null}};
          const first=KunyuAudienceOpening.read(target,state);
          await new Promise(r=>setTimeout(r,220));
          const second=KunyuAudienceOpening.read(target,state);
          return {first,second};
        }""", {"running": running, "paused": paused, "frames": frames,
                 "frozen_clock": frozen_clock, "muted": muted,
                 "status_session": status_session})

    def test_hidden_live_meeting_accepts_audio_clock_when_frames_frozen(self):
        result = self.read(running=True)
        self.assertTrue(result["first"].get("ok"), result)
        self.assertTrue(result["second"].get("ok"), result)
        self.assertTrue(result["second"].get("background"))
        self.assertEqual(result["second"].get("receiver"), "")

    def test_hidden_live_meeting_accepts_frozen_audio_clock_and_network_dependent_timers(self):
        result = self.read(running=True, frozen_clock=True)
        self.assertTrue(result["first"].get("ok"), result)
        self.assertTrue(result["second"].get("ok"), result)
        self.assertTrue(result["second"].get("background"))
        self.assertEqual(result["second"].get("receiver"), "")

    def test_hidden_live_meeting_still_rejects_paused_audio(self):
        result = self.read(running=True, paused=True)
        self.assertFalse(result["second"].get("ok"), result)
        self.assertIn("声音尚未播放", result["second"].get("reason", ""))

    def test_hidden_live_meeting_rejects_muted_audio_and_session_mismatch(self):
        muted = self.read(running=True, muted=True)
        self.assertFalse(muted["first"].get("ok"), muted)
        self.assertIn("声音尚未播放", muted["first"].get("reason", ""))
        mismatch = self.read(running=True, status_session="sid-other")
        self.assertFalse(mismatch["first"].get("ok"), mismatch)
        self.assertIn("别的节目会话", mismatch["first"].get("reason", ""))

    def test_pre_meeting_frozen_frames_still_require_receiver_proof(self):
        result = self.read(running=False)
        self.assertFalse(result["second"].get("ok"), result)
        self.assertIn("正在核对观众大屏", result["second"].get("reason", ""))


if __name__ == "__main__":
    unittest.main()
