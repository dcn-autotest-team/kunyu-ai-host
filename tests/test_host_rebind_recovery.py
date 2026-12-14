"""A visible WebRTC picture is not confirmation that this tab controls a meeting."""
from pathlib import Path
import mimetypes
import os
import unittest
from urllib.parse import urlsplit

from tests.test_host_webrtc_client import INIT_SCRIPT
try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"
VIEWER, OTHER = "new-viewer-sid", "old-meeting-sid"
# Reuse the signaling fake, not its fetch fake. A real canvas video track
# drives host.html's first-picture event; only the backend/peer are synthetic.
STAGE = "(() => { const nativeFetch=window.fetch;\n" + INIT_SCRIPT + """
window.fetch=nativeFetch;
const proto=window.RTCPeerConnection.prototype, applyAnswer=proto.setRemoteDescription;
proto.setRemoteDescription=async function(desc) {
  await applyAnswer.call(this, desc);
  const canvas=document.createElement('canvas'); canvas.width=48; canvas.height=32;
  const ctx=canvas.getContext('2d'), stream=canvas.captureStream(15);
  setInterval(()=>{ctx.fillStyle='rgb('+(Date.now()%240)+',120,0)';ctx.fillRect(0,0,48,32)},65);
  const e=new Event('track'); e.track=stream.getVideoTracks()[0]; e.streams=[stream]; this.dispatchEvent(e);
};
})()"""


@unittest.skipIf(sync_playwright is None, "Playwright required for browser checks")
class HostRebindRecoveryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        options = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        cls.browser = pw.chromium.launch(**options)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(4000)
        self.sid, self.rebind, self.outage, self.running = OTHER, "500", False, True
        self.posts = []
        self.starts = 0
        self.page.route("**/*", self.route)
        self.page.add_init_script(STAGE)
        self.page.on("dialog", lambda d: d.dismiss())

    def status(self):
        brain = {"state": "discussing" if self.running else "closed", "sessionid": self.sid,
                 "meeting_id": "synthetic", "agenda": [{"title": "QA", "minutes": 5}],
                 "current": 0, "transcript": [], "host_log": [], "speaking": False}
        return {"running": self.running, "capture": "app", "source_frames": 12,
                "sessionid": self.sid, "brain": brain}

    def route(self, route):
        url = urlsplit(route.request.url)
        if url.hostname != "127.0.0.1":
            return route.abort()
        if url.path == "/offer":
            return route.fulfill(json={"type": "answer", "sdp": "v=0 fake answer", "sessionid": VIEWER})
        if url.path == "/api/host/status":
            if self.outage:
                return route.fulfill(status=503, json={"code": "internal", "message": "fixture offline"})
            return route.fulfill(json={"code": 0, "data": self.status()})
        if url.path == "/api/host/start":
            self.starts += 1
            return route.fulfill(status=500, json={"code": "internal", "message": "unexpected start"})
        if url.path == "/api/host/rebind":
            self.posts.append(route.request.post_data_json["sessionid"])
            if self.rebind == "500":
                return route.fulfill(status=500, json={"code": "internal", "message": "fixture failure"})
            if self.rebind == "ok":
                self.sid = VIEWER
            return route.fulfill(json={"code": 0, "data": self.status()})
        path = (WEB / url.path.lstrip("/")).resolve()
        if WEB in path.parents and path.is_file():
            return route.fulfill(body=path.read_bytes(), content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        return route.fulfill(json={"code": 0, "data": {}})

    def open_stage(self, attached):
        if attached:
            self.page.add_init_script("sessionStorage.setItem('kunyu_host_attached_v1','1')")
        self.page.goto("http://127.0.0.1:18001/host.html?capture=app")
        if not attached:
            self.page.locator("#btnConnect").click()
        expect(self.page.locator("#sessionBadgeText")).to_have_text("画面已打开")
        self.page.wait_for_function("!connecting")

    def test_refresh_rebind_failure_and_verified_manual_recovery(self):
        self.open_stage(attached=True)
        retry = self.page.locator("#btnTakeover")
        expect(self.page.locator("#stageLiveText")).not_to_have_text("AI 主持中", timeout=2000)
        expect(self.page.locator("#startHint")).to_contain_text("未接回")
        expect(self.page.locator("#btnStop")).to_be_hidden()
        expect(self.page.locator("#btnInterrupt")).to_be_hidden()
        expect(retry).to_be_enabled()
        self.assertEqual(self.posts, [VIEWER])

        # A 200 for the wrong session does not promote this tab.
        self.rebind = "other"
        retry.click()
        notice = self.page.get_by_role("dialog", name="提示")
        expect(notice).to_contain_text("接管失败：服务端未确认本页会话")
        expect(self.page.locator("#btnStop")).to_be_hidden()
        notice.get_by_role("button", name="知道了").click()
        expect(notice).to_be_hidden()
        self.assertEqual(self.posts, [VIEWER, VIEWER])
        expect(retry).to_be_visible()
        expect(retry).to_be_enabled()
        expect(self.page.locator("#btnStop")).to_be_hidden()
        self.rebind = "ok"
        retry.click()
        expect(self.page.locator("#stageLiveText")).to_have_text("AI 主持中")
        expect(self.page.locator("#btnStop")).to_be_visible()
        expect(retry).to_be_hidden()
        self.assertEqual(self.posts, [VIEWER] * 3)

    def test_new_tab_and_status_outage_do_not_claim_hosting(self):
        self.open_stage(attached=False)
        self.assertEqual(self.posts, [])
        expect(self.page.locator("#btnTakeover")).to_be_visible()
        self.outage = True
        self.page.evaluate("refreshStatus()")
        expect(self.page.locator("#stageLiveText")).to_contain_text("待确认", timeout=2000)
        expect(self.page.locator("#btnStart")).to_be_hidden()
        expect(self.page.locator("#btnStop")).to_be_hidden()
        self.outage = False
        self.page.evaluate("refreshStatus()")
        expect(self.page.locator("#btnTakeover")).to_be_visible()
        expect(self.page.locator("#btnStop")).to_be_hidden()
        self.assertEqual(self.posts, [])
        self.running = False
        self.page.evaluate("refreshStatus()")
        expect(self.page.locator("#btnStart")).to_be_enabled()
        expect(self.page.locator("#btnTakeover")).to_be_hidden()
        expect(self.page.locator("#stageLiveText")).not_to_have_text("AI 主持中")

    def test_status_from_before_takeover_cannot_revoke_confirmed_session(self):
        self.open_stage(attached=False)
        # Hold the result of a real refreshStatus invocation while the newer
        # takeover completes. Even a late 200 for the previous meeting owner
        # must not make this tab read-only again.
        self.page.evaluate("""() => {
            const real = window.fetch;
            window.fetch = (...args) => {
                window.fetch = real;
                return new Promise(resolve => { window.qaOldStatus = resolve; });
            };
            window.qaOldPoll = refreshStatus();
        }""")
        old = self.status()
        self.rebind = "ok"
        self.page.locator("#btnTakeover").click()
        expect(self.page.locator("#btnStop")).to_be_visible()
        self.page.evaluate("""async old => {
            window.qaOldStatus(new Response(JSON.stringify({code:0,data:old}),
                {status:200,headers:{'Content-Type':'application/json'}}));
            await window.qaOldPoll;
        }""", old)
        self.assertEqual(self.page.evaluate("lastStatusData.sessionid"), VIEWER)
        expect(self.page.locator("#stageLiveText")).to_have_text("AI 主持中")
        expect(self.page.locator("#btnStop")).to_be_visible()
        expect(self.page.locator("#btnTakeover")).to_be_hidden()
        self.assertEqual(self.posts, [VIEWER])

    def test_one_click_does_not_start_while_existing_meeting_status_is_unknown(self):
        self.outage = True
        self.page.goto("http://127.0.0.1:18001/host.html?capture=app&oneclick=1&autostart=1")
        expect(self.page.locator("#sessionBadgeText")).to_have_text("画面已打开")
        self.page.wait_for_function("!connecting")
        # The unattended start is scheduled 300ms after connect(); hold the
        # outage across that callback, then report the actual running meeting.
        self.page.wait_for_timeout(700)
        self.assertEqual(self.starts, 0)
        self.outage = False
        self.page.evaluate("refreshStatus()")
        expect(self.page.locator("#btnStop")).to_be_hidden()
        expect(self.page.locator("#btnTakeover")).to_be_visible()
        self.assertEqual(self.posts, [])
