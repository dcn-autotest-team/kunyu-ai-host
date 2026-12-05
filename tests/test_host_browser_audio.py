"""host.html browser capture lifecycle tests with simulated browser devices and server."""
import os
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(os.environ.get('KUNYU_WEB_DIR', Path(__file__).resolve().parent.parent / 'web'))

INIT = r"""
(() => {
  window.__options = {};
  window.__events = [];
  window.__frames = 0;
  window.__meeting = false;
  window.__stops = 0;
  window.__ctxClosed = 0;
  window.__aborted = 0;
  window.__tracing = false;
  const event = name => { if (window.__tracing) window.__events.push(name); };
  class Track extends EventTarget {
    constructor(kind) { super(); this.kind = kind; this.stopped = false; }
    stop() { this.stopped = true; }
    end() { this.dispatchEvent(new Event('ended')); }
  }
  class Stream {
    constructor(tracks) { this.tracks = tracks; }
    getTracks() { return this.tracks; }
    getAudioTracks() { return this.tracks.filter(t => t.kind === 'audio'); }
    getVideoTracks() { return this.tracks.filter(t => t.kind === 'video'); }
  }
  window.MediaStream = Stream;
  function stream(shared) {
    window.__audio = new Track('audio');
    window.__video = shared ? new Track('video') : null;
    return new Stream([...(window.__options.noAudio ? [] : [window.__audio]), ...(shared ? [window.__video] : [])]);
  }
  let micCalls = 0;
  const media = {
    enumerateDevices: async () => [],
    getDisplayMedia: opts => {
      event('display');
      window.__gesture = navigator.userActivation.isActive;
      if (window.__options.displayError) return Promise.reject(new DOMException('Could not start audio source', 'NotReadableError'));
      return Promise.resolve(stream(true));
    },
    getUserMedia: opts => {
      event('mic');
      window.__micOptions = window.__micOptions || [];
      window.__micOptions.push(opts.audio);
      micCalls++;
      if (window.__options.micFailures >= micCalls) return Promise.reject(new DOMException('Could not start audio source', 'NotReadableError'));
      return Promise.resolve(stream(false));
    },
  };
  Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: media });
  class AudioCtx {
    constructor() { this.state = 'running'; this.sampleRate = 16000; this.destination = {}; }
    createMediaStreamSource() { return { connect() { setTimeout(() => {
      if (window.__proc && window.__proc.onaudioprocess && !window.__options.noFrames) {
        window.__proc.onaudioprocess({inputBuffer:{getChannelData:() => new Float32Array(4096).fill(0.05)}});
      }
    }, 5); }, disconnect() {} }; }
    createScriptProcessor() { return window.__proc = {connect() {}, disconnect() {}, onaudioprocess: null}; }
    createGain() { return {gain:{value:1}, connect() {}, disconnect() {}}; }
    close() { window.__ctxClosed++; return Promise.resolve(); }
  }
  window.AudioContext = window.webkitAudioContext = AudioCtx;
  class Socket {
    static OPEN = 1;
    constructor() {
      event('ws');
      window.__ws = this;
      this.readyState = 0;
      setTimeout(() => {
        this.readyState = 1;
        if (this.onopen) this.onopen();
        if (window.__options.wsReject) setTimeout(() => {
          if (this.onmessage) this.onmessage({data: JSON.stringify({code:-1,msg:'会议未开始'})});
          this.remoteClose();
        }, 0);
      }, 0);
    }
    send() { if (!window.__options.wsReject) window.__frames++; }
    remoteClose() { this.readyState = 3; if (this.onclose) this.onclose(); }
    close() { this.readyState = 3; }
  }
  window.WebSocket = Socket;
  class FakeDataChannel {
    addEventListener() {}
    close() {}
  }
  class FakePC extends EventTarget {
    constructor(config) {
      super();
      this.config = config;
      this.signalingState = 'stable';
      this.iceGatheringState = 'complete';
      this.connectionState = 'new';
      this.localDescription = null;
      this.remoteDescription = null;
    }
    addTransceiver() {}
    async createOffer() { return { type: 'offer', sdp: 'v=0\r\no=fake 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n' }; }
    async setLocalDescription(desc) { this.signalingState = 'have-local-offer'; this.localDescription = desc; }
    async setRemoteDescription(desc) {
      if (this.signalingState !== 'have-local-offer') throw new DOMException('wrong state', 'InvalidStateError');
      this.signalingState = 'stable';
      this.remoteDescription = desc;
    }
    createDataChannel() { return new FakeDataChannel(); }
    close() { this.signalingState = 'closed'; this.connectionState = 'closed'; }
  }
  window.RTCPeerConnection = FakePC;
  const response = (data, status=200) => new Response(JSON.stringify(data), {status,headers:{'Content-Type':'application/json'}});
  const status = () => ({sessionid: window.__meeting ? 'sid-1' : null, capture:'browser', running: window.__meeting && window.__frames > 0 && !window.__options.asrDown, source_frames:window.__frames, started_at:123, brain: window.__meeting ? {state:'discussing', agenda:[]} : null});
  window.fetch = (url, opts={}) => {
    const target = String(url);
    if (target === '/api/host/status') {
      event('status');
      if (window.__options.hangStatus && window.__meeting) return new Promise((resolve, reject) => {
        if (opts.signal) opts.signal.addEventListener('abort', () => { window.__aborted++; reject(new DOMException('aborted','AbortError')); });
      });
      return Promise.resolve(response({code:0,data:status()}));
    }
    if (target === '/api/host/start') {
      event('start');
      if (window.__options.hangStart) return new Promise((resolve, reject) => {
        if (opts.signal) opts.signal.addEventListener('abort', () => { window.__aborted++; reject(new DOMException('aborted','AbortError')); });
      });
      if (window.__options.startError) return Promise.resolve(response({code:'invalid',message:'启动失败'}, 400));
      window.__meeting = true;
      return Promise.resolve(response({code:0,data:status()}));
    }
    if (target === '/api/host/stop') { window.__stops++; return Promise.resolve(response({code:0})); }
    if (target === '/api/host/devices') return Promise.resolve(response({code:0,data:[],server_capture:false}));
    if (target === '/offer') {
      event('offer');
      // 不转发给真实 fetch（那会打到静态文件服务器并返回 HTML）：
      // 直接回一个合法的 answer。真实 RTCPeerConnection 解析假 SDP 失败
      // 会走 failOpening 分支，因此用 FakePC 由用例自行控制连接结果。
      return Promise.resolve(response({code:0, sdp: 'v=0 fake answer', type:'answer', sessionid: window.__offerSession || 'sid-offer-1'}));
    }
    return Promise.resolve(response({code:0,data:{}}));
  };
})();
"""


class HostBrowserAudioTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except ImportError as exc:
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = "http://127.0.0.1:%d/host.html" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        from playwright.sync_api import sync_playwright
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(headless=True, args=['--no-sandbox'])
        self.page = self.browser.new_page()
        self.page.add_init_script(INIT)
        self.errors = []
        self.dialogs = []
        self.page.on('pageerror', lambda e: self.errors.append(str(e)))
        self.page.on('dialog', lambda dialog: (self.dialogs.append(dialog.message), dialog.dismiss()))
        self.page.goto(self.url, wait_until='domcontentloaded')
        self.page.wait_for_timeout(150)
        self.page.evaluate("""() => {
          sessionid = 'sid-1'; serverCapture = false; liveMeeting = false;
          updateButtons(); window.__tracing = true;
        }""")

    def tearDown(self):
        self.browser.close()
        self.playwright.stop()
        self.assertEqual(self.errors, [])

    def start(self, mode='loopback', options=None):
        self.page.evaluate("""([mode, opts]) => {
          window.__options = opts;
          document.getElementById('inputMode').value = mode;
          if (opts.deviceId) {
            const sel = document.getElementById('device');
            sel.replaceChildren(new Option('Test mic', opts.deviceId));
            sel.value = opts.deviceId;
          }
        }""", [mode, options or {}])
        self.page.click('#btnStart')

    def test_shared_audio_keeps_video_and_starts_in_gesture_order(self):
        self.start()
        self.page.wait_for_function("window.__frames >= 1 && !starting", timeout=5000)
        events = self.page.evaluate('window.__events')
        self.assertLess(events.index('display'), events.index('start'))
        self.assertLess(events.index('start'), events.index('ws'))
        self.assertTrue(self.page.evaluate('window.__gesture'))
        self.assertFalse(self.page.evaluate('window.__video.stopped'))
        self.assertTrue(self.page.evaluate('!!browserCapture'))
        self.assertEqual(self.page.evaluate('window.__stops'), 0)

    def test_mic_retries_only_same_device_with_relaxed_constraints(self):
        self.page.evaluate("delete navigator.mediaDevices.getDisplayMedia")
        self.start('mic', {'micFailures': 1, 'deviceId': 'mic-1'})
        self.page.wait_for_function("window.__frames >= 1 && !starting", timeout=5000)
        opts = self.page.evaluate('window.__micOptions')
        self.assertEqual(len(opts), 2)
        self.assertTrue(opts[0]['echoCancellation'])
        self.assertEqual(opts[0]['deviceId'], {'exact': 'mic-1'})
        self.assertEqual(opts[1], {'deviceId': {'exact': 'mic-1'}})
        self.assertNotIn('display', self.page.evaluate('window.__events'))

    def test_shared_not_readable_is_actionable_and_never_retries_automatically(self):
        self.start(options={'displayError': True})
        self.page.wait_for_function("!starting")
        self.assertEqual(self.page.evaluate("window.__events.filter(x => x === 'display').length"), 1)
        self.assertNotIn('start', self.page.evaluate('window.__events'))
        self.assertTrue(any('无法启动共享音频' in msg for msg in self.dialogs), self.dialogs)

    def test_mic_not_readable_is_limited_and_has_actionable_error(self):
        self.start('mic', {'micFailures': 2})
        self.page.wait_for_function('!starting')
        self.assertEqual(self.page.evaluate("window.__events.filter(x => x === 'mic').length"), 2)
        self.assertNotIn('start', self.page.evaluate('window.__events'))
        self.assertTrue(any('无法启动麦克风' in msg for msg in self.dialogs), self.dialogs)

    def test_missing_shared_audio_releases_video(self):
        self.start(options={'noAudio': True})
        self.page.wait_for_function('!starting')
        self.assertTrue(self.page.evaluate('window.__video.stopped'))
        self.assertNotIn('start', self.page.evaluate('window.__events'))
        self.assertTrue(any('没有勾选' in msg for msg in self.dialogs), self.dialogs)

    def test_start_failure_releases_tracks_and_context(self):
        self.start(options={'startError': True})
        self.page.wait_for_function("!starting")
        self.assertTrue(self.page.evaluate('window.__audio.stopped && window.__video.stopped'))
        self.assertEqual(self.page.evaluate('window.__ctxClosed'), 1)
        self.assertEqual(self.page.evaluate('window.__stops'), 0)
        self.assertNotIn('ws', self.page.evaluate('window.__events'))

    def test_websocket_rejection_cleans_up_and_preserves_meeting(self):
        self.start(options={'wsReject': True})
        self.page.wait_for_function("!starting && window.__meeting", timeout=5000)
        self.assertTrue(self.page.evaluate('window.__audio.stopped && window.__video.stopped'))
        self.assertEqual(self.page.evaluate('window.__stops'), 0)
        self.assertTrue(any('会议仍在进行' in msg for msg in self.dialogs), self.dialogs)
        self.page.wait_for_function("document.getElementById('btnStart').textContent.includes('恢复听会')")

    def test_failed_reconnection_never_stops_live_meeting(self):
        self.page.evaluate("""() => {
          window.__meeting = true; liveMeeting = true;
          sessionStorage.setItem(SS_ATTACHED, '1'); updateButtons();
        }""")
        self.start(options={'wsReject': True})
        self.page.wait_for_function('!starting && window.__meeting', timeout=5000)
        self.assertEqual(self.page.evaluate('window.__stops'), 0)
        self.assertTrue(any('会议仍在进行' in msg for msg in self.dialogs), self.dialogs)

    def test_audio_ended_aborts_pending_start_without_stopping_meeting(self):
        self.start(options={'hangStart': True})
        self.page.wait_for_function("window.__events.includes('start')")
        self.page.evaluate('window.__audio.end()')
        self.page.wait_for_function('!starting', timeout=3000)
        self.assertEqual(self.page.evaluate('window.__aborted'), 1)
        self.assertEqual(self.page.evaluate('window.__stops'), 0)
        self.assertTrue(self.page.evaluate('window.__video.stopped'))

    def test_stale_sessionid_reconnects_and_retries_start(self):
        # 服务重启后旧 sessionid 失效：页面应重开画面拿新会话并自动重试开始听会。
        self.page.evaluate("""() => {
          window.__offerCount = 0;
          const realFetch = window.fetch;
          window.fetch = (url, opts) => {
            const target = String(url);
            if (target === '/api/host/start') {
              if (window.__offerCount === 0) return Promise.resolve(
                new Response(JSON.stringify({code:'invalid', message:'sessionid not found; connect the web page first'}), {status:400}));
              return realFetch(url, opts);
            }
            if (target === '/offer') {
              window.__offerCount += 1;
            }
            return realFetch(url, opts);
          };
        }""")
        self.start()
        self.page.wait_for_function("window.__frames >= 1 && !starting", timeout=8000)
        self.assertEqual(self.page.evaluate('window.__offerCount'), 1)
        # 第一次 /start 被旧 sessionid 拒绝，connect 重开会话后应自动重试第二次
        self.assertTrue(self.page.evaluate("sessionid === 'sid-offer-1'"))
        self.assertEqual(self.page.evaluate('window.__stops'), 0)

    def test_shared_track_end_releases_capture_and_allows_resume(self):
        self.start()
        self.page.wait_for_function("window.__frames >= 1 && !starting")
        self.page.evaluate('window.__video.end()')
        self.page.wait_for_function('!browserCapture')
        self.assertTrue(self.page.evaluate('window.__audio.stopped && window.__video.stopped'))
        self.assertEqual(self.page.evaluate('window.__stops'), 0)
        self.assertTrue(any('共享已结束' in msg for msg in self.dialogs), self.dialogs)

    def test_stuck_status_times_out_and_aborts(self):
        self.start(options={'hangStatus': True})
        self.page.wait_for_function('!starting && window.__meeting', timeout=8000)
        self.assertGreaterEqual(self.page.evaluate('window.__aborted'), 1)
        self.assertTrue(self.page.evaluate('window.__audio.stopped && window.__video.stopped'))
        self.assertEqual(self.page.evaluate('window.__stops'), 0)


if __name__ == '__main__':
    unittest.main()
