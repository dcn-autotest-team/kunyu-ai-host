"""Fast first-connection checks for web/host.html.

Regression background (2026-12-06): production offer negotiation took
0.54-5.02s. The page waited up to 5000ms for ICE gathering (public STUN was
unreachable on the LAN) and then up to 1200ms for /api/host/voices, even when a
voice was already saved in localStorage. These tests use a FakePC whose ICE
gathering never completes and a deliberately slow voices endpoint, and assert
the offer goes out with the saved voice without either long wait.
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


def _init_script(saved_voice: str, voice_delay_ms: int) -> str:
    return r"""
(() => {
  const SAVED = %s;
  const VOICE_DELAY = %d;
  try {
    if (SAVED) localStorage.setItem('kunyu_host_voice_v1', SAVED);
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
        { type: 'answer', sdp: 'v=0 fake answer', sessionid: 'sid-0' }, 0));
    }
    if (target.indexOf('/api/host/voices') >= 0) {
      return Promise.resolve(jsonResp(
        { code: 0, data: { default: 'zh_meet_m01', voices: [
          'zh_meet_m01', 'zh_meet_m02', 'zh_spark_nezha', 'yanwh', 'lele'],
          uploaded_voices: [
            { name: 'zh_meet_m01', consent: 'consent_seed_aishell_1' },
            { name: 'zh_spark_nezha', consent: 'consent_user_spark_1' },
            { name: 'yanwh', consent: 'consent_v1' },
          ] } },
        VOICE_DELAY));
    }
    return Promise.resolve(jsonResp({ code: 0, msg: 'ok', data: {} }, 0));
  };
})();
""" % (json_quote(saved_voice), int(voice_delay_ms))


def json_quote(value: str) -> str:
    import json
    return json.dumps(value)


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

    def _run(self, saved_voice, voice_delay_ms):
        from playwright.sync_api import sync_playwright
        result = {}
        errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(_init_script(saved_voice, voice_delay_ms))
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(self.base_url + "/host.html", wait_until="domcontentloaded")
            page.evaluate(
                "() => { window.__start = performance.now(); void connect(); }")
            page.wait_for_function("window.__offerRequests.length === 1", timeout=8000)
            result = page.evaluate(
                "() => ({at: window.__offerRequests[0].at, start: window.__start,"
                " body: window.__offerRequests[0].body,"
                " ice: window.__pcs[0].iceGatheringState,"
                " saved: (() => { try { return localStorage.getItem('kunyu_host_voice_v1') || ''; }"
                " catch (e) { return ''; } })()})")
            browser.close()
        self.assertEqual(errors, [])
        return result, (result["at"] - result["start"])

    def test_saved_slow_voice_is_migrated_and_offer_uses_fast_voice(self):
        result, elapsed = self._run("yanwh", 2500)
        # 600ms ICE cap; a saved voice must not add the 250ms voice wait.
        self.assertLess(elapsed, 1200, result)
        # yanwh is below realtime: one-time migration to the male m01 voice.
        self.assertEqual(result["saved"], "zh_meet_m01", result)
        self.assertEqual(result["body"].get("refaudio"), "zh_meet_m01", result)
        self.assertEqual(result["ice"], "gathering", result)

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

    def test_voice_speed_helpers(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(self.base_url + "/host.html", wait_until="domcontentloaded")
            info = page.evaluate(
                "() => ({slowYanwh: hostVoiceIsSlow('yanwh'),"
                " slowLele: hostVoiceIsSlow('lele'),"
                " slowM01: hostVoiceIsSlow('zh_meet_m01'),"
                " fast: FAST_HOST_VOICES, migrate: VOICE_MIGRATIONS})")
            browser.close()
        self.assertTrue(info["slowYanwh"], info)
        self.assertTrue(info["slowLele"], info)
        self.assertFalse(info["slowM01"], info)
        self.assertIn("zh_meet_m01", info["fast"], info)
        self.assertEqual(info["migrate"].get("yanwh"), "zh_meet_m01", info)
        self.assertEqual(info["migrate"].get("zh_meet_m02"), "zh_meet_m01", info)

    def test_clone_voice_options_are_marked_internal_test_only(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(_init_script("", 0))
            page.goto(self.base_url + "/host.html", wait_until="domcontentloaded")
            page.evaluate("() => loadHostVoices()")
            page.wait_for_function(
                "document.getElementById('hostVoice').dataset.loaded === '1'", timeout=8000)
            texts = page.eval_on_selector_all(
                "#hostVoice option",
                "els => els.map(e => ({v: e.value, t: e.textContent}))")
            browser.close()
        by_name = {item["v"]: item["t"] for item in texts}
        self.assertIn("内部测试·禁商用", by_name["zh_spark_nezha"], by_name)
        self.assertIn("内部测试·禁商用", by_name["yanwh"], by_name)
        self.assertNotIn("内部测试", by_name["zh_meet_m01"], by_name)

    def test_first_visitor_waits_at_most_250ms_for_voice_list(self):
        result, elapsed = self._run("", 2500)
        # 600ms cap + 250ms voice cap (the old code used 5000 + 1200).
        self.assertLess(elapsed, 1400, result)
        self.assertFalse(result["body"].get("refaudio"), result)


if __name__ == "__main__":
    unittest.main()
