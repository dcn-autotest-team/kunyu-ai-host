"""Issue #902 回归：观众/display 晋升主舞台与 display peer 断线生命周期。

用真实 web/index.html + 假 RTCPeerConnection / 假 ShowAgent / 假 fetch，
不连 8010/8001/8002/18830，也不创建真实 WebRTC 会话。
"""
import unittest
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"

INIT_SCRIPT = r"""
(() => {
  window.roleTest = {display: false, rights: false, meeting: 'live', instance: 'live-inst-1'};
  window.__pcs = [];
  window.__offers = [];
  window.__holdOffer = false;
  window.__videoTime = 0;
  window.__videoPaused = false;

  const json = (payload, status) => new Response(JSON.stringify(payload), {
    status: status || 200,
    headers: {'Content-Type': 'application/json'},
  });

  class FakeWS extends EventTarget {
    constructor(url) {
      super();
      this.url = String(url);
      this.readyState = 1;
    }
    send() {}
    close() { this.readyState = 3; }
  }
  FakeWS.CONNECTING = 0; FakeWS.OPEN = 1; FakeWS.CLOSING = 2; FakeWS.CLOSED = 3;
  window.WebSocket = FakeWS;

  class FakePC extends EventTarget {
    constructor(config) {
      super();
      this.config = config;
      this.signalingState = 'stable';
      this.iceGatheringState = 'complete';
      this.connectionState = 'new';
      this.localDescription = null;
      this.closeCount = 0;
      window.__pcs.push(this);
    }
    addTransceiver(kind, init) { (this.transceivers = this.transceivers || []).push({kind, init}); }
    createDataChannel() {
      const dc = new EventTarget();
      dc.readyState = 'open';
      dc.close = () => { dc.readyState = 'closed'; };
      return dc;
    }
    async createOffer() {
      if (window.__holdOffer) return new Promise(() => {});
      return {type: 'offer', sdp: 'v=0\r\no=fake 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'};
    }
    async setLocalDescription(desc) {
      this.signalingState = 'have-local-offer';
      this.localDescription = desc;
    }
    async setRemoteDescription(desc) { this.signalingState = 'stable'; this.remoteDescription = desc; }
    close() {
      this.closeCount += 1;
      this.signalingState = 'closed';
      this.connectionState = 'closed';
    }
    setConnectionState(state) {
      this.connectionState = state;
      this.dispatchEvent(new Event('connectionstatechange'));
    }
    emitTrack(kind, stream) {
      const evt = new Event('track');
      evt.track = {kind};
      evt.streams = stream ? [stream] : [];
      this.dispatchEvent(evt);
    }
  }
  window.RTCPeerConnection = FakePC;
  if (!window.RTCSessionDescription) {
    window.RTCSessionDescription = class { constructor(init) { Object.assign(this, init); } };
  }

  window.fetch = (url, opts) => {
    const target = String(url);
    if (target === '/api/meeting/list') {
      return Promise.resolve(json({code: 0, data: {meetings: [
        {instance_id: 'live-inst-1', state: 'live'},
      ]}}));
    }
    if (target.startsWith('/api/programme')) {
      return Promise.resolve(json({code: 0, data: {voice: ''}}));
    }
    if (target === '/offer') {
      const body = JSON.parse((opts && opts.body) || '{}');
      window.__offers.push(body);
      window.__offerSeq = (window.__offerSeq || 0) + 1;
      return Promise.resolve(json({
        type: 'answer', sdp: 'v=0 fake answer', sessionid: 'sid-' + window.__offerSeq,
        viewer_instance: window.__offerSeq, audio_owner: true,
      }));
    }
    if (target === '/api/rtc/stage-resume') {
      return Promise.resolve(json({code: 1, msg: 'retired'}, 409));
    }
    if (target.startsWith('/api/show/frame')) {
      return Promise.resolve(new Response('', {status: 404}));
    }
    if (target.startsWith('/api/')) return Promise.resolve(json({code: 0, data: {}}));
    return Promise.resolve(new Response('', {status: 404}));
  };
})();
"""

SHOW_AGENT_STUB = """
window.ShowAgent = {
  isDisplay: () => roleTest.display,
  mediaAvailable: () => roleTest.rights,
  meetingState: () => roleTest.meeting,
  meetingInstance: () => roleTest.instance,
  role: () => roleTest.display ? 'display' : 'operator',
};
"""


def _install_fake_video(page, video_id, *, paused=False, time=0):
    page.evaluate(
        """([id, paused, time]) => {
          const st = window.__fakeVideos = window.__fakeVideos || {};
          st[id] = {paused: paused, time: time};
          const v = document.getElementById(id);
          if (!v) return;
          Object.defineProperties(v, {
            readyState: {value: 4, configurable: true},
            videoWidth: {value: 1280, configurable: true},
            videoHeight: {value: 720, configurable: true},
            paused: {get: () => st[id].paused, configurable: true},
            currentTime: {
              get: () => st[id].time,
              set: (value) => { st[id].time = Number(value) || 0; },
              configurable: true,
            },
          });
        }""",
        [video_id, paused, time],
    )


def _set_fake_video(page, video_id, **values):
    page.evaluate(
        """([id, values]) => {
          const st = window.__fakeVideos && window.__fakeVideos[id];
          if (st) Object.assign(st, values);
        }""",
        [video_id, values],
    )


class DisplayPromotionRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.ctx = self.browser.new_context(viewport={"width": 1280, "height": 720})
        self.page = self.ctx.new_page()
        self.page.add_init_script(INIT_SCRIPT)
        self.page.route("**/*", self.route)
        self.page.set_default_timeout(5000)

    def tearDown(self):
        self.ctx.close()

    def route(self, route):
        req = route.request
        path = urlparse(req.url).path
        if path == "/assets/js/show-agent.js":
            return route.fulfill(content_type="application/javascript", body=SHOW_AGENT_STUB)
        if path.startswith("/api/") or path == "/offer":
            return route.fulfill(json={"code": 0, "data": {}})
        p = WEB / path.lstrip("/")
        if p.is_file():
            ctype = "text/html" if p.suffix == ".html" else None
            return route.fulfill(path=p, content_type=ctype)
        return route.fulfill(status=404, body="")

    def open_page(self):
        self.page.goto("http://kunyu.fixture/index.html?show_control=1")
        self.page.wait_for_function(
            "() => typeof start === 'function' && typeof beginDisplayMedia === 'function'"
        )

    def open_display_peer(self):
        """建一个真实的 displayPc（offer 卡在 createOffer，listener 已挂在 peer 上）。"""
        self.open_page()
        self.page.evaluate(
            """() => {
              roleTest.display = true;
              roleTest.rights = false;
              window.__holdOffer = true;
              startDisplayMedia();
            }"""
        )
        self.page.wait_for_function("() => displayPc !== null && displayMode === true")
        self.page.evaluate(
            """() => {
              window.__oldDisplay = displayPc;
              displayPc.setConnectionState('connected');
            }"""
        )
        self.assertTrue(self.page.evaluate("document.getElementById('audio').muted"))

    # ── #902-1：晋升主舞台必须关闭旧 display peer、复位 displayMode ──
    def test_promotion_closes_display_peer_and_resets_display_mode(self):
        self.open_display_peer()
        self.page.evaluate(
            """() => {
              window.__holdOffer = false;
              roleTest.display = false;
              roleTest.rights = true;
              window.dispatchEvent(new Event('kunyu-stage-media-granted'));
            }"""
        )
        self.page.wait_for_function(
            """() => window.__oldDisplay.closeCount >= 1
                     && pc !== null && pc !== window.__oldDisplay
                     && window.__offers.some(o => o.role === 'stage')"""
        )
        self.assertTrue(self.page.evaluate("window.__oldDisplay.signalingState === 'closed'"))
        self.assertTrue(self.page.evaluate("displayPc === null"))
        self.assertFalse(self.page.evaluate("displayMode"))
        self.assertEqual(self.page.evaluate("window.__pcs.length"), 2)

    # ── #902-2：终端态 failed/closed 不能因末帧滞留而卡死 ──
    def test_terminal_display_state_releases_last_frame_and_retries(self):
        for state in ("failed", "closed"):
            with self.subTest(state=state):
                self.tearDown()
                self.setUp()
                self.open_display_peer()
                _install_fake_video(self.page, "video", paused=False, time=10)
                self.page.evaluate(
                    """(state) => {
                      window.__terminalState = state;
                      displayPc.setConnectionState(state);
                    }""",
                    state,
                )
                self.page.wait_for_function(
                    """() => window.__kunyuDisplayStop
                             && window.__kunyuDisplayStop.reason === 'pc-' + window.__terminalState
                             && displayPc === null && displayMode === false
                             && displayRetryTimer !== null""",
                    timeout=3000,
                )

    # ── #902-2：disconnected 但画面持续推进时不误停 ──
    def test_disconnected_keeps_advancing_display_peer(self):
        self.open_display_peer()
        _install_fake_video(self.page, "video", paused=False, time=0)
        self.page.evaluate(
            """() => {
              displayPc.setConnectionState('disconnected');
              window.__advance = setInterval(() => {
                const st = window.__fakeVideos.video;
                st.time += 0.2;
              }, 200);
            }"""
        )
        self.page.wait_for_timeout(2100)
        self.assertEqual(self.page.evaluate("displayPc === window.__oldDisplay"), True)
        self.assertEqual(self.page.evaluate("displayMode"), True)
        self.assertEqual(self.page.evaluate("window.__kunyuDisplayStop"), None)
        self.page.evaluate("clearInterval(window.__advance)")

    # ── #902-2：真实发送端停止出帧后检测冻帧并退避重订阅 ──
    def test_disconnected_frozen_frame_releases_and_retries(self):
        self.open_display_peer()
        _install_fake_video(self.page, "video", paused=False, time=12)
        self.page.evaluate("() => displayPc.setConnectionState('disconnected')")
        self.page.wait_for_function(
            """() => window.__kunyuDisplayStop
                     && window.__kunyuDisplayStop.reason === 'pc-disconnected'
                     && displayPc === null && displayMode === false
                     && displayRetryTimer !== null""",
            timeout=3000,
        )

    # ── #902-2：内联预览暂停 / 投影仍在播放时不能误断 ──
    def test_disconnected_does_not_misclassify_paused_preview(self):
        # 1) 内联预览暂停（没有投影）：不能把本地暂停误判成发送端冻帧。
        with self.subTest(case="paused-inline-preview"):
            self.open_display_peer()
            _install_fake_video(self.page, "video", paused=True, time=5)
            self.page.evaluate("() => displayPc.setConnectionState('disconnected')")
            self.page.wait_for_timeout(1900)
            self.assertEqual(self.page.evaluate("displayPc === window.__oldDisplay"), True)
            self.assertFalse(self.page.evaluate(
                "!!(window.__kunyuDisplayStop && window.__kunyuDisplayStop.reason === 'pc-disconnected')"
            ))
        # 2) 内联预览暂停但投影面持续出帧：活动画面仍在，不能停订阅。
        self.tearDown()
        self.setUp()
        self.open_display_peer()
        _install_fake_video(self.page, "video", paused=True, time=5)
        _install_fake_video(self.page, "bigscreenVideo", paused=False, time=0)
        self.page.evaluate(
            """() => {
              document.getElementById('bigscreen').hidden = false;
              displayPc.setConnectionState('disconnected');
              window.__advance = setInterval(() => {
                window.__fakeVideos.bigscreenVideo.time += 0.2;
              }, 200);
            }"""
        )
        self.page.wait_for_timeout(2100)
        self.assertEqual(self.page.evaluate("displayPc === window.__oldDisplay"), True)
        self.assertEqual(self.page.evaluate("displayMode"), True)
        self.assertFalse(self.page.evaluate(
            "!!(window.__kunyuDisplayStop && window.__kunyuDisplayStop.reason === 'pc-disconnected')"
        ))
        self.page.evaluate("clearInterval(window.__advance)")


if __name__ == "__main__":
    unittest.main()
