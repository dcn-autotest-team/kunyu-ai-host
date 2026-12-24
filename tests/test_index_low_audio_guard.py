"""#880 低带宽降级音频（_lowAudio）必须服从节目静音、本页静音和只读屏禁声。

真实 Chromium 加载 web/index.html，用隔离的假 WebSocket 推送服务端 20ms
PCM（全零，不开扬声器）并观察真实 Web Audio 节点的创建/连接/启动；不连
8010/150、不启动渲染或 TTS、不使用生产端口。
"""
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

INIT_SCRIPT = r"""
(() => {
  window.__testSockets = [];
  class FakeWebSocket {
    constructor(url) {
      this.url = String(url);
      this.readyState = 0;
      this.sent = [];
      this.binaryType = '';
      window.__testSockets.push(this);
      setTimeout(() => {
        if (this.readyState !== 0) return;
        this.readyState = 1;
        if (typeof this.onopen === 'function') this.onopen({});
      }, 0);
    }
    send(data) { this.sent.push(data); }
    close(code) {
      if (this.readyState === 3) return;
      this.readyState = 3;
      setTimeout(() => {
        if (typeof this.onclose === 'function') this.onclose({code: code || 1000});
      }, 0);
    }
  }
  FakeWebSocket.CONNECTING = 0;
  FakeWebSocket.OPEN = 1;
  FakeWebSocket.CLOSING = 2;
  FakeWebSocket.CLOSED = 3;
  window.WebSocket = FakeWebSocket;

  window.__sourceStarts = [];
  window.__sourceConnects = [];
  window.__gainNodes = [];
  window.__gainConnects = [];
  window.__resumeCalls = 0;
  window.__audioContexts = [];
  const NativeAudioContext = window.AudioContext || window.webkitAudioContext;
  if (NativeAudioContext) {
    class InstrumentedAudioContext extends NativeAudioContext {
      constructor(options) {
        super(options);
        window.__audioContexts.push(this);
      }
      resume() {
        window.__resumeCalls += 1;
        return super.resume();
      }
      createGain() {
        const node = super.createGain();
        window.__gainNodes.push(node);
        const connect = node.connect.bind(node);
        node.connect = (target, ...rest) => {
          window.__gainConnects.push({
            node, target, destination: target === this.destination,
          });
          return connect(target, ...rest);
        };
        return node;
      }
      createBufferSource() {
        const node = super.createBufferSource();
        const connect = node.connect.bind(node);
        node.connect = (target, ...rest) => {
          window.__sourceConnects.push({
            node, target,
            destination: target === this.destination,
            gain: window.__gainNodes.includes(target),
          });
          return connect(target, ...rest);
        };
        const start = node.start.bind(node);
        node.start = (...args) => {
          window.__sourceStarts.push({node, when: performance.now()});
          return start(...args);
        };
        return node;
      }
    }
    window.AudioContext = InstrumentedAudioContext;
    if (window.webkitAudioContext) window.webkitAudioContext = InstrumentedAudioContext;
  }

  window.__testAudioSockets = () => window.__testSockets.filter(
    s => s.url.includes('/api/show/audio'));

  // 与 server/show_audio.py 的 hello + 640-byte 20ms int16 帧一致；全零 PCM。
  window.__testPushFrames = (socketIndex, count, opts) => {
    opts = opts || {};
    const sockets = window.__testAudioSockets();
    const sock = socketIndex < 0 ? sockets[sockets.length - 1] : sockets[socketIndex];
    if (!sock) {
      return {error: 'no-socket', delta: 0, total: window.__sourceStarts.length};
    }
    if (!sock.__hello) {
      if (typeof sock.onmessage === 'function') {
        sock.onmessage({data: JSON.stringify({
          type: 'hello', protocol: 'kunyu-show-audio-v1', sampleRate: 16000,
          channels: 1, format: 's16le', frameSamples: 320, frameMs: 20,
        })});
      }
      sock.__hello = true;
    }
    const before = window.__sourceStarts.length;
    const size = opts.size === undefined ? 640 : opts.size;
    let error = null;
    for (let i = 0; i < count; i += 1) {
      try {
        if (typeof sock.onmessage === 'function') {
          sock.onmessage({data: new ArrayBuffer(size)});
        }
      } catch (e) {
        error = String((e && e.message) || e);
        break;
      }
    }
    const low = (typeof _lowAudio !== 'undefined') ? _lowAudio : null;
    return {
      delta: window.__sourceStarts.length - before,
      total: window.__sourceStarts.length,
      error,
      packets: low ? low.packets : 0,
      nodes: low ? low.nodes.length : 0,
      ctxState: low && low.ctx ? low.ctx.state : null,
      active: low ? low.active : false,
      connected: low ? low.connected : false,
    };
  };

  window.__testLowAudioState = () => {
    const low = (typeof _lowAudio !== 'undefined') ? _lowAudio : null;
    const audio = document.getElementById('audio');
    return {
      active: low ? low.active : false,
      connected: low ? low.connected : false,
      wsOpen: !!(low && low.ws && low.ws.readyState === 1),
      wsCount: low && low.ws ? window.__testSockets.indexOf(low.ws) : -1,
      audioWsIndex: low && low.ws ? window.__testAudioSockets().indexOf(low.ws) : -1,
      nodes: low ? low.nodes.length : 0,
      gain: low && low.gain ? low.gain.gain.value : null,
      gainConnected: window.__gainConnects.some(c => c.destination),
      ctxState: low && low.ctx ? low.ctx.state : null,
      audioMuted: audio ? audio.muted : null,
      audioVolume: audio ? audio.volume : null,
      sourceStarts: window.__sourceStarts.length,
      sourceToDestination: window.__sourceConnects.some(c => c.destination),
      sourceToGain: window.__sourceConnects.some(c => c.gain),
      audioSocketCount: window.__testAudioSockets().length,
      resumeCalls: window.__resumeCalls,
    };
  };

  // 低带宽帧轮询保持挂起，避免 404 计数在测试中途停掉 fallback。
  const nativeFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    const url = String((input && input.url) || input || '');
    if (url.includes('/api/show/frame')) return new Promise(() => {});
    return nativeFetch(input, init);
  };
})();
"""


def _playwright_or_skip():
    try:
        import playwright.sync_api  # noqa: F401
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest("playwright not installed") from exc


class IndexLowAudioGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _playwright_or_skip()
        class QuietHandler(SimpleHTTPRequestHandler):
            def log_message(self, *args, **kwargs):
                pass
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(QuietHandler, directory=str(WEB_DIR)),
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = "http://127.0.0.1:%d/index.html?show_control=0" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        from playwright.sync_api import sync_playwright

        self.page_errors = []
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"],
        )
        self.page = self._browser.new_page()
        self.page.set_default_timeout(5000)
        self.page.on("pageerror", lambda err: self.page_errors.append(str(err)))
        self.page.add_init_script(INIT_SCRIPT)
        self.page.goto(self.url)
        self.page.wait_for_load_state("domcontentloaded")
        self.page.wait_for_function("typeof _lowAudio !== 'undefined'")

    def tearDown(self):
        for name, action in (("_browser", "close"), ("_pw", "stop")):
            obj = getattr(self, name, None)
            if obj:
                try:
                    obj.close() if action == "close" else obj.stop()
                except Exception:
                    pass

    def wait_audio_socket(self, count=1):
        self.page.wait_for_function(
            "n => { const l = window.__testAudioSockets();"
            " return l.length >= n && l[l.length - 1].readyState === 1; }",
            arg=count,
        )

    def start_fallback(self):
        self.page.evaluate("__kunyuFrameFallback.start()")
        self.page.wait_for_function("__kunyuFrameFallback.active === true")

    def state(self):
        return self.page.evaluate("window.__testLowAudioState()")

    def push(self, count=1, socket_index=-1, size=640):
        return self.page.evaluate(
            "([i, n, size]) => window.__testPushFrames(i, n, {size})",
            [socket_index, count, size],
        )

    def test_authorized_main_screen_plays_through_gain_node(self):
        self.page.evaluate("""() => {
            window.ShowAgent = {status: () => ({server_muted: false})};
            document.getElementById('audio').volume = 0.4;
            applyViewerAudio();
        }""")
        self.start_fallback()
        self.wait_audio_socket()
        pushed = self.push(count=2)
        st = self.state()
        self.assertIsNone(pushed["error"], pushed)
        self.assertEqual(pushed["delta"], 2, pushed)          # 正常主屏仍调度
        self.assertIsNotNone(st["gain"], st)
        self.assertAlmostEqual(st["gain"], 0.4, places=3)     # 跟随本页音量
        self.assertTrue(st["gainConnected"], st)
        self.assertTrue(st["sourceToGain"], st)
        self.assertFalse(st["sourceToDestination"], st)
        self.assertEqual(st["ctxState"], "running", st)
        self.page.evaluate(
            "document.getElementById('audio').volume = 0.25; applyViewerAudio()"
        )
        self.assertAlmostEqual(self.state()["gain"], 0.25, places=3)

    def test_safety_mute_before_start_does_not_subscribe_or_schedule(self):
        self.page.evaluate(
            "window.ShowAgent = {status: () => ({server_muted: true})}; applyViewerAudio();"
        )
        self.start_fallback()
        self.page.wait_for_timeout(120)
        st = self.state()
        self.assertEqual(st["audioSocketCount"], 0, st)
        self.assertEqual(self.push(count=2)["delta"], 0)
        self.assertEqual(self.state()["sourceStarts"], 0)

        # 解除节目静音后重新订阅并按授权主屏播放（不重放静音期间的包）。
        self.page.evaluate("""() => {
            window.ShowAgent = {status: () => ({server_muted: false})};
            applyViewerAudio();
        }""")
        self.wait_audio_socket()
        pushed = self.push(count=2)
        self.assertEqual(pushed["delta"], 2, pushed)
        self.assertGreater(self.state()["gain"], 0, self.state())

    def test_safety_mute_stops_queue_and_reconnect_does_not_replay_old_packets(self):
        self.page.evaluate("window.ShowAgent = {status: () => ({server_muted: false})};")
        self.start_fallback()
        self.wait_audio_socket()
        self.push(count=2)
        before_mute = self.state()
        self.assertEqual(before_mute["sourceStarts"], 2, before_mute)

        self.page.evaluate("""() => {
            window.ShowAgent = {status: () => ({server_muted: true})};
            applyViewerAudio();
        }""")
        muted = self.state()
        self.assertEqual(muted["gain"], 0, muted)
        self.assertEqual(muted["nodes"], 0, muted)
        self.assertFalse(muted["wsOpen"], muted)

        # 静音后迟到的旧包不能调度；解静音后也不能把旧包补播。
        old_index = before_mute["audioWsIndex"]
        old_packet = self.push(count=2, socket_index=old_index)
        self.assertEqual(old_packet["delta"], 0, old_packet)
        self.page.evaluate("""() => {
            window.ShowAgent = {status: () => ({server_muted: false})};
            applyViewerAudio();
        }""")
        self.wait_audio_socket(count=2)
        self.assertEqual(self.state()["sourceStarts"], 2, self.state())
        new_index = self.state()["audioWsIndex"]
        new_packet = self.push(count=2, socket_index=new_index)
        self.assertEqual(new_packet["delta"], 2, new_packet)
        self.assertGreater(self.state()["gain"], 0, self.state())

    def test_page_mute_legacy_bridge_and_owner_mute_control_gain(self):
        # 旧入口：无 ShowAgent 时 applyViewerAudio(true/false) 仍须控制降级音频。
        self.start_fallback()
        self.wait_audio_socket()
        self.push(count=1)
        self.page.evaluate("applyViewerAudio(true)")
        muted = self.state()
        self.assertEqual(muted["gain"], 0, muted)
        self.assertEqual(muted["nodes"], 0, muted)
        old_index = muted["audioWsIndex"] if muted["audioWsIndex"] >= 0 else 0
        self.assertEqual(self.push(count=2, socket_index=old_index)["delta"], 0)
        self.page.evaluate("applyViewerAudio(false)")
        self.wait_audio_socket(count=2)
        self.assertGreater(self.state()["gain"], 0, self.state())
        self.assertEqual(
            self.push(count=1, socket_index=self.state()["audioWsIndex"])["delta"], 1
        )

        # 多观众下非声音归属页（尚未手动开启声音）也不得从降级通道出声。
        active_audio_index = self.page.evaluate("window.__testAudioSockets().length - 1")
        self.page.evaluate("applyViewerState({audio_owner: false})")
        owner = self.state()
        self.assertEqual(owner["gain"], 0, owner)
        self.assertFalse(owner["wsOpen"], owner)
        self.assertEqual(
            self.push(count=2, socket_index=active_audio_index)["delta"], 0
        )
        self.page.evaluate("applyViewerState({audio_owner: true})")
        self.wait_audio_socket(count=3)
        self.assertGreater(self.state()["gain"], 0, self.state())
        self.assertEqual(
            self.push(count=1, socket_index=self.state()["audioWsIndex"])["delta"], 1
        )

        # 原生控制条静音（本页静音）同样落到增益与队列。
        # 初始 <video muted> 为静音，先模拟用户取消静音，再点静音。
        self.page.evaluate("document.getElementById('video').muted = false")
        self.page.wait_for_timeout(80)
        self.assertFalse(self.state()["audioMuted"], self.state())
        self.page.evaluate("document.getElementById('video').muted = true")
        self.page.wait_for_timeout(80)
        local = self.state()
        self.assertTrue(local["audioMuted"], local)
        self.assertEqual(local["gain"], 0, local)
        self.assertEqual(local["nodes"], 0, local)
        old_index = local["audioWsIndex"] if local["audioWsIndex"] >= 0 else 2
        self.assertEqual(self.push(count=2, socket_index=old_index)["delta"], 0)
        self.page.evaluate("document.getElementById('video').muted = false")
        self.page.wait_for_timeout(80)
        self.wait_audio_socket(count=4)
        self.assertGreater(self.state()["gain"], 0, self.state())
        self.assertEqual(
            self.push(count=1, socket_index=self.state()["audioWsIndex"])["delta"], 1
        )

    def test_display_entry_stops_existing_fallback_and_blocks_low_audio(self):
        self.page.evaluate("window.ShowAgent = {status: () => ({server_muted: false})};")
        self.start_fallback()
        self.wait_audio_socket()
        self.push(count=2)
        initial = self.state()
        self.assertEqual(initial["sourceStarts"], 2)
        old_index = initial["audioWsIndex"]

        # 切入 display：offer 挂起（不依赖 #889 之后的 offer 流程），验证
        # displayMode=true 当下就停掉已存在的 fallback/低带宽音频。
        self.page.evaluate("""() => {
            window.ShowAgent = {
                isDisplay: () => true,
                meetingInstance: () => 'meeting-1',
                meetingState: () => 'live',
                status: () => ({server_muted: false}),
            };
            window.RTCPeerConnection = class extends EventTarget {
                constructor() {
                    super();
                    this.connectionState = 'new';
                    this.iceGatheringState = 'gathering';
                    this.signalingState = 'stable';
                }
                addTransceiver() {}
                createOffer() { return new Promise(() => {}); }
                async setLocalDescription(desc) { this.localDescription = desc; }
                async setRemoteDescription(desc) { this.remoteDescription = desc; }
                close() { this.signalingState = 'closed'; }
            };
            void startDisplayMedia();
        }""")
        self.page.wait_for_function(
            "typeof displayMode !== 'undefined' && displayMode === true"
        )
        stopped = self.state()
        self.assertEqual(stopped["nodes"], 0, stopped)
        self.assertFalse(stopped["active"], stopped)
        self.assertFalse(stopped["wsOpen"], stopped)
        self.assertFalse(
            self.page.evaluate("__kunyuFrameFallback.active"), stopped
        )
        # 旧订阅的迟到包和 display 下的 8s fallback 都不能再发声音。
        self.assertEqual(self.push(count=2, socket_index=old_index)["delta"], 0)
        before = self.state()["audioSocketCount"]
        self.page.evaluate("__kunyuFrameFallback.start()")
        self.page.wait_for_function("__kunyuFrameFallback.active === true")
        self.page.wait_for_timeout(100)
        after = self.state()
        self.assertEqual(after["audioSocketCount"], before, after)
        self.assertEqual(after["sourceStarts"], 2, after)
        self.assertEqual(after["nodes"], 0, after)
        self.assertEqual(self.page_errors, [])

    def test_suspended_context_skips_scheduling_and_does_not_spam_resume(self):
        self.page.evaluate("window.ShowAgent = {status: () => ({server_muted: false})};")
        self.start_fallback()
        self.wait_audio_socket()
        self.push(count=1)
        self.assertEqual(self.state()["sourceStarts"], 1)
        self.page.evaluate("""async () => {
            await _lowAudio.ctx.suspend();
            window.__sourceStarts = [];
            window.__sourceConnects = [];
            window.__resumeCalls = 0;
        }""")
        self.assertEqual(self.state()["ctxState"], "suspended")
        pushed = self.push(count=12)
        st = self.state()
        self.assertIsNone(pushed["error"], pushed)
        self.assertEqual(pushed["delta"], 0, pushed)
        self.assertEqual(st["nodes"], 0, st)
        self.assertEqual(st["sourceStarts"], 0, st)
        self.assertLessEqual(st["resumeCalls"], 1, st)

        # 恢复运行后新包仍能正常调度（不是永久禁音）。
        self.page.evaluate("_lowAudio.ctx.resume()")
        self.page.wait_for_function("_lowAudio.ctx && _lowAudio.ctx.state === 'running'")
        recovered = self.push(count=2)
        self.assertEqual(recovered["delta"], 2, recovered)

    def test_odd_and_short_pcm_frames_do_not_throw(self):
        self.page.evaluate("window.ShowAgent = {status: () => ({server_muted: false})};")
        self.start_fallback()
        self.wait_audio_socket()
        self.push(count=0)  # 只发 hello 建 meta
        odd = self.push(count=1, size=641)
        self.assertIsNone(odd["error"], odd)
        self.assertEqual(odd["delta"], 1, odd)          # 641 字节向下取 320 样本
        short = self.push(count=1, size=1)
        self.assertIsNone(short["error"], short)
        self.assertEqual(short["delta"], 0, short)
        self.assertEqual(self.page_errors, [])


if __name__ == "__main__":
    unittest.main()
