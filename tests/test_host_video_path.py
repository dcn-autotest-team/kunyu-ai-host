"""Exercise host.html's real Open button, media events and telemetry, with no network."""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


HOST = Path(__file__).resolve().parents[1] / "web" / "host.html"
PEER = """
// Tests drive the existing stats callback explicitly. Leave other page timers untouched.
const originalSetInterval = window.setInterval.bind(window);
window.setInterval = (fn, ms, ...args) => fn.name === 'reportWebrtcStats' ? 0 : originalSetInterval(fn, ms, ...args);
window.RTCPeerConnection = class extends EventTarget {
    iceGatheringState = 'complete';
    iceConnectionState = 'completed';
    connectionState = 'connected';
    addTransceiver() {}
    createDataChannel() { return { close() {} }; }
    async createOffer() { return { sdp: 'fixture' }; }
    async setLocalDescription(s) { this.localDescription=s; this.signalingState='have-local-offer'; }
    async setRemoteDescription() {
        this.signalingState='stable';
        const e = new Event('track');
        e.track = { kind: 'video' };
        e.streams = [new MediaStream()];
        this.dispatchEvent(e);
    }
    close() { this.signalingState='closed'; }
    async getStats() { return this.rows || []; }
};
"""


@unittest.skipUnless(sync_playwright, "requires Playwright")
class HostVideoPath(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        browser_path = os.environ.get("KUNYU_TEST_CHROMIUM") or pw.chromium.executable_path
        if not Path(browser_path).is_file():
            raise unittest.SkipTest("requires Chromium")
        cls.browser = pw.chromium.launch(executable_path=browser_path, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.posts = []
        self.errors = []
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.route("**/*", self.route)
        self.page.add_init_script(PEER)
        self.page.set_default_timeout(4000)
        self.page.goto("https://host.invalid/host.html")
        self.page.locator("#btnConnect").click()
        self.page.wait_for_function("() => videoTrackSeen && sessionid && !connecting")
        self.page.evaluate("""() => {
            clearInterval(pollTimer);
            openingStartedAt = mediaAnswerAt = performance.now() - 26000;
            tickOpening();
        }""")

    def route(self, route):
        req = route.request
        path = urlsplit(req.url).path
        if req.method == "POST":
            self.posts.append(path)
        if path == "/host.html":
            return route.fulfill(path=str(HOST), content_type="text/html; charset=utf-8")
        if path == "/offer":
            return route.fulfill(json={"code": 0, "sdp": "", "sessionid": "same-sid"})
        if req.resource_type in ("script", "stylesheet", "image", "font"):
            return route.fulfill(status=200, body="")
        return route.fulfill(json={"code": 0, "data": {"brain": None, "running": False}})

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.assertFalse(set(self.posts) - {"/offer", "/api/host/webrtc-stats"})

    def test_ice_packets_and_decoder_are_distinct_from_first_frame(self):
        sub = self.page.locator("#videoStatusSub")
        self.page.evaluate("pc.connectionState='connecting'; pc.iceConnectionState='checking'; showDelayedPicture()")
        self.assertIn("媒体连接尚未建立", sub.text_content())
        self.page.evaluate("pc.connectionState='connected'; pc.iceConnectionState='completed'")
        cases = [
            ([{"kind": "audio", "bytesReceived": 5}], "暂无视频收包记录"),
            ([{"kind": "video", "bytesReceived": 0, "packetsReceived": 0}], "尚未收到视频数据"),
            ([{"kind": "video", "bytesReceived": 12, "framesDecoded": 0}], "收到视频数据，尚未解码"),
            ([{"mediaType": "video", "bytesReceived": 12}], "解码状态未知"),
            ([{"kind": "video", "framesDecoded": 3}, {"kind": "video", "bytesReceived": 0}], "已解码"),
        ]
        for rows, hint in cases:
            self.page.evaluate("""rows => {
                pc.rows = rows.map(r => ({type: 'inbound-rtp', ...r})); return reportWebrtcStats();
            }""", rows)
            self.assertIn(hint, sub.text_content())
            for button in ("#btnStart", "#btnStartTop", "#btnPlaybackOnly"):
                self.assertTrue(self.page.locator(button).is_disabled())

    def test_late_resize_unlocks_then_empty_video_never_shows_live(self):
        self.page.evaluate("""() => {
            const v = document.getElementById('video');
            Object.defineProperties(v, {readyState:{value:2}, videoWidth:{value:320},
                videoHeight:{value:0, configurable:true}});
            v.dispatchEvent(new Event('resize'));
        }""")
        self.assertTrue(self.page.locator("#btnStart").is_disabled())
        self.page.evaluate("""() => {
            const v = document.getElementById('video');
            Object.defineProperty(v, 'videoHeight', {value:180});
            v.dispatchEvent(new Event('resize'));
        }""")
        self.assertEqual(self.page.evaluate("stagePhase"), "live")
        self.assertFalse(self.page.locator("#btnStart").is_disabled())
        self.page.evaluate("""() => {
            Object.defineProperty(document.getElementById('video'), 'videoHeight', {value:0});
            updateButtons(); updateSessionBadge();
        }""")
        self.assertIn("画面暂不可用", self.page.locator("#sessionBadgeText").text_content())
        for button in ("#btnStart", "#btnStartTop", "#btnPlaybackOnly"):
            self.assertTrue(self.page.locator(button).is_disabled())
        self.assertFalse(self.page.locator("#btnPrepareStart").is_disabled())
        self.page.evaluate("""() => {
            liveMeeting = true;
            updateButtons(); updateSessionBadge();
        }""")
        self.assertFalse(self.page.locator("#btnStop").is_disabled())
        self.assertFalse(self.page.locator("#btnInterrupt").is_disabled())
        self.page.evaluate("""() => {
            Object.defineProperty(document.getElementById('video'), 'videoHeight', {value:180});
            updateButtons(); updateSessionBadge();
        }""")
        self.assertIn("画面已打开", self.page.locator("#sessionBadgeText").text_content())
        self.assertEqual(self.posts.count("/offer"), 1)

    def test_fullscreen_escape_and_tap_keep_the_receiver(self):
        self.page.evaluate("""() => {
            const v = document.getElementById('video');
            Object.defineProperties(v, {readyState:{value:2}, videoWidth:{value:320},
                videoHeight:{value:180}});
            v.dispatchEvent(new Event('resize'));
            window.initialReceiver = {peer: pc, stream: v.srcObject};
        }""")
        for width, method in ((1366, "Escape"), (390, "button")):
            self.page.set_viewport_size({"width": width, "height": 850})
            self.page.locator("#btnStage").click()
            self.page.wait_for_function("document.fullscreenElement === document.getElementById('stage')")
            if method == "Escape":
                self.page.keyboard.press("Escape")
            else:
                button = self.page.locator("#stage").get_by_role("button", name="退出大屏", exact=True)
                self.assertGreaterEqual(button.bounding_box()["height"], 44)
                button.click()
            self.page.wait_for_function("!document.fullscreenElement")
            self.assertTrue(self.page.evaluate("""stagePhase === 'live' && sessionid === 'same-sid'
                && pc === initialReceiver.peer && video.srcObject === initialReceiver.stream
                && pc.signalingState === 'stable'"""))
            self.assertEqual(self.posts.count("/offer"), 1)
        self.page.keyboard.press("Escape")
        self.assertFalse(self.page.evaluate("!!document.fullscreenElement"))

    def test_exit_reachable_while_still_waiting_for_first_frame(self):
        self.page.set_viewport_size({"width": 390, "height": 850})
        self.page.locator("#btnStage").click()
        self.page.wait_for_function("document.fullscreenElement === document.getElementById('stage')")
        self.assertTrue(self.page.locator("#videoStatus").is_visible())
        self.page.locator("#stage").get_by_role("button", name="退出大屏", exact=True).click()
        self.page.wait_for_function("!document.fullscreenElement")
        self.assertTrue(self.page.evaluate("""stagePhase === 'delayed' && sessionid === 'same-sid'
            && pc.signalingState === 'stable'"""))
        self.assertTrue(self.page.locator("#btnStart").is_disabled())
        self.assertEqual(self.posts.count("/offer"), 1)

    def test_escape_outside_fullscreen_never_opens_or_closes_media(self):
        self.page.keyboard.press("Escape")
        self.assertTrue(self.page.evaluate("""!document.fullscreenElement && stagePhase === 'delayed'
            && sessionid === 'same-sid' && pc.signalingState === 'stable'"""))
        self.assertEqual(self.posts.count("/offer"), 1)

    def test_stale_stats_after_retry_are_never_sent_under_new_peer(self):
        self.page.evaluate("""() => {
            pc.getStats = () => new Promise(resolve => {window.finish = resolve});
            window.sample = reportWebrtcStats();
        }""")
        self.page.locator("#videoStatusRetry").click()
        self.page.wait_for_function("() => videoTrackSeen && sessionid && !connecting")
        self.page.evaluate("""() => {
            window.finish([{type:'inbound-rtp', kind:'video', framesDecoded:5}]);
            return window.sample;
        }""")
        self.assertEqual(self.posts.count("/offer"), 2)
        self.assertNotIn("/api/host/webrtc-stats", self.posts)
        self.assertEqual(self.page.evaluate("stagePhase"), "opening")
        self.assertTrue(self.page.locator("#btnStart").is_disabled())
