"""Fast first-connection checks for web/host.html.

Regression background (2026-12-06): production offer negotiation took
0.54-5.02s. The page waited up to 5000ms for ICE gathering (public STUN was
unreachable on the LAN) and then up to 1200ms for the voice library.

Since 2026-12-08 the host page no longer owns a voice picker: 主题音色统一由
编导台「节目设置」（/api/programme）管理，`/offer` 不传 `refaudio`，也不
等待音色库。These tests pin that the offer still goes out fast, carries no
per-page voice, and that the page only *displays* the programme voice.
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
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest("playwright not installed") from exc


def _init_script(legacy_voice: str, programme_delay_ms: int,
                 programme_voice: str = "", default_voice: str = "zh_meet_m01") -> str:
    return r"""
(() => {
  const LEGACY = %s;
  const PROGRAMME_DELAY = %d;
  const PROGRAMME_VOICE = %s;
  const DEFAULT_VOICE = %s;
  try {
    if (LEGACY) localStorage.setItem('kunyu_host_voice_v1', LEGACY);
    else localStorage.removeItem('kunyu_host_voice_v1');
  } catch (e) {}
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
      // Never completes: the page must cap the wait instead of blocking.
      this.iceGatheringState = 'gathering';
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

  const jsonResp = (payload, delay) => ({
    ok: true, status: 200,
    json: () => new Promise(resolve => setTimeout(() => resolve(payload), delay)),
    text: () => new Promise(resolve => setTimeout(() => resolve(JSON.stringify(payload)), delay)),
  });

  window.fetch = (url, opts) => {
    const target = String(url);
    if (target.indexOf('/offer') >= 0) {
      let body = {};
      try { body = JSON.parse((opts && opts.body) || '{}'); } catch (e) {}
      window.__offerRequests.push({ at: performance.now(), body });
      return Promise.resolve(jsonResp(
        { type: 'answer', sdp: 'v=0 fake answer', sessionid: 'sid-0',
          voice: PROGRAMME_VOICE || DEFAULT_VOICE }, 0));
    }
    if (target.indexOf('/api/programme') >= 0) {
      return Promise.resolve(jsonResp(
        { code: 0, data: { version: 1, voice: PROGRAMME_VOICE,
                           default_voice: DEFAULT_VOICE, updated_at: 0 } },
        PROGRAMME_DELAY));
    }
    return Promise.resolve(jsonResp({ code: 0, msg: 'ok', data: {} }, 0));
  };
})();
""" % (json.dumps(legacy_voice), int(programme_delay_ms),
       json.dumps(programme_voice), json.dumps(default_voice))


class HostFastConnectTest(unittest.TestCase):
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

    def _run(self, legacy_voice="", programme_delay_ms=0,
             programme_voice="", default_voice="zh_meet_m01"):
        from playwright.sync_api import sync_playwright
        errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(_init_script(
                legacy_voice, programme_delay_ms, programme_voice, default_voice))
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(self.base_url + "/host.html", wait_until="domcontentloaded")
            page.evaluate(
                "() => { window.__start = performance.now(); void connect(); }")
            page.wait_for_function("window.__offerRequests.length === 1", timeout=8000)
            result = page.evaluate(
                "() => ({at: window.__offerRequests[0].at, start: window.__start,"
                " body: window.__offerRequests[0].body,"
                " ice: window.__pcs[0].iceGatheringState,"
                " legacy: (() => { try { return localStorage.getItem('kunyu_host_voice_v1') || ''; }"
                " catch (e) { return ''; } })()})")
            browser.close()
        self.assertEqual(errors, [])
        return result, (result["at"] - result["start"])

    def test_offer_carries_no_voice_and_does_not_wait_for_programme(self):
        # /api/programme 慢 2.5s：连接不能被它拖住（音色由服务端读设置）。
        result, elapsed = self._run(
            programme_delay_ms=2500, programme_voice="zh_spark_yanglan")
        self.assertLess(elapsed, 1200, result)
        self.assertNotIn("refaudio", result["body"], result)
        self.assertNotIn("new_session", result["body"], result)
        self.assertEqual(result["ice"], "gathering", result)

    def test_programme_voice_is_displayed_read_only(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(_init_script("", 0, "zh_spark_yanglan", "zh_meet_m01"))
            page.goto(self.base_url + "/host.html", wait_until="domcontentloaded")
            page.wait_for_function(
                "document.getElementById('hostVoiceApplied').textContent.indexOf('zh_spark_yanglan') >= 0",
                timeout=8000)
            info = page.evaluate(
                "() => ({text: document.getElementById('hostVoiceApplied').textContent,"
                " title: document.getElementById('hostVoiceApplied').title,"
                " hasSelect: !!document.getElementById('hostVoice')})")
            browser.close()
        self.assertFalse(info["hasSelect"], info)          # 主持页不再自带音色下拉
        self.assertEqual(info["text"], "zh_spark_yanglan", info)
        self.assertIn("节目设置", info["title"], info)

    def test_legacy_saved_voice_is_ignored_and_cleared(self):
        result, _ = self._run(legacy_voice="yanwh")
        # 旧版自存音色不再进入 /offer；读到就清掉，避免下次又被误用。
        self.assertNotIn("refaudio", result["body"], result)
        self.assertEqual(result["legacy"], "", result)

    def test_index_page_gets_same_lan_ice_fast_path(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(self.base_url + "/index.html", wait_until="domcontentloaded")
            info = page.evaluate(
                "() => ({cap: iceGatherMaxMs(),"
                " lan: isPrivateLanHost('192.168.41.150'),"
                " pub: isPrivateLanHost('8.8.8.8'),"
                " local: isPrivateLanHost('localhost')})")
            browser.close()
        self.assertEqual(info["cap"], 600, info)      # served from 127.0.0.1
        self.assertTrue(info["lan"], info)
        self.assertFalse(info["pub"], info)
        self.assertTrue(info["local"], info)


if __name__ == "__main__":
    unittest.main()
