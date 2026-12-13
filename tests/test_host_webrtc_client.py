"""host.html 连接信令回归测试。

复现场景：第一次 /offer 的 HTTP 响应已经回来、但 resp.json() 还没解析完时，
用户关闭画面并「重新打开」。旧代码在解析完后用全局 pc 做
setRemoteDescription(answer)，此时 pc 已换成新连接且处于 stable，Chrome 报：
    Failed to set remote answer sdp: Called in wrong state: stable

用假 RTCPeerConnection + 可控 json() 延迟驱动页面，不需要真实模型和 GPU。
"""
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def _playwright_or_skip():
    try:
        import playwright.sync_api  # noqa: F401
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest("playwright not installed") from exc


INIT_SCRIPT = r"""
(() => {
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
      this.dispatchEvent(new Event('signalingstatechange'));
    }
  }
  window.RTCPeerConnection = FakePC;

  // /offer 响应立即回来，但 body 解析故意变慢：
  // 第一次 900ms，第二次 100ms。这样旧 answer 会在新连接 stable 后才被应用。
  const makeResp = (payload, jsonDelay) => ({
    ok: true,
    status: 200,
    json: () => new Promise(resolve => setTimeout(() => resolve(payload), jsonDelay)),
    text: () => new Promise(resolve => setTimeout(() => resolve(JSON.stringify(payload)), jsonDelay)),
  });

  window.fetch = (url, opts) => {
    const target = String(url);
    if (target.indexOf('/offer') >= 0) {
      const seq = offerSeq++;
      window.__offerRequests.push({ seq, at: Date.now() });
      const delay = seq === 0 ? 900 : 100;
      return Promise.resolve(makeResp(
        { type: 'answer', sdp: 'v=0 fake answer', sessionid: 'sid-' + seq }, delay));
    }
    return Promise.resolve(makeResp({ code: 0, msg: 'ok', data: {} }, 0));
  };
})();
"""


class HostSignalingTest(unittest.TestCase):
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

    def test_retry_during_json_parse_ignores_late_answer(self):
        from playwright.sync_api import sync_playwright

        page_errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(INIT_SCRIPT)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(self.base_url + "/host.html", wait_until="domcontentloaded")
            # 第一次连接：等 /offer 已发出、但 json() 还在解析
            page.evaluate("void connect()")
            page.wait_for_function("window.__offerRequests.length === 1")
            page.wait_for_timeout(150)
            # 关闭并重新打开：旧 answer 尚未被应用
            page.evaluate("retryOpen()")
            page.wait_for_function(
                "window.__pcs.length >= 2 && window.__offerRequests.length >= 2"
                " && window.__pcs[window.__pcs.length - 1].remoteCalls === 1"
            )
            page.wait_for_timeout(1100)  # 等第一次的 json() 迟到结果
            pcs = page.evaluate(
                "window.__pcs.map(p => ({state: p.signalingState, remoteCalls: p.remoteCalls}))"
            )
            browser.close()

        newer = [pc for pc in pcs if pc["remoteCalls"]]
        self.assertTrue(newer, pcs)
        # 新连接只接受自己的一条 answer；旧连接一条都不该收到
        self.assertEqual(sum(pc["remoteCalls"] for pc in pcs), 1, pcs)
        self.assertEqual(pcs[0]["remoteCalls"], 0, "旧 pc 不应收到 answer")
        self.assertEqual(pcs[-1]["state"], "stable", pcs)
        self.assertEqual(page_errors, [])


PENDING_OFFER_INIT_SCRIPT = r"""
(() => {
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
      this.signalingState = 'stable';
      this.remoteDescription = desc;
    }
    createDataChannel() { return new FakeDataChannel(); }
    close() {
      this.signalingState = 'closed';
      this.connectionState = 'closed';
      this.dispatchEvent(new Event('signalingstatechange'));
    }
  }
  window.RTCPeerConnection = FakePC;

  const okResp = payload => new Response(JSON.stringify(payload), {
    status: 200, headers: { 'Content-Type': 'application/json' }
  });

  // /offer 永远不返回：模拟服务端建会话很慢，用户等不及点了「关闭画面」。
  window.fetch = (url, opts) => {
    const target = String(url);
    if (target.indexOf('/offer') >= 0) {
      window.__offerRequests.push({ at: Date.now() });
      return new Promise(() => {});
    }
    return Promise.resolve(okResp({ code: 0, msg: 'ok', data: {} }));
  };
})();
"""


LOSS_INIT_SCRIPT = r"""
(() => {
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
      this.signalingState = 'stable';
      this.remoteDescription = desc;
    }
    createDataChannel() { return new FakeDataChannel(); }
    close() {
      this.signalingState = 'closed';
      this.connectionState = 'closed';
      this.dispatchEvent(new Event('signalingstatechange'));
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

  window.fetch = (url, opts) => {
    const target = String(url);
    if (target.indexOf('/offer') >= 0) {
      const seq = window.__offerRequests.length;
      window.__offerRequests.push({ at: Date.now() });
      return Promise.resolve(okResp(
        { type: 'answer', sdp: 'v=0 fake answer', sessionid: 'sid-' + seq }));
    }
    return Promise.resolve(okResp({ code: 0, msg: 'ok', data: {} }));
  };
})();
"""


class HostConnectionLossTest(unittest.TestCase):
    """画面建立后底层连接 failed，页面不能继续装作「画面已打开」。

    旧代码没有任何 connectionstatechange 处理：pc 挂在 failed 且不清空，
    stage 仍停在 live，视频停在最后一帧，角标继续写「画面已打开」。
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

    def test_failed_connection_returns_to_retry_state(self):
        from playwright.sync_api import sync_playwright

        page_errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(LOSS_INIT_SCRIPT)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(self.base_url + "/host.html", wait_until="domcontentloaded")
            page.evaluate("void connect()")
            page.wait_for_function("typeof sessionid !== 'undefined' && sessionid === 'sid-0'")
            # 首帧到达（伪造成 live），随后底层连接失败
            page.evaluate("markStageLive()")
            self.assertEqual(page.evaluate("stagePhase"), "live")
            page.evaluate("window.__pcs[0].setConnectionState('failed')")
            page.wait_for_function("stagePhase === 'error'", timeout=3000)
            state = page.evaluate(
                "({sid: sessionid, retry: getComputedStyle(document.getElementById('videoStatusRetry')).display,"
                " badge: document.getElementById('sessionBadgeText').textContent})"
            )
            self.assertIsNone(state["sid"], state)
            self.assertNotEqual(state["retry"], "none", state)
            self.assertEqual(state["badge"], "画面没有打开", state)
            # 重新连接可用：第二次 /offer 必须发出去
            page.evaluate("retryOpen()")
            page.wait_for_function("window.__offerRequests.length === 2", timeout=4000)
            browser.close()

        self.assertEqual(len(page_errors), 0, page_errors)


class HostCancelWhileConnectingTest(unittest.TestCase):
    """连接中（/offer 未返回）点「关闭画面」后，必须能马上再点「连接画面」。

    旧代码 disconnect() 只递增 frameGen、不释放 connecting 锁；在途 connect()
    的 finally 又因为代次不一致而跳过，结果按钮永久停在禁用 +「正在打开…」，
    再点 connect() 在第一行 if (connecting) return 处直接返回，只能刷新页面。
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

    def test_close_during_connecting_then_reopen(self):
        from playwright.sync_api import sync_playwright

        page_errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(PENDING_OFFER_INIT_SCRIPT)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.goto(self.base_url + "/host.html", wait_until="domcontentloaded")
            page.evaluate("void connect()")
            page.wait_for_function("window.__offerRequests.length === 1")
            # 服务端还没回 answer，用户点了「关闭画面」
            page.click("#btnDisconnect")
            state = page.evaluate(
                "({phase: stagePhase, connecting, disabled: document.getElementById('btnConnect').disabled,"
                " text: document.getElementById('btnConnect').innerText.trim()})"
            )
            self.assertEqual(state["phase"], "idle", state)
            self.assertFalse(state["disabled"], "关闭画面后「连接画面」按钮必须恢复可点")
            self.assertIn("连接画面", state["text"], state)
            # 再点「连接画面」：必须真的开始第二次连接
            page.evaluate("void connect()")
            page.wait_for_function("window.__offerRequests.length === 2", timeout=4000)
            browser.close()

        self.assertEqual(len(page_errors), 0, page_errors)


if __name__ == "__main__":
    unittest.main()
