"""Rendered regression for the real index.html; fake media/control/backend, no live meeting."""
import io
import json
import mimetypes
import os
from pathlib import Path
import unittest
from urllib.parse import urlparse

from PIL import Image
from playwright.sync_api import sync_playwright

WEB = Path(os.getenv("KUNYU_TEST_WEB", Path(__file__).resolve().parents[1] / "web"))
COVER = "/api/stage/covers/file/" + "a" * 32 + ".webp"
CUSTOM = (28, 176, 214)

class AudienceStandby(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=os.getenv("KUNYU_CHROMIUM") or None)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.custom = True
        self.posts = []
        self.ctx = self.browser.new_context(viewport={"width": 1366, "height": 768}, reduced_motion="reduce")
        self.page = self.ctx.new_page()
        self.page.add_init_script("""
            window.roleTest = {display:false, rights:false, meeting:'idle', instance:''};
            window.RTCPeerConnection = class extends EventTarget {
                constructor(){super(); this.iceGatheringState='complete'; this.signalingState='stable';}
                addTransceiver(){} createDataChannel(){return new EventTarget()}
                async createOffer(){return {sdp:'v=0',type:'offer'}}
                async setLocalDescription(o){this.localDescription=o}
                close(){this.signalingState='closed'}
            };
            window.KUNYU_ICE_SERVERS=[];
        """)
        self.page.route("**/*", self.route)
        self.page.set_default_timeout(6000)

    def tearDown(self):
        self.ctx.close()

    def route(self, route):
        req = route.request
        path = urlparse(req.url).path
        if req.method == "POST":
            self.posts.append((path, req.post_data_json))
        if path == "/assets/js/show-agent.js":
            return route.fulfill(content_type="application/javascript", body="""
                window.ShowAgent = {
                    isDisplay:()=>roleTest.display,mediaAvailable:()=>roleTest.rights,
                    meetingState:()=>roleTest.meeting,meetingInstance:()=>roleTest.instance
                };
            """)
        if path == "/api/stage/covers":
            slides = [{"url": COVER}] if self.custom else []
            return route.fulfill(json={"data": {"slides": slides}})
        if path == COVER:
            out = io.BytesIO()
            Image.new("RGB", (128, 72), CUSTOM).save(out, format="PNG")
            return route.fulfill(content_type="image/png", body=out.getvalue())
        if path == "/api/rtc/stage-resume":
            return route.fulfill(status=409, json={"code":1, "msg":"old programme ended"})
        if path == "/offer":
            return route.fulfill(status=403, json={"code":1, "msg":"deny the synthetic offer"})
        if path.startswith("/api/"):
            return route.fulfill(json={"data":{}})
        p = WEB / path.lstrip("/")
        if p.is_file():
            return route.fulfill(path=p, content_type=mimetypes.guess_type(path)[0] or "application/octet-stream")
        return route.fulfill(status=404, body="")

    def open(self):
        self.page.goto("http://kunyu.fixture/index.html?show_control=1")
        self.page.wait_for_function("!!window.ShowAgent && typeof stageCoverUrl === 'function'")

    def pixel(self, selector):
        stage = self.page.locator(selector)
        img = Image.open(io.BytesIO(stage.screenshot())).convert("RGB")
        return img.getpixel((img.width//2,img.height//2))

    def cyan(self, selector):
        r,g,b = self.pixel(selector)
        self.assertTrue(b>130 and g>110 and r<70, f"{selector}: {(r,g,b)}")

    def test_rejected_resume_demoted_uses_configured_art_in_both_views(self):
        self.open()
        self.page.evaluate("start('retired-instance')")
        self.page.wait_for_function("connState==='idle' && !pc && !connectAbort")
        self.assertFalse(self.page.locator("#videoStatusRetry").is_visible())
        self.cyan("#videoFrame")
        self.page.get_by_role("button", name="进入大屏模式", exact=True).click()
        self.cyan(".bigscreen-video-wrap")
        self.assertFalse(self.page.locator("#bigscreenEmpty .be-label").is_visible())
        self.page.wait_for_timeout(1200)
        self.assertEqual([p for p,_ in self.posts], ["/api/rtc/stage-resume"])

    def test_subscription_failure_returns_to_selected_art_not_opening_overlay(self):
        self.open()
        self.page.evaluate("""async () => {
            Object.assign(roleTest,{display:true,meeting:'live',instance:'m1'});
            await startDisplayMedia();
        }""")
        self.assertEqual(self.page.evaluate("window.__kunyuDisplayStop.reason"),"display-offer-failed")
        self.assertFalse(self.page.locator("#videoStatus").is_visible())
        self.assertEqual(self.page.evaluate("drivingState"),"idle")
        self.cyan("#videoFrame")
        self.assertEqual([(p, data['role']) for p,data in self.posts], [("/offer","display")])

    def test_closed_meeting_with_rights_does_not_restart(self):
        self.open()
        self.page.evaluate("""() => {
            Object.assign(roleTest,{rights:true,meeting:'closed'});
            start('retired-instance');
        }""")
        self.page.wait_for_function("connState==='idle' && !pc && !connectAbort")
        self.page.wait_for_timeout(1350)
        self.cyan("#videoFrame")
        self.assertEqual([p for p,_ in self.posts], ["/api/rtc/stage-resume"])

    def test_active_hold_and_blackout_remain_foreground_at_role_change(self):
        self.open()
        self.page.evaluate("""() => {
            roleTest.display=true; roleTest.meeting='closed';
            document.getElementById('guestStandby').hidden=false;
            window.dispatchEvent(new Event('kunyu-stage-media-standby'));
        }""")
        for layer in ("guestStandby","showBlackout"):
            self.page.evaluate("(id) => {document.getElementById('guestStandby').hidden=id!=='guestStandby';document.getElementById(id).hidden=false}",layer)
            self.assertTrue(self.page.evaluate("(id)=>!!document.elementFromPoint(innerWidth/2,innerHeight/2)?.closest('#'+id)",layer))
        self.assertEqual(self.posts,[])

    def test_finished_receiver_clears_stale_stream_on_both_surfaces(self):
        self.open()
        self.page.evaluate("""async () => {
            const canvas=document.createElement('canvas');
            canvas.width=160; canvas.height=90;
            const ctx=canvas.getContext('2d'); ctx.fillStyle='#d23449'; ctx.fillRect(0,0,160,90);
            window.oldStream=canvas.captureStream(10);
            const video=document.getElementById('video');
            video.srcObject=oldStream; video.muted=true; await video.play();
            syncBigscreenVideo();
            Object.assign(roleTest,{display:true, meeting:'closed'});
            window.dispatchEvent(new Event('kunyu-stage-media-standby'));
        }""")
        self.assertTrue(self.page.evaluate("['video','bigscreenVideo'].every(id=>!document.getElementById(id).srcObject)"))
        # Detaching a retired element does not close unrelated media resources.
        self.assertEqual(self.page.evaluate("oldStream.getTracks()[0].readyState"),"live")
        self.cyan("#videoFrame")

    def test_unconfigured_falls_back_to_actual_builtin_image(self):
        self.custom = False
        self.open()
        self.page.evaluate("""() => {roleTest.display=true;roleTest.meeting='ended';
            window.dispatchEvent(new Event('kunyu-stage-media-standby'))}""")
        self.page.wait_for_function("""() => getComputedStyle(document.querySelector('#videoEmpty .is-active')).backgroundImage.includes('cover-1.webp')""")
        self.page.evaluate("""async () => { const a = new Image(); a.src='assets/templates/stage-covers/cover-1.webp'; await a.decode(); }""")
        actual = self.pixel("#videoFrame")
        with Image.open(WEB / "assets/templates/stage-covers/cover-1.webp") as im:
            expect = im.convert("RGB").getpixel((im.width//2,im.height//2))
        self.assertLess(max(abs(x-y) for x,y in zip(actual,expect)),36,(actual,expect))
        self.assertFalse(self.page.evaluate("!!stageCover.timer"))
        self.assertEqual(self.posts,[])

    def test_real_operator_fault_still_has_retry(self):
        self.open()
        self.page.evaluate("() => {roleTest.rights=true; start()}")
        self.page.wait_for_function("drivingState==='error'")
        self.assertTrue(self.page.locator("#videoStatusRetry").is_visible())
        self.assertEqual(self.page.locator("#videoStatusTitle").inner_text(),"画面没有打开")

if __name__ == "__main__":
    unittest.main()

