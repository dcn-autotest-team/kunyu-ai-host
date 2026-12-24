"""index.html WebRTC 信令回归测试。

复现线上报错场景：点「开始连接」后取消，再立刻重连；第一次的 /offer 回包
比第二次晚到。旧代码把回包应用到全局 pc 上，Chrome 在 stable 状态再次
setRemoteDescription(answer) 会报：
    Failed to set remote answer sdp: Called in wrong state: stable

测试用假的 RTCPeerConnection / fetch 驱动页面，不需要真实模型和 GPU。
"""
import json
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def _playwright_or_skip():
    try:
        import playwright.sync_api  # noqa: F401
    except Exception as exc:  # pragma: no cover - 环境无 playwright 时跳过
        raise unittest.SkipTest("playwright not installed") from exc


INIT_SCRIPT = r"""
(() => {
  const RealResponse = window.Response;
  const realFetch = window.fetch.bind(window);
  let offerSeq = 0;
  window.__offerRequests = [];
  window.__pcs = [];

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
      this.remoteCalls = 0;
      window.__pcs.push(this);
    }
    addTransceiver() {}
    async createOffer() {
      return { type: 'offer', sdp: 'v=0\r\no=fake 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n' };
    }
    async setLocalDescription(desc) {
      this.signalingState = 'have-local-offer';
      this.localDescription = desc;
    }
    async setRemoteDescription(desc) {
      this.remoteCalls += 1;
      if (this.signalingState !== 'have-local-offer') {
        throw new DOMException(
          "Failed to set remote answer sdp: Called in wrong state: stable",
          'InvalidStateError');
      }
      this.signalingState = 'stable';
      this.remoteDescription = desc;
    }
    createDataChannel() { return new FakeDataChannel(); }
    close() {
      this.signalingState = 'closed';
      this.connectionState = 'closed';
    }
  }
  window.RTCPeerConnection = FakePC;

  // 第一次 /offer 故意慢（1.2s），第二次快（0.15s）：让旧回包在重连成功后到达。
  window.fetch = (url, opts) => {
    const target = String(url);
    if (target.indexOf('/offer') >= 0) {
      const seq = offerSeq++;
      window.__offerRequests.push({ seq, at: Date.now() });
      const delay = seq === 0 ? 1200 : 150;
      return new Promise(resolve => setTimeout(() => {
        resolve(new RealResponse(
          JSON.stringify({ type: 'answer', sdp: 'v=0 fake answer', sessionid: 'sid-' + seq }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }));
      }, delay));
    }
    return realFetch(url, opts);
  };
})();
"""


class IndexSignalingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _playwright_or_skip()
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR)),
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_cancel_then_reconnect_ignores_late_answer(self):
        from playwright.sync_api import sync_playwright

        page_errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(INIT_SCRIPT)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(self.base_url + "/index.html?show_control=0", wait_until="domcontentloaded")
            page.click("#btnStart")
            page.wait_for_function("window.__offerRequests.length === 1")
            # 取消后立刻重连：第一次的 answer 尚未返回
            page.click("#btnStop")
            page.click("#btnStart")
            page.wait_for_function(
                "window.__pcs.length === 2 && window.__pcs[1].remoteCalls === 1"
                " && window.__offerRequests.length === 2"
            )
            # 等第一次的迟到回包被处理
            page.wait_for_timeout(1600)
            pcs = page.evaluate(
                "window.__pcs.map(p => ({state: p.signalingState, remoteCalls: p.remoteCalls}))"
            )
            error_box = page.evaluate(
                "document.getElementById('offerError').style.display"
            )
            browser.close()

        self.assertEqual(len(pcs), 2, pcs)
        self.assertEqual(pcs[0]["remoteCalls"], 0, "旧 pc 不应收到 answer")
        self.assertEqual(pcs[1]["remoteCalls"], 1, "新 pc 只应接受自己的一条 answer")
        self.assertEqual(pcs[1]["state"], "stable", pcs)
        self.assertEqual(error_box, "none", "页面不应显示 setRemoteDescription 错误")
        self.assertEqual(page_errors, [])


ABORT_INIT_SCRIPT = r"""
(() => {
  window.__offerRequests = 0;
  window.__offerSignals = [];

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
      window.__pcs = window.__pcs || [];
      window.__pcs.push(this);
    }
    addTransceiver() {}
    async createOffer() {
      return { type: 'offer', sdp: 'v=0\r\no=fake 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n' };
    }
    async setLocalDescription(desc) {
      this.signalingState = 'have-local-offer';
      this.localDescription = desc;
    }
    async setRemoteDescription(desc) { this.signalingState = 'stable'; }
    createDataChannel() { return new FakeDataChannel(); }
    close() { this.signalingState = 'closed'; this.connectionState = 'closed'; }
  }
  window.RTCPeerConnection = FakePC;

  window.fetch = (url, opts) => {
    const target = String(url);
    if (target.indexOf('/offer') >= 0) {
      window.__offerRequests += 1;
      const signal = opts && opts.signal;
      window.__offerSignals.push(signal);
      return new Promise((resolve, reject) => {
        if (!signal) return;   // 旧代码没传 signal：永不返回
        signal.addEventListener('abort', () =>
          reject(new DOMException('The operation was aborted.', 'AbortError')));
      });
    }
    return Promise.resolve(new Response('{}', {
      status: 200, headers: { 'Content-Type': 'application/json' }
    }));
  };
})();
"""


class IndexCancelAbortTest(unittest.TestCase):
    """取消连接要中止在途 /offer。

    旧代码没有 AbortController：取消只让回包失效，HTTP 请求继续挂着，
    服务端照样把没人要的会话建出来，占着 max_session 直到 30s 看门狗回收。
    """

    @classmethod
    def setUpClass(cls):
        _playwright_or_skip()
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR)),
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_cancel_aborts_inflight_offer_without_error(self):
        from playwright.sync_api import sync_playwright

        page_errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(ABORT_INIT_SCRIPT)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(self.base_url + "/index.html?show_control=0", wait_until="domcontentloaded")
            page.click("#btnStart")
            page.wait_for_function("window.__offerRequests === 1")
            page.click("#btnStop")
            page.wait_for_function(
                "window.__offerSignals.length === 1 && window.__offerSignals[0].aborted === true"
            )
            page.wait_for_timeout(300)
            state = page.evaluate(
                "({state: connState, err: document.getElementById('offerError').style.display,"
                " hint: document.getElementById('videoEmpty').textContent.trim()})"
            )
            self.assertEqual(state["state"], "idle", state)
            self.assertEqual(state["err"], "none", "主动取消不应显示错误框")
            self.assertIn("开始连接", state["hint"], state)
            browser.close()

        self.assertEqual(page_errors, [])


FAILED_STATE_INIT_SCRIPT = r"""
(() => {
  window.__offerRequests = 0;
  window.__offerBodies = [];
  window.__pcs = [];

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
      window.__pcs.push(this);
    }
    addTransceiver() {}
    async createOffer() {
      return { type: 'offer', sdp: 'v=0\r\no=fake 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n' };
    }
    async setLocalDescription(desc) {
      this.signalingState = 'have-local-offer';
      this.localDescription = desc;
    }
    async setRemoteDescription(desc) { this.signalingState = 'stable'; }
    createDataChannel() { return new FakeDataChannel(); }
    close() {
      this.signalingState = 'closed';
      this.connectionState = 'closed';
      this.dispatchEvent(new Event('connectionstatechange'));
    }
    setConnectionState(state) {
      this.connectionState = state;
      this.dispatchEvent(new Event('connectionstatechange'));
    }
  }
  window.RTCPeerConnection = FakePC;

  const okResp = payload => new Response(JSON.stringify(payload), {
    status: 200, headers: { 'Content-Type': 'application/json' }
  });

  const FRAME_PNG = Uint8Array.from(atob(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
  ), c => c.charCodeAt(0));

  window.fetch = (url, opts) => {
    const target = String(url);
    if (target.indexOf('/offer') >= 0 || target.indexOf('/api/rtc/stage-resume') >= 0) {
      const seq = window.__offerRequests++;
      const body = JSON.parse((opts && opts.body) || '{}');
      window.__offerBodies.push({ url: target, body });
      return Promise.resolve(okResp({
        type: 'answer', sdp: 'v=0 fake answer', sessionid: body.resume || ('sid-' + seq),
      }));
    }
    if (target.indexOf('/api/show/frame') === 0) {
      return Promise.resolve(new Response(FRAME_PNG, {
        status: 200,
        headers: {
          'Content-Type': 'image/png',
          'X-Frame-Ts': String(Date.now()),
          'X-Frame-Source': 'render',
        },
      }));
    }
    return Promise.resolve(okResp({ code: 0, msg: 'ok', data: {} }));
  };
})();
"""


class IndexFailedConnectionStateTest(unittest.TestCase):
    """协商完成后底层连接 failed：要清掉旧 pc、复位按钮和画面区提示。

    旧代码只改角标/SID，pc 仍挂在 failed；视频区继续显示「正在连接数字人…」，
    用户不知道可以重来。
    """

    @classmethod
    def setUpClass(cls):
        _playwright_or_skip()
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR)),
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_failed_state_resets_ui_and_allows_reconnect(self):
        from playwright.sync_api import sync_playwright

        page_errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(FAILED_STATE_INIT_SCRIPT)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(self.base_url + "/index.html?show_control=0", wait_until="domcontentloaded")
            page.click("#btnStart")
            page.wait_for_function("typeof sessionid !== 'undefined' && sessionid === 'sid-0'")
            page.evaluate("window.__pcs[0].setConnectionState('failed')")
            page.wait_for_function(
                "document.getElementById('statusBadge').textContent.indexOf('未连接') >= 0"
            )
            state = page.evaluate(
                "({pc: pc, sid: sessionid,"
                " hint: document.getElementById('videoStatusSub').textContent.trim(),"
                " overlayShown: document.getElementById('videoStatus').classList.contains('is-error'),"
                " start: document.getElementById('btnStart').style.display})"
            )
            self.assertIsNone(state["pc"], state)
            self.assertIsNone(state["sid"], state)
            self.assertEqual(state["start"], "", state)
            # 断连提示搬到错误浮层里（带「重新连接」按钮），不再是 videoEmpty 纯文字
            self.assertTrue(state["overlayShown"], state)
            self.assertIn("连接已断开", state["hint"], state)
            # 还能重连：失败浮层上的「重新连接」必须真的再发一次 /offer
            page.click("#videoStatusRetry")
            page.wait_for_function("window.__offerRequests === 2", timeout=8000)
            browser.close()

        self.assertEqual(page_errors, [])

    def test_failed_lowband_fallback_cleans_dead_peer_but_keeps_badge(self):
        from playwright.sync_api import sync_playwright

        page_errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(FAILED_STATE_INIT_SCRIPT)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(self.base_url + "/index.html?show_control=0", wait_until="domcontentloaded")
            page.click("#btnStart")
            page.wait_for_function("typeof sessionid !== 'undefined' && sessionid === 'sid-0'")
            page.evaluate("window.__pcs[0].setConnectionState('connected')")
            page.wait_for_function("connState === 'connected' && everConnected === true")
            page.evaluate("window.__pcs[0].setConnectionState('failed')")
            page.wait_for_function(
                "pc === null && sessionid === null && connState === 'idle'"
                " && window.__kunyuFrameFallback?.active === true", timeout=3000)
            state = page.evaluate("""() => ({
                badge: document.getElementById('frameFallbackBadge')?.textContent || '',
                badgeHidden: document.getElementById('frameFallbackBadge')?.hidden,
                overlay: document.getElementById('videoStatus').classList.contains('is-error'),
                status: document.getElementById('statusBadge').textContent,
            })""")
            self.assertIn("低带宽", state["badge"], state)
            self.assertFalse(state["badgeHidden"], state)
            self.assertTrue(state["overlay"], state)
            self.assertIn("未连接", state["status"], state)
            # 自动重连仍要用已记住的 sid 续接，而不是冷启动新建会话。
            page.wait_for_function("window.__offerRequests >= 2", timeout=7000)
            second = page.evaluate("window.__offerBodies[1]")
            self.assertIn("/api/rtc/stage-resume", second["url"], second)
            self.assertEqual(second["body"].get("resume"), "sid-0", second)
            browser.close()

        self.assertEqual(page_errors, [])

    def test_failed_with_https_stage_route_retries_instead_of_deadlocking(self):
        from playwright.sync_api import sync_playwright

        page_errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(FAILED_STATE_INIT_SCRIPT)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(self.base_url + "/index.html?show_control=0", wait_until="domcontentloaded")
            page.click("#btnStart")
            page.wait_for_function("typeof sessionid !== 'undefined' && sessionid === 'sid-0'")
            page.evaluate("""() => {
                window.__httpsOpens = [];
                window.ShowAgent = Object.assign({}, window.ShowAgent || {}, {
                    isDisplay: () => false,
                    mediaAvailable: () => true,
                    supportsMediaResume: true,
                    mediaGrantEpoch: () => 1,
                    mediaTicket: async () => 'fixture-ticket',
                });
                window.KunyuStageMedia = {
                    supported: () => true,
                    hasTurn: () => true,
                    open: opts => {
                        window.__httpsOpens.push({ at: Date.now() });
                        return { transport: 'https', connectionState: 'connecting', close() {} };
                    },
                };
                httpsStageRoute = { liveSid: 'sid-0', acceptedSid: 'sid-0', attempts: [], pending: false, standby: false };
                drivingState = 'live';
            }""")
            page.evaluate("window.__pcs[0].setConnectionState('failed')")
            page.wait_for_function(
                "pc === null && sessionid === null && connState === 'idle'"
                " && httpsStageRoute.pending === true", timeout=3000)
            page.wait_for_function("window.__httpsOpens.length >= 1", timeout=4000)
            browser.close()

        self.assertEqual(page_errors, [])


class IndexRecordingUiTest(unittest.TestCase):
    """断开连接后录制按钮必须回到「开始录制」，下载必须重新禁用。

    旧代码只在 start_record/end_record 回包里翻转按钮，stop() 不复位；
    断开后再连会看到上一轮的「停止录制」，下载按钮也还是可点状态。
    """

    @classmethod
    def setUpClass(cls):
        _playwright_or_skip()
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR)),
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_stop_resets_recording_controls(self):
        from playwright.sync_api import sync_playwright

        page_errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(FAILED_STATE_INIT_SCRIPT)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(self.base_url + "/index.html?show_control=0", wait_until="domcontentloaded")
            page.click("#btnStart")
            page.wait_for_function("typeof sessionid !== 'undefined' && sessionid === 'sid-0'")
            page.click("#btnRecToggle")
            page.wait_for_function(
                "document.getElementById('btnRecToggle').getAttribute('aria-label') === '停止录制'"
            )
            page.click("#btnStop")
            page.wait_for_function(
                "document.getElementById('statusBadge').textContent.indexOf('未连接') >= 0"
            )
            state = page.evaluate(
                "({text: document.getElementById('btnRecToggle').getAttribute('aria-label'),"
                " disabled: document.getElementById('btnDownload').disabled})"
            )
            self.assertEqual(state["text"], "开始录制", state)
            self.assertTrue(state["disabled"], "断开后下载录像应重新禁用")
            browser.close()

        self.assertEqual(page_errors, [])


FAILED_OFFER_INIT_SCRIPT = r"""
(() => {
  window.__offerRequests = 0;
  window.fetch = (url, opts) => {
    const target = String(url);
    if (target.indexOf('/offer') >= 0) {
      window.__offerRequests += 1;
      return Promise.reject(new TypeError('Failed to fetch'));
    }
    return Promise.resolve(new Response('{}', {
      status: 200, headers: { 'Content-Type': 'application/json' }
    }));
  };
})();
"""


class IndexOfferFailureTest(unittest.TestCase):
    """/offer 失败后，画面区不能一直停在「正在连接数字人…」。

    旧代码 catch 里只复位了角标/按钮/SID，没复位 videoEmpty；用户看到错误
    提示后再点「开始连接」，画面区还是上一轮的连接中文案，像卡住一样。
    """

    @classmethod
    def setUpClass(cls):
        _playwright_or_skip()
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR)),
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_offer_failure_resets_video_hint_and_allows_retry(self):
        from playwright.sync_api import sync_playwright

        page_errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(FAILED_OFFER_INIT_SCRIPT)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(self.base_url + "/index.html?show_control=0", wait_until="domcontentloaded")
            page.click("#btnStart")
            page.wait_for_function(
                "document.getElementById('offerError').style.display === 'block'",
                timeout=8000,
            )
            state = page.evaluate(
                "({hint: document.getElementById('videoEmpty').textContent.trim(),"
                " hidden: document.getElementById('videoEmpty').classList.contains('hide'),"
                " start: document.getElementById('btnStart').style.display,"
                " stop: document.getElementById('btnStop').style.display})"
            )
            self.assertEqual(state["start"], "", state)
            self.assertEqual(state["stop"], "none", state)
            self.assertFalse(state["hidden"], "失败后应重新显示画面区占位提示")
            self.assertIn("开始连接", state["hint"], state)
            # 失败后还能重试：失败浮层上的「重新连接」必须真的再发一次 /offer
            page.click("#videoStatusRetry")
            page.wait_for_function("window.__offerRequests === 2", timeout=8000)
            browser.close()

        self.assertEqual(page_errors, [])


if __name__ == "__main__":
    unittest.main()
