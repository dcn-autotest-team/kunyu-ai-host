"""Stage receiver: real Chromium canvas track, plus deterministic same-program retry adapter."""
import os
import re
import unittest
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("KUNYU_TEST_ROOT", Path(__file__).resolve().parents[1]))
HTML = (ROOT / "web/index.html").read_text()

def fn(name):
    return re.search(r"function " + name + r"\([^\n]*?\) \{[\s\S]*?\n\}", HTML)[0]

class StageFrame(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"), args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)

    def test_placeholder_then_real_frame_same_stream(self):
        p = self.page
        p.set_content('<video id="video" muted autoplay playsinline></video><section id="bigscreen" hidden></section>')
        p.add_script_tag(content="""
let pc = {}, connectSeq = 1, drivingState = 'opening', _frameGen = 0, _removeFirstFrameWatch, _remoteVideoStream, _sawRemoteFrame = false;
const markStageLive = () => {if (!window.accepted) window.accepted = video.videoWidth}, setStatusCopy = () => {}, pictureWaitCopy = () => '';
""" + "\n".join(fn(n) for n in ("clearFirstFrameWatch", "watchFirstVideoFrame", "activeStageVideo", "_bigscreenFrameReady")) + """
const canvas = document.createElement('canvas'); canvas.width = 2; canvas.height = 2;
const ctx = canvas.getContext('2d'); ctx.fillRect(0,0,2,2);
const stream = canvas.captureStream(30); video.srcObject=stream; watchFirstVideoFrame(pc,1,stream);
let i=0; setInterval(()=>{ctx.fillStyle=i++ % 2?'green':'blue'; ctx.fillRect(0,0,canvas.width,canvas.height)},33);
""")
        p.wait_for_function('video.currentTime > 0 && video.videoWidth === 2')
        placeholder = p.evaluate('[window.accepted||0,_bigscreenFrameReady(video)]')
        p.evaluate('canvas.width=160; canvas.height=90')
        p.wait_for_function('video.videoWidth===160 && _bigscreenFrameReady(video) && window.accepted')
        self.assertEqual([placeholder, p.evaluate("window.accepted")], [[0, False],160])

    def retry_harness(self):
        p = self.page
        p.add_script_tag(content="""
let connectSeq=0,pc=null,httpsStageRoute=null,stallReconnectPending=false,manualDisconnect=false,sessionid=null,dc=null,connectAbort=null,autoReconnectTimer=null;
let viewerInstance,viewerAudioOwner,appliedVoice,_answerAppliedAt,link,sessionCalls=0,errors=[],timers=new Map(),tid=0,attempts=[];
const canSwitchStageMedia=()=>true, clearFirstFrameTicket=()=>{}, storedStageSession=()=>"stale-storage", beginOpening=()=>{}, updateStatus=()=>{},setStatusCopy=()=>{},setSessionId=x=>{sessionid=x;},clearSubtitles=()=>{},failOpening=()=>{},showError=(msg)=>errors.push(msg),applyViewerAudio=()=>{},markStageLive=()=>{},stageViewerId=()=>'test-viewer';
window.ShowAgent={supportsMediaResume:true,mediaTicket:(viewer,sid,signal,strict)=>attempts.push([sid,strict])};
window.KunyuStageMedia={open(opt){link=opt; opt.ticket(); return {close(){}}}};
window.setTimeout=fn=>{timers.set(++tid,fn);return tid;};window.clearTimeout=id=>timers.delete(id);
const tick=()=>{const t=[...timers.values()];timers.clear();t.forEach(fn=>fn())};
""" + "\n".join(fn(n) for n in ("retryStageMedia","switchStageMedia")) + """
window.testVeto=(kind)=>{
 switchStageMedia(connectSeq,pc); link.onSession({sessionid:'same-programme'});
 link.onError('closed', kind!=='normal');
 if(kind==='manual') manualDisconnect=true;
 if(kind==='takeover') httpsStageRoute.standby=true;
 tick();
 if(kind==='changed'){link.onSession({sessionid:'different-programme'});}
 return {dialed:attempts.length,remaining:timers.size,sid:sessionid,error:errors.at(-1)};
};
window.testRecovery=()=>{
 switchStageMedia(0,null); link.onError("transient",true); tick();
 const cold=attempts.length;
 switchStageMedia(connectSeq,null); link.onSession({sessionid:"same-programme"});link.onError("transient",true);
 for(let n=0;n<4;n++){tick(); if(pc) link.onError("transient",true);}
 return {cold,retries:attempts.slice(2),remaining:timers.size};
}
""")
    def test_retry_only_acknowledged_programme_twice_until_first_frame(self):
        self.retry_harness()
        self.assertEqual(self.page.evaluate('testRecovery()'),{'cold':1,'retries':[['same-programme',True],['same-programme',True]],'remaining':0})

    def assert_veto(self, kind):
        self.retry_harness()
        r = self.page.evaluate("k=>testVeto(k)",kind)
        self.assertEqual((r["dialed"],r["remaining"],r["sid"]),(1,0,None))
    def test_manual_stop_after_transient(self): self.assert_veto("manual")
    def test_stage_lost_after_transient(self): self.assert_veto("takeover")
    def test_clean_close_does_not_reopen(self): self.assert_veto("normal")
    def test_changed_programme_is_not_displayed(self):
        self.retry_harness()
        r = self.page.evaluate("testVeto('changed')")
        self.assertEqual([r["dialed"],r["sid"],r["remaining"],r["error"]],[2,None,0,"节目已变更，已停止续接"])

if __name__ == "__main__":
    unittest.main()
