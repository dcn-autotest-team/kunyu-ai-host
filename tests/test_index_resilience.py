"""index.html 断线韧性回归测试（独立假后端，不依赖真实 8010/渲染服务）。

覆盖两条目标契约：
1. 冷启动首连自动重试：`everConnected=false` 时 `/offer` 的临时失败（HTTP 503 /
   TypeError）必须无人工点击自动补发；`coldReconnectTries` 计数并在成功后归零；
   终端错误（409 / 「同一时间只允许一个页面」「已有会议」）不得自动重试。
2. 同源媒体重连节奏：`retryStageMedia` 在已有 liveSid 的 HTTPS 路由上，快重试之后
   的退避探测间隔必须 ≤10s（旧实现为 60s）。用 `setTimeout` 实参观察，不等真实钟。

本文件只做黑盒/内部函数断言，不改产品代码；契约未实现时如实失败并点名缺失的
全局变量或函数。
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


# 假后端：/offer 按 window.__offerPlan 依次返回失败（status/body）或成功 answer；
# 其余只读接口给小 JSON，未知 URL 才回落到静态服务器。
INIT_SCRIPT = r"""
(() => {
  const RealResponse = window.Response;
  const realFetch = window.fetch.bind(window);
  window.__pcs = [];
  window.__dcs = [];
  window.__offers = [];
  window.__offerPlan = window.__offerPlan || [];

  const json = (payload, headers) => new RealResponse(JSON.stringify(payload), {
    status: 200,
    headers: Object.assign({ 'Content-Type': 'application/json' }, headers || {}),
  });

  class FakeDataChannel extends EventTarget {
    constructor() {
      super();
      this.label = 'chat';
      window.__dcs.push(this);
    }
    close() {}
    emit(payload) {
      this.dispatchEvent(new MessageEvent('message', {
        data: JSON.stringify(payload),
      }));
    }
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
    async setRemoteDescription(desc) {
      this.signalingState = 'stable';
      this.remoteDescription = desc;
    }
    createDataChannel() { return new FakeDataChannel(); }
    async getStats() { return new Map(); }
    close() {
      this.signalingState = 'closed';
      this.connectionState = 'closed';
    }
    setConnectionState(state) {
      this.connectionState = state;
      this.dispatchEvent(new Event('connectionstatechange'));
    }
  }
  window.RTCPeerConnection = FakePC;

  window.fetch = (url, opts) => {
    const target = String(url);
    if (target === '/offer') {
      const seq = window.__offers.length;
      window.__offers.push({ at: performance.now(), body: (opts && opts.body) || '' });
      const step = (window.__offerPlan || []).shift();
      if (step) {
        if (step.type === 'throw') {
          return Promise.reject(new TypeError('Failed to fetch'));
        }
        return Promise.resolve(new RealResponse(step.body || '', {
          status: step.status || 500,
          headers: { 'Content-Type': 'application/json' },
        }));
      }
      return Promise.resolve(json({
        type: 'answer', sdp: 'v=0 fake answer', sessionid: 'sid-' + seq,
      }));
    }
    if (target === '/api/programme') {
      return Promise.resolve(json({ code: 0, data: { voice: '' } }));
    }
    if (target === '/api/avatar') {
      return Promise.resolve(json({ code: 0, data: { avatars: [] } }));
    }
    return realFetch(url, opts);
  };
})();
"""


class _StagePageServer(unittest.TestCase):
    """只读静态页服务器；每个测试自己开/关 Chromium。"""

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

    def _open_page(self, browser, offer_plan=None):
        page = browser.new_page()
        page.add_init_script("window.__offerPlan = %s;" % json.dumps(offer_plan or []))
        page.add_init_script(INIT_SCRIPT)
        page.on("pageerror", lambda e: None)
        page.goto(self.base_url + "/index.html", wait_until="domcontentloaded")
        return page


def _connected(page, timeout=10000):
    """把最近一次成功协商的假 pc 置为 connected，等页面状态跟上。"""
    page.wait_for_function(
        "window.__pcs.length > 0 && typeof sessionid !== 'undefined'"
        " && sessionid && sessionid.indexOf('sid-') === 0",
        timeout=timeout,
    )
    page.evaluate("window.__pcs[window.__pcs.length - 1].setConnectionState('connected')")
    page.wait_for_function("connState === 'connected'", timeout=timeout)


class IndexResilienceTest(_StagePageServer):
    """首连重试 / 终端不重试 / 同源媒体退避 / 后台停帧看门狗。"""

    def test_cold_retry_transient(self):
        """冷启动 /offer 连续 503 后必须自动补发；计数器存在且成功后归零。"""
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = self._open_page(browser, offer_plan=[
                    {"status": 503},
                    {"status": 503},
                ])
                self.assertEqual(
                    page.evaluate("typeof coldReconnectTries"), "number",
                    "契约缺失：web/index.html 没有全局 coldReconnectTries 计数器",
                )
                page.click("#btnStart")
                page.wait_for_function(
                    "window.__offers.length >= 2", timeout=10000,
                )
                self.assertGreaterEqual(
                    page.evaluate("coldReconnectTries"), 1,
                    "冷启动失败后 coldReconnectTries 未累加",
                )
                page.wait_for_function(
                    "window.__offers.length >= 3", timeout=10000,
                )
                _connected(page)
                self.assertEqual(
                    page.evaluate("typeof markStageLive"), "function",
                    "契约缺失：index.html 缺少 markStageLive（重试预算归零点）",
                )
                # 实现把「成功连上」定义为真正出画（markStageLive）；这里不造
                # canvas 帧，直接把首帧条件置真后调用该函数验证归零逻辑。
                page.evaluate(
                    "() => { _sawRemoteFrame = true; _answerAppliedAt = performance.now();"
                    " drivingState = 'opening'; markStageLive(); }"
                )
                self.assertEqual(
                    page.evaluate("coldReconnectTries"), 0,
                    "连接成功后 coldReconnectTries 必须归零",
                )
                self.assertGreaterEqual(
                    page.evaluate("window.__offers.length"), 3,
                    "两次 503 后应无人工点击补发第三次 /offer",
                )
            finally:
                browser.close()

    def test_cold_retry_terminal_stops(self):
        """409 与「同一时间只允许一个页面」消息都属于终端错误，不得自动重试。"""
        from playwright.sync_api import sync_playwright

        variants = [
            (409, '{"code": 1, "msg": "同一时间只允许一个页面已连接"}'),
            (200, '{"code": 1, "msg": "同一时间只允许一个页面已连接"}'),
        ]
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                for status, body in variants:
                    page = self._open_page(browser, offer_plan=[
                        {"status": status, "body": body},
                    ])
                    self.assertEqual(
                        page.evaluate("typeof coldReconnectTries"), "number",
                        "契约缺失：web/index.html 没有全局 coldReconnectTries 计数器",
                    )
                    page.click("#btnStart")
                    page.wait_for_function(
                        "window.__offers.length >= 1", timeout=5000,
                    )
                    page.wait_for_timeout(3500)
                    self.assertEqual(
                        page.evaluate("window.__offers.length"), 1,
                        "终端错误（HTTP %d / 会话占用）后仍自动补发了 /offer" % status,
                    )
                    self.assertLessEqual(
                        page.evaluate("coldReconnectTries"), 1,
                        "终端错误不应计入冷启动自动重试",
                    )
                    page.close()
            finally:
                browser.close()

    def test_stage_media_backoff_probe_capped(self):
        """HTTPS 同源路由退避探测间隔 ≤10s（旧实现 60010ms），不等真实 60s。"""
        from playwright.sync_api import sync_playwright

        expression = r"""
        (() => {
          if (typeof retryStageMedia !== 'function' || typeof httpsStageRoute === 'undefined') {
            return {missing: true};
          }
          const record = [];
          const real = window.setTimeout;
          window.setTimeout = function (fn, ms) {
            record.push(Number(ms));
            return real.call(window, fn, ms);
          };
          try {
            window.ShowAgent = Object.assign({}, window.ShowAgent || {}, {
              supportsMediaResume: true,
              mediaAvailable: () => true,
              mediaGrantEpoch: () => 1,
              mediaTicket: async () => 'ticket',
            });
            window.KunyuStageMedia = Object.assign({}, window.KunyuStageMedia || {}, {
              supported: () => true,
              open: () => ({ close() {} }),
            });
            manualDisconnect = false;
            httpsStageRoute = {liveSid: 'sid-live', attempts: [], pending: false, standby: false};
            // 第一次：无历史尝试 → 快速重试
            retryStageMedia(connectSeq, null, false);
            const firstDelay = record.length ? record[record.length - 1] : null;
            record.length = 0;
            // 已有 3 次尝试 → 契约要求退避探测 ≤10s
            const t = performance.now();
            httpsStageRoute.attempts = [t - 1000, t - 500, t - 100];
            retryStageMedia(connectSeq, null, false);
            const probeDelay = record.length ? record[record.length - 1] : null;
            return {missing: false, firstDelay, probeDelay};
          } finally {
            window.setTimeout = real;
          }
        })()
        """
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = self._open_page(browser)
                result = page.evaluate(expression)
                if result.get("missing"):
                    self.fail("契约缺失：index.html 缺少 retryStageMedia 或 httpsStageRoute")
                self.assertIsNotNone(
                    result["firstDelay"],
                    "retryStageMedia 未排定任何定时器（守卫提前返回或依赖了未模拟状态）",
                )
                self.assertLessEqual(
                    result["firstDelay"], 3000,
                    "首轮重试应快速（≤3s），实际 %sms" % result["firstDelay"],
                )
                self.assertIsNotNone(
                    result["probeDelay"],
                    "已有 3 次尝试后 retryStageMedia 未排定退避探测",
                )
                self.assertLessEqual(
                    result["probeDelay"], 10000,
                    "退避探测间隔 %sms 超过 10s 上限（旧实现约 60010ms）"
                    % result["probeDelay"],
                )
            finally:
                browser.close()

if __name__ == "__main__":
    unittest.main()
