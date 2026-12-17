"""The host may restore a quiet picture, never restart or claim a meeting after loss.
Real buttons + muted decoded video + mocked network. No actual AV device is requested.
"""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit
from .test_host_video_path import HOST, PEER, sync_playwright
from .test_kunyu_path_proxy import load_proxy


@unittest.skipUnless(sync_playwright, 'requires Playwright')
class TestHostPictureRecovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        engine = pw.firefox if os.getenv('KUNYU_TEST_FIREFOX') else pw.chromium
        exe = os.getenv("KUNYU_TEST_" + engine.name.upper()) or engine.executable_path
        if not Path(exe).is_file():
            raise unittest.SkipTest("requires " + engine.name)
        cls.browser = engine.launch(executable_path=exe)
        cls.addClassCleanup(cls.browser.close)
        cls.proxy = load_proxy()

    def setUp(self):
        self.ctx = self.browser.new_context(
            viewport={"width": 390, "height": 750}, has_touch=True,
            is_mobile=self.browser.browser_type.name == "chromium", service_workers="block")
        self.addCleanup(self.ctx.close)
        self.ctx.route("**/*", self.route)
        self.ctx.add_init_script(PEER + """
            window.captures=0;
            for (const method of ['getUserMedia','getDisplayMedia']) {
                navigator.mediaDevices[method]=async () => {captures++;throw Error(method)};
            }
            const answer=RTCPeerConnection.prototype.setRemoteDescription;
            RTCPeerConnection.prototype.setRemoteDescription=async function(d){
                await answer.call(this,d);
                if (window.withholdFrame) { window.withholdFrame=false; return; }
                // A viewer response may contain audio even if we requested only a quiet picture.
                const e=new Event('track'); e.track={kind:'audio'};e.streams=[new MediaStream()];
                this.dispatchEvent(e);
                const c=document.createElement('canvas');c.width=320;c.height=180;
                const ctx=c.getContext('2d');
                video.srcObject.addTrack(c.captureStream(20).getVideoTracks()[0]);
                video.play().catch(()=>{});
                let n=0;
                function paint(){
                    ctx.fillStyle='rgb('+((n++*10)%255)+',10,90)';
                    ctx.fillRect(0,0,c.width,c.height);
                    if(n<60)requestAnimationFrame(paint);
                }
                paint();
            };
        """)
        self.posts, self.offers, self.errors, self.checks = [], [], [], []
        self.sid, self.meeting = "old-pgm", "run-1"
        self.outage = self.ended = self.reject = self.wrong_answer = self.switch_after = False
        self.owner = self.attach()
        self.owner.locator('#btnTakeover').tap()
        self.owner.wait_for_function("!spectatorTab && !pendingRebind && wasAttachedToMeeting() && lastStatusData.sessionid === sessionid")
        self.assertEqual(self.posts, ['/kunyu/offer', '/kunyu/api/host/rebind'])
        self.clear_calls()

    def clear_calls(self):
        self.posts.clear()
        self.offers.clear()
        self.checks.clear()

    def attach(self):
        page = self.ctx.new_page()
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.set_default_timeout(5000)
        page.goto("https://host.invalid/kunyu/host.html")
        page.wait_for_function("booted && liveMeeting && !statusUnavailable")
        page.locator('#btnConnect').tap()
        page.wait_for_function("stagePhase === 'live' && spectatorTab && !connecting")
        return page

    def route(self, rt):
        req = rt.request
        path = urlsplit(req.url).path
        if req.method == "POST":
            self.posts.append(path)
        if path == '/kunyu/offer':
            body = req.post_data_json
            self.offers.append(body)
            if body['role'] == 'viewer' and self.switch_after:
                self.sid = "reassigned"
            return rt.fulfill(json={"code": 0, "sdp": "", "audio_owner": True,
                                    "sessionid": "foreign" if self.wrong_answer else "pgm-1"})
        if path == '/kunyu/api/host/rebind':
            self.sid = req.post_data_json['sessionid']
        if path == '/kunyu/api/host/status' and self.outage:
            return rt.fulfill(status=503, json={'code': 1})
        state = "closed" if self.ended else "discussing"
        if path == '/kunyu/api/meeting/state':
            self.checks.append(urlsplit(req.url).query)
            if self.reject:
                return rt.fulfill(status=403, json={"code": 1})
            return rt.fulfill(json={'code': 0, 'data': {
                'instance_id': self.meeting,
                'meeting': {'instance_id': self.meeting, 'state': 'closed' if self.ended else 'live',
                            'program_session_id': self.sid},
                'runner': {'sessionid': self.sid, 'meeting_id': self.meeting, 'brain_state': state}}})
        if path.startswith('/kunyu/api/'):
            return rt.fulfill(json={'code': 0, 'data': {
                'sessionid': self.sid, 'meeting_id': self.meeting, 'running': not self.ended,
                'capture': 'none', 'brain': {'sessionid': self.sid, 'meeting_id': self.meeting,
                    'state': state, 'agenda': [], 'current': 0, 'transcript': [], 'host_log': []}}})
        file = (HOST.parent / path.removeprefix('/kunyu/')).resolve()
        if HOST.parent not in file.parents or not file.is_file():
            return rt.fulfill(status=404, body='')
        mime = {'.html': 'text/html', '.css': 'text/css', '.js': 'application/javascript'}.get(file.suffix)
        if not mime:
            return rt.fulfill(path=str(file))
        raw = self.proxy.rewrite_text(file.read_bytes(), '/kunyu', mime, 'https://host.invalid/kunyu')
        return rt.fulfill(body=raw, content_type=mime + '; charset=utf-8')

    def drop(self, page=None):
        page = page or self.owner
        page.evaluate("""() => {
            window.oldPeer = pc;
            pc.connectionState='failed';pc.dispatchEvent(new Event('connectionstatechange'));
        }""")
        page.wait_for_function("stagePhase==='error'")

    def check_silent(self):
        self.assertEqual(self.posts, ["/kunyu/offer"])
        self.assertEqual(self.offers[0], {"role": "viewer", "meeting": "run-1",
                                          "type": "offer", "sdp": "fixture"})
        self.assertTrue(self.owner.evaluate("""!captures && !audio.srcObject && audio.muted
            && spectatorTab && !sessionid && !pendingRebind && btnTakeover.disabled
            && btnStop.style.display === 'none' && btnInterrupt.style.display === 'none'"""))
        self.assertEqual(self.errors, [])

    def check_skipped(self, page=None):
        page = page or self.owner
        page.wait_for_timeout(1850)
        self.assertEqual(self.posts, [])
        self.assertEqual(page.evaluate("captures"), 0)
        self.assertNotIn("正在", page.locator("#videoStatusSub").text_content())
        self.assertEqual(self.errors, [])

    def test_one_quiet_resume_then_no_second_automatic_attempt(self):
        self.drop()
        self.owner.wait_for_timeout(2200)
        self.assertEqual(len(self.offers), 1, self.owner.locator("#videoStatusSub").text_content())
        self.owner.wait_for_function("stagePhase==='live' && video.videoWidth===320 && video.muted")
        self.assertEqual(self.checks, ['instance_id=run-1'] * 2)
        self.assertTrue(self.owner.locator('#btnConnect').is_hidden())
        self.assertTrue(self.owner.locator('#btnDisconnect').is_visible())
        self.assertIn('静音画面', self.owner.locator('#startHint').text_content())
        self.check_silent()
        self.drop()
        self.owner.wait_for_timeout(1850)
        self.check_silent()

    def test_observer_never_resumes(self):
        tab = self.attach()
        self.clear_calls()
        self.drop(tab)
        self.check_skipped(tab)
        self.assertEqual(self.checks, [])
        self.assertTrue(self.owner.evaluate("stagePhase==='live' && !spectatorTab"))

    def test_already_released(self):
        self.owner.evaluate("clearAttached()")
        self.drop()
        self.check_skipped()
        self.assertEqual(self.checks, [])

    def test_release_during_delay(self):
        self.drop()
        self.owner.evaluate("clearAttached()")
        self.check_skipped()
        self.assertEqual(self.checks, [])

    def test_new_session_during_delay(self):
        self.drop()
        self.sid = 'another-programme'
        self.owner.evaluate('refreshStatus()')
        self.check_skipped()

    def test_closed_during_delay(self):
        self.drop()
        self.ended = True
        self.owner.evaluate("refreshStatus()")
        self.check_skipped()

    def test_unknown_status_during_delay(self):
        self.drop()
        self.outage = True
        self.owner.evaluate("refreshStatus()")
        self.check_skipped()

    def test_refused_state_does_not_fall_back_to_host_offer(self):
        self.reject = True
        self.drop()
        self.check_skipped()
        self.assertEqual(self.checks, ["instance_id=run-1"])

    def test_manual_retry_wins_and_old_events_do_nothing(self):
        self.drop()
        self.owner.locator("#videoStatusRetry").tap()
        self.owner.wait_for_function("stagePhase==='live' && !connecting")
        self.owner.evaluate("""() => {
            oldPeer.dispatchEvent(new Event('connectionstatechange'));
            const e=new Event('track'); e.track={kind:'audio'};e.streams=[new MediaStream()];oldPeer.dispatchEvent(e);
        }""")
        self.owner.wait_for_timeout(1850)
        self.check_silent()
        self.assertTrue(self.owner.evaluate("stagePhase==='live' && pc !== oldPeer"))

    def test_wrong_reply_is_not_displayed(self):
        self.wrong_answer = True
        self.drop()
        self.owner.locator("#videoStatusRetry").tap()
        self.owner.wait_for_function("stagePhase==='error' && !connecting")
        self.check_silent()
        self.assertTrue(self.owner.evaluate("!pc && !video.srcObject"))

    def test_switched_while_waiting_for_answer(self):
        self.switch_after = True
        self.drop()
        self.owner.locator("#videoStatusRetry").tap()
        self.owner.wait_for_function("stagePhase==='error' && !connecting")
        self.check_silent()
        self.assertTrue(self.owner.evaluate("!pc && !video.srcObject"))

    def test_marker_lost_without_explicit_ui_signal(self):
        self.drop()
        self.owner.evaluate("sessionStorage.removeItem('kunyu_host_attached_v1')")
        self.check_skipped()
        self.assertEqual(self.checks, [])

    def test_different_meeting_same_programme(self):
        self.drop()
        self.meeting = 'run-2'
        self.owner.evaluate('refreshStatus()')
        self.check_skipped()
        self.assertEqual(self.checks, [])

    def test_explicit_release_beats_late_answer(self):
        self.owner.evaluate("""() => {
            const original=window.fetch;
            window.fetch=async (...args)=>{
                const response=await original(...args);
                if(String(args[0]).endsWith('/offer')) {
                    await new Promise(resolve=>window.releaseOffer=resolve);
                }
                return response;
            };
        }""")
        self.drop()
        self.owner.locator("#videoStatusRetry").tap()
        self.owner.wait_for_function("!!window.releaseOffer")
        self.owner.evaluate("clearAttached(); releaseOffer()")
        self.owner.wait_for_timeout(1750)
        self.check_silent()
        self.assertTrue(self.owner.evaluate("stagePhase==='error' && !connecting && !pc && !video.srcObject"))
        self.assertEqual(self.checks, ['instance_id=run-1'])

    def test_unconfirmed_host_role_is_insufficient(self):
        self.owner.evaluate("sessionStorage.removeItem('kunyu_stage_sid_v1')")
        self.drop()
        self.check_skipped()
        self.assertEqual(self.checks, [])

    def test_cancel_while_recovering_preserves_existing_capture(self):
        self.owner.evaluate("""() => {
            const original=window.fetch;
            window.stops=0;window.stopBrowserCapture=()=>{stops++};
            window.fetch=async (...args)=>{
                const response=await original(...args);
                if(String(args[0]).endsWith('/offer')) {
                    await new Promise(resolve=>window.releaseOffer=resolve);
                }
                return response;
            };
        }""")
        self.drop()
        self.owner.locator("#videoStatusRetry").tap()
        self.owner.wait_for_function("!!window.releaseOffer")
        self.owner.locator("#btnDisconnect").tap()
        self.owner.evaluate("releaseOffer()")
        self.owner.wait_for_timeout(1750)
        self.check_silent()
        self.assertTrue(self.owner.evaluate("stagePhase==='idle' && !connecting && !pc && !video.srcObject && !stops"))

    def test_no_frame_manual_retry_never_becomes_host(self):
        self.owner.evaluate("window.withholdFrame=true")
        self.drop()
        self.owner.locator("#videoStatusRetry").tap()
        self.owner.wait_for_function("stagePhase==='opening' && !connecting && videoTrackSeen")
        self.owner.evaluate("openingStartedAt = mediaAnswerAt = performance.now() - 26000; tickOpening()")
        self.owner.wait_for_function("stagePhase==='delayed'")
        self.check_silent()
        self.owner.locator("#videoStatusRetry").tap()
        self.owner.wait_for_function("stagePhase==='live' && !connecting")
        self.assertEqual(self.offers, [{'type':'offer','sdp':'fixture','role':'viewer','meeting':'run-1'}] * 2)
        self.assertEqual(self.posts, ["/kunyu/offer"] * 2)
        self.assertTrue(self.owner.evaluate("spectatorTab && !sessionid && !captures && audio.muted && !audio.srcObject"))
        self.assertEqual(self.errors, [])

    def test_no_server_instance_evidence_means_no_offer(self):
        self.owner.route("**/api/meeting/state?*", lambda rt: rt.fulfill(json={'code':0,'data':{}}))
        self.drop()
        self.check_skipped()

    def test_stopping_owner_never_schedules(self):
        self.owner.evaluate("stopping=true")
        self.drop()
        self.check_skipped()
        self.assertEqual(self.checks, [])
