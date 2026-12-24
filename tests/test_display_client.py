"""index.html display 大屏的媒体契约（Playwright + 假后端，自包含）。

覆盖 2026-12-11 的 display 方案：非 operator 页面（ShowAgent.role()==='display'）
不再走 operator 的 /offer 建会话/续接路径，而是：

* 从 ShowState 的 meeting.instance_id（或 /api/meeting/list 里 state=live 的第一条）
  解析当前会议实例；
* 用独立 RTCPeerConnection 只收，`/offer` body 固定
  {role:'display', meeting:<instance>, viewer_id:<id>}，**不带** new_session/resume；
* 不申请 media-ticket、不 attach 舞台位；多块屏都能拿到同一份 answer；
* 会议 closed 后停止并且不再重试。

假后端全部由页面内 init script 提供（假 WebSocket / 假 RTCPeerConnection / 假 fetch），
静态资源仍由本地 http.server 提供，不连 8010/8001/8002/18830。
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
    except Exception as exc:  # pragma: no cover - 环境无 playwright 时跳过
        raise unittest.SkipTest("playwright not installed") from exc


INIT_SCRIPT = r"""
(() => {
  const RealResponse = window.Response;
  const realFetch = window.fetch.bind(window);
  window.__offers = [];
  window.__tickets = [];
  window.__wsUrls = [];
  window.__hellos = [];
  window.__wss = [];
  window.__meetingsList = 0;
  window.__offerSeq = 0;
  window.__offerPlan = [];
  window.__offerHold = false;
  window.__offerPending = false;
  window.__offerAborts = 0;
  window.__offerRelease = null;
  window.__revision = 7;
  window.__meetingState = {instance_id: 'live-inst-1', state: 'live', running: true};

  const json = (payload, status) => new RealResponse(JSON.stringify(payload), {
    status: status || 200,
    headers: { 'Content-Type': 'application/json' },
  });
  const snapshot = () => ({
    revision: window.__revision,
    meeting: Object.assign({}, window.__meetingState),
    program: {}, captions: {}, audio: {}, display: {}, graphic: {}, avatar: {},
    stage: {}, lease: null,
  });

  class FakeWS extends EventTarget {
    constructor(url) {
      super();
      this.url = String(url);
      this.readyState = 0;
      window.__wsUrls.push(this.url);
      window.__wss.push(this);
      const display = this.url.indexOf('role=viewer') >= 0 || this.url.indexOf('role=display') >= 0;
      setTimeout(() => {
        if (this.readyState === 3) return;
        this.readyState = 1;
        this.onopen && this.onopen();
        if (!display) {
          // 舞台位已被别的页面占用：控制面拒绝，本页自动转为 display。
          setTimeout(() => {
            if (this.readyState >= 2) return;
            this.onmessage && this.onmessage({data: JSON.stringify({
              type: 'error',
              data: {message: '另一个舞台页正在控制；本页进入待命'},
            })});
            this.readyState = 3;
            this.onclose && this.onclose({code: 4008, reason: 'standby'});
          }, 0);
        } else {
          this.onmessage && this.onmessage({data: JSON.stringify({
            type: 'hello', data: {viewer: true, state: snapshot()},
          })});
        }
      }, 0);
    }
    send(payload) {
      try {
        const msg = JSON.parse(payload);
        if (msg && msg.type === 'hello') window.__hellos.push(msg.data || {});
      } catch (e) { /* ignore */ }
    }
    close(code, reason) {
      if (this.readyState === 3) return;
      this.readyState = 3;
      this.onclose && this.onclose({code: code || 1000, reason: reason || ''});
    }
  }
  FakeWS.CONNECTING = 0; FakeWS.OPEN = 1; FakeWS.CLOSING = 2; FakeWS.CLOSED = 3;
  window.WebSocket = FakeWS;

  window.__pushShowState = function (state) {
    if (state && state.meeting) window.__meetingState = Object.assign({}, state.meeting);
    if (state && typeof state.revision === 'number') window.__revision = state.revision;
    window.__wss.forEach(ws => {
      if (ws.readyState === 1 && ws.onmessage) {
        ws.onmessage({data: JSON.stringify({type: 'state', data: state})});
      }
    });
  };

  class FakePC extends EventTarget {
    constructor(config) {
      super();
      this.config = config;
      this.signalingState = 'stable';
      this.iceGatheringState = 'complete';
      this.connectionState = 'new';
      this.localDescription = null;
      this.transceivers = [];
      window.__pcs = window.__pcs || [];
      window.__pcs.push(this);
    }
    addTransceiver(kind, init) { this.transceivers.push({kind, init}); }
    async createOffer() {
      return {type: 'offer', sdp: 'v=0\r\no=fake 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'};
    }
    async setLocalDescription(desc) {
      this.signalingState = 'have-local-offer';
      this.localDescription = desc;
    }
    async setRemoteDescription(desc) {
      this.signalingState = 'stable';
      this.remoteDescription = desc;
    }
    close() {
      this.signalingState = 'closed';
      this.connectionState = 'closed';
    }
    emitTrack(kind, track, stream) {
      const evt = new window.Event('track');
      evt.track = track;
      evt.streams = stream ? [stream] : [];
      evt.kind = kind;
      this.dispatchEvent(evt);
    }
    setConnectionState(state) {
      this.connectionState = state;
      this.dispatchEvent(new window.Event('connectionstatechange'));
    }
  }
  window.RTCPeerConnection = FakePC;

  window.fetch = (url, opts) => {
    const target = String(url);
    if (target === '/offer') {
      const body = JSON.parse((opts && opts.body) || '{}');
      window.__offers.push(body);
      const seq = window.__offerSeq++;
      const ok = () => json({type: 'answer', sdp: 'v=0 fake answer', sessionid: 'display-sid-' + seq,
        viewer_instance: seq + 1, audio_owner: false});
      if (window.__offerHold) {
        window.__offerPending = true;
        return new Promise((resolve, reject) => {
          const abort = () => {
            window.__offerAborts += 1;
            window.__offerPending = false;
            reject(new DOMException('The operation was aborted.', 'AbortError'));
          };
          if (opts && opts.signal) {
            if (opts.signal.aborted) return abort();
            opts.signal.addEventListener('abort', abort, {once: true});
          }
          window.__offerRelease = () => {
            window.__offerPending = false;
            resolve(ok());
          };
        });
      }
      const status = window.__offerPlan.length ? window.__offerPlan.shift() : 200;
      if (status !== 200) return Promise.resolve(json({message: 'fixture offer failure'}, status));
      // 假后端接受 N 块屏：每次都返回可用的 answer（不限制第一个页面）。
      return Promise.resolve(ok());
    }
    if (target === '/api/meeting/list') {
      window.__meetingsList += 1;
      const live = String(window.__meetingState.state || '').toLowerCase() === 'live';
      return Promise.resolve(json({code: 0, data: {
        meetings: live ? [{instance_id: 'live-inst-1', state: 'live'}] : [],
        count: live ? 1 : 0,
      }}));
    }
    if (target === '/api/show/state') {
      return Promise.resolve(json(snapshot()));
    }
    if (target === '/api/show/media-ticket') {
      window.__tickets.push(JSON.parse((opts && opts.body) || '{}'));
      return Promise.resolve(json({code: 1, msg: 'display pages must not request a ticket'}, 403));
    }
    if (target === '/api/avatar') {
      return Promise.resolve(json({code: 0, data: {avatars: []}}));
    }
    if (target.indexOf('/api/programme') === 0) {
      return Promise.resolve(json({code: 0, data: {voice: ''}}));
    }
    return realFetch(url, opts);
  };
})();
"""


class _StaticPageServer(unittest.TestCase):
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

    def _open_page(self, browser, extra_init=None):
        page = browser.new_page()
        page.add_init_script(INIT_SCRIPT)
        if extra_init:
            page.add_init_script(extra_init)
        self._errors = getattr(self, "_errors", [])
        page.on("pageerror", lambda e: self._errors.append(str(e)))
        page.goto(self.base_url + "/index.html?show_control=1", wait_until="domcontentloaded")
        return page

    def _wait_display(self, page):
        page.wait_for_function(
            "() => window.ShowAgent && window.ShowAgent.role && window.ShowAgent.role() === 'display'",
            timeout=8000,
        )
        page.wait_for_function(
            "() => window.__offers.length >= 1", timeout=8000,
        )


class DisplayMediaContractTest(_StaticPageServer):
    def test_display_joins_programme_without_stage_attach(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            self._wait_display(page)

            body = page.evaluate("window.__offers[0]")
            self.assertEqual(body.get("role"), "display")
            self.assertEqual(body.get("meeting"), "live-inst-1")
            self.assertTrue(body.get("viewer_id"), "display /offer 必须带 viewer_id")
            self.assertNotIn("new_session", body)
            self.assertNotIn("resume", body)
            self.assertNotIn("refaudio", body)
            self.assertTrue(body.get("sdp"))

            # 没有走 operator 路径：pc 仍是空，独立 displayPc 在。
            self.assertIsNone(page.evaluate("pc"))
            self.assertTrue(page.evaluate("typeof displayPc !== 'undefined' && displayPc !== null"))
            # 没有申请 media-ticket。
            self.assertEqual(page.evaluate("window.__tickets.length"), 0)
            # 从 /api/meeting/list 解析了 live 实例（ShowState 未带 instance_id）。
            self.assertGreaterEqual(page.evaluate("window.__meetingsList"), 1)
            # display 屏不出声。
            self.assertTrue(page.evaluate("document.getElementById('audio').muted"))
            # hello 声明了 viewer/display，控制面回 hello viewer 后才转 display。
            hellos = page.evaluate("window.__hellos")
            self.assertTrue(hellos, "viewer WS 打开后必须发 hello")
            self.assertTrue(hellos[-1].get("viewer"))
            self.assertTrue(hellos[-1].get("display"))
            self.assertEqual(hellos[-1].get("role"), "display")
            # 只有控制面 WS 的两段（stage 被拒 → viewer），没有额外的 stage 媒体。
            self.assertEqual(page.evaluate("window.__pcs.length"), 1)
            # 合法 offer 恰好发出一次，并已安装服务端 answer；display 保持静音。
            self.assertEqual(page.evaluate("window.__offers.length"), 1)
            self.assertEqual(page.evaluate("window.__pcs[0].localDescription.type"), "offer")
            self.assertEqual(page.evaluate("window.__pcs[0].remoteDescription.type"), "answer")
            self.assertEqual(page.evaluate("displayAnswer.sessionid"), "display-sid-0")
            self.assertTrue(page.evaluate("document.getElementById('audio').muted"))
            self.assertIsNone(page.evaluate("window.__kunyuDisplayStop || null"))
            self.assertEqual(self._errors, [])
            browser.close()

    def test_display_offer_failure_cleans_up_and_retries_once(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            # 第一次 /offer 返回 404；页面应关闭旧 PC、退避一次后重连并安装 answer。
            page = self._open_page(browser, "window.__offerPlan = [404];")
            page.wait_for_function("() => window.__offers.length >= 1", timeout=8000)
            page.wait_for_function(
                "() => window.__kunyuDisplayStop && window.__kunyuDisplayStop.reason === 'display-offer-failed'",
                timeout=5000,
            )
            self.assertTrue(page.evaluate(
                "() => window.__pcs.length === 1 && window.__pcs[0].signalingState === 'closed'"
            ))
            self.assertIsNone(page.evaluate("displayPc"))
            self.assertEqual(page.evaluate("window.__offers.length"), 1)

            page.wait_for_function(
                "() => window.__offers.length >= 2 && !!displayAnswer", timeout=8000,
            )
            self.assertEqual(page.evaluate("window.__offers.length"), 2)
            self.assertTrue(page.evaluate(
                "() => window.__pcs.length === 2 && window.__pcs[0].signalingState === 'closed'"
            ))
            self.assertEqual(page.evaluate("window.__pcs[1].remoteDescription.type"), "answer")
            self.assertEqual(page.evaluate("displayAnswer.sessionid"), "display-sid-1")
            self.assertEqual(page.evaluate("window.__offers[1].role"), "display")
            self.assertTrue(page.evaluate("document.getElementById('audio').muted"))
            # 成功后不再额外重试。
            page.wait_for_timeout(500)
            self.assertEqual(page.evaluate("window.__offers.length"), 2)
            self.assertEqual(self._errors, [])
            browser.close()

    def test_display_meeting_change_aborts_inflight_offer_and_reconnects(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser, "window.__offerHold = true;")
            page.wait_for_function(
                "() => window.__offers.length === 1 && window.__offerPending === true", timeout=8000,
            )
            first_meeting = page.evaluate("window.__offers[0].meeting")
            self.assertEqual(first_meeting, "live-inst-1")
            self.assertTrue(page.evaluate("!!displayPc && !displayAnswer"))

            # 切到新会议实例：旧在途 /offer 必须被 abort，旧 PC 关闭，再重连新实例。
            page.evaluate(
                "window.__pushShowState({revision: 8, program: {}, avatar: {}, captions: {}, display: {}, "
                "meeting: {instance_id: 'live-inst-2', state: 'live', running: true}})"
            )
            page.wait_for_function(
                "() => window.__kunyuDisplayStop && window.__kunyuDisplayStop.reason === 'meeting-changed'",
                timeout=5000,
            )
            self.assertEqual(page.evaluate("window.__offerAborts"), 1)
            self.assertIsNone(page.evaluate("displayPc"))
            self.assertTrue(page.evaluate("window.__pcs[0].signalingState === 'closed'"))
            page.evaluate("window.__offerHold = false")

            page.wait_for_function(
                "() => window.__offers.length >= 2 && !!displayAnswer", timeout=8000,
            )
            self.assertEqual(page.evaluate("window.__offers.length"), 2)
            self.assertEqual(page.evaluate("window.__offers[1].meeting"), "live-inst-2")
            self.assertEqual(page.evaluate("window.__pcs[1].remoteDescription.type"), "answer")
            self.assertEqual(page.evaluate("displayAnswer.sessionid"), "display-sid-1")
            page.wait_for_timeout(500)
            self.assertEqual(page.evaluate("window.__offers.length"), 2)
            self.assertEqual(self._errors, [])
            browser.close()

    def test_second_display_gets_its_own_answer(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            first = self._open_page(browser)
            second = self._open_page(browser)
            self._wait_display(first)
            self._wait_display(second)

            one = first.evaluate("window.__offers[0]")
            two = second.evaluate("window.__offers[0]")
            self.assertEqual(one.get("role"), "display")
            self.assertEqual(two.get("role"), "display")
            self.assertEqual(one.get("meeting"), "live-inst-1")
            self.assertEqual(two.get("meeting"), "live-inst-1")
            self.assertNotEqual(one.get("viewer_id"), two.get("viewer_id"),
                                "两块屏的 viewer_id 必须不同（同一标签页才复用）")
            # 假后端允许 N 次 answer：两块屏都真的加入了节目，不需要抢舞台位。
            self.assertEqual(first.evaluate("typeof displayPc !== 'undefined' && displayPc !== null"), True)
            self.assertEqual(second.evaluate("typeof displayPc !== 'undefined' && displayPc !== null"), True)
            self.assertIsNone(first.evaluate("pc"))
            self.assertIsNone(second.evaluate("pc"))
            browser.close()

    def test_meeting_closed_stops_display_and_stops_retrying(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            self._wait_display(page)
            offers_before = page.evaluate("window.__offers.length")

            page.evaluate(
                "window.__pushShowState({revision: 8, program: {}, avatar: {}, captions: {}, meeting: "
                "{instance_id: 'live-inst-1', state: 'closed', running: false}})"
            )
            page.wait_for_function(
                "() => window.__kunyuDisplayStop && window.__kunyuDisplayStop.reason === 'meeting-closed'",
                timeout=5000,
            )
            page.wait_for_function("() => displayPc === null", timeout=3000)

            # 会议结束后 watcher/退避都不能再发起新 offer。
            page.wait_for_timeout(4000)
            self.assertEqual(page.evaluate("window.__offers.length"), offers_before)
            self.assertEqual(page.evaluate("window.__tickets.length"), 0)
            self.assertEqual(self._errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
