"""index.html 语音输入回归测试。

页面新增「语音输入」：浏览器麦克风录音 → WebSocket /api/asr 整段转写 →
填进输入框 → 勾了「语音自动发送」就直接 POST /human。

测试不碰真实麦克风和真实 ASR：用假的 getUserMedia / AudioContext / WebSocket
驱动页面，验证录音、转写、填入、发送、关掉自动发送、权限被拒、未连接六条路径。
"""
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

INIT_SCRIPT = r"""
(() => {
  // 假麦克风：不申请真实设备，统计调用次数
  window.__micCalls = 0;
  const fakeStream = { getTracks: () => [{ stop() {} }] };
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: {
      getUserMedia: () => {
        window.__micCalls += 1;
        return Promise.resolve(fakeStream);
      },
    },
  });

  // 假 AudioContext：把录音节点暴露到 window.__audioProc，测试里手动喂 PCM
  class FakeAudioContext {
    constructor(opts) {
      this.sampleRate = (opts && opts.sampleRate) || 48000;
      this.destination = {};
    }
    createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
    createScriptProcessor() {
      const proc = { onaudioprocess: null, connect() {}, disconnect() {} };
      window.__audioProc = proc;
      return proc;
    }
    createGain() { return { gain: { value: 1 }, connect() {}, disconnect() {} }; }
    close() { return Promise.resolve(); }
  }
  window.AudioContext = FakeAudioContext;
  window.webkitAudioContext = FakeAudioContext;

  // 假 WebSocket：收到 is_speaking:false 就回一条 final 文本
  class FakeWebSocket {
    constructor(url) {
      this.url = url;
      this.sent = [];
      window.__ws = this;
      setTimeout(() => { if (this.onopen) this.onopen(); }, 0);
    }
    send(data) {
      this.sent.push(data);
      if (typeof data !== 'string') return;
      let msg = null;
      try { msg = JSON.parse(data); } catch (e) { return; }
      if (msg && msg.is_speaking === false) {
        setTimeout(() => {
          if (this.onmessage) {
            this.onmessage({ data: JSON.stringify({
              text: window.__voiceAsrText || '', is_final: true, mode: 'offline',
            }) });
          }
        }, 0);
      }
    }
    close() {}
  }
  window.WebSocket = FakeWebSocket;

  // 抓 POST /human；/api/avatar 给空列表，别落到静态服务器的 404
  window.__humanCalls = [];
  const realFetch = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    const target = String(url);
    if (target === '/human') {
      window.__humanCalls.push(JSON.parse((opts && opts.body) || '{}'));
      return Promise.resolve(new Response('{"code":0}', {
        status: 200, headers: { 'Content-Type': 'application/json' },
      }));
    }
    if (target === '/api/avatar') {
      return Promise.resolve(new Response('{"code":0,"data":{"avatars":[]}}', {
        status: 200, headers: { 'Content-Type': 'application/json' },
      }));
    }
    return realFetch(url, opts);
  };
})();
"""

DENY_SCRIPT = r"""
(() => {
  window.__micCalls = 0;
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: {
      getUserMedia: () => {
        window.__micCalls += 1;
        const err = new Error('denied');
        err.name = 'NotAllowedError';
        return Promise.reject(err);
      },
    },
  });
})();
"""

# 喂 7.7 秒 16 kHz 正弦波：只求长度够，内容不参与识别（WebSocket 是假的）
FEED_AUDIO = r"""
(seconds) => {
  const proc = window.__audioProc;
  const sr = 16000;
  const frames = Math.ceil(seconds * sr / 4096);
  for (let n = 0; n < frames; n++) {
    const buf = new Float32Array(4096);
    for (let i = 0; i < buf.length; i++) {
      buf[i] = 0.2 * Math.sin(2 * Math.PI * 440 * (n * 4096 + i) / sr);
    }
    proc.onaudioprocess({ inputBuffer: { getChannelData: () => buf } });
  }
}
"""


class IndexVoiceInputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as exc:  # pragma: no cover - 环境无 playwright 时跳过
            raise unittest.SkipTest("playwright not installed") from exc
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

    def _open_page(self, browser, init_script=None):
        page = browser.new_page()
        page.add_init_script(init_script or INIT_SCRIPT)
        self._errors = []
        page.on("pageerror", lambda e: self._errors.append(str(e)))
        page.goto(self.base_url + "/index.html", wait_until="domcontentloaded")
        return page

    def _connect_session(self, page):
        page.evaluate("() => { sessionid = 'sid-voice'; connState = 'connected'; }")

    def test_speak_then_auto_send(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            self._connect_session(page)

            page.evaluate("window.__voiceAsrText = '你好鲲语，介绍一下神州鲲泰'")
            page.click("#btnVoice")
            page.wait_for_function(
                "window.__audioProc && typeof window.__audioProc.onaudioprocess === 'function'",
                timeout=5000,
            )
            self.assertIn("正在听", page.inner_text("#voiceStatus"))
            self.assertEqual(page.inner_text("#btnVoiceLabel"), "结束并识别")

            page.evaluate(FEED_AUDIO, 7.7)
            page.click("#btnVoice")
            page.wait_for_function("window.__humanCalls.length >= 1", timeout=8000)

            call = page.evaluate("window.__humanCalls[0]")
            status = page.inner_text("#voiceStatus")
            # 录音只开了一次，识别/发送走的是页面里的假 WebSocket 与 /human
            self.assertEqual(page.evaluate("window.__micCalls"), 1)
            self.assertEqual(call["text"], "你好鲲语，介绍一下神州鲲泰")
            self.assertEqual(call["type"], "chat")  # 语音交互默认切 Chat LLM
            self.assertEqual(call["sessionid"], "sid-voice")
            self.assertTrue(call["interrupt"])
            self.assertIn("已识别", status)
            self.assertEqual(self._errors, [])
            browser.close()

    def test_auto_send_off_only_fills_textarea(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            self._connect_session(page)
            page.uncheck("#voiceAutoSend")

            page.evaluate("window.__voiceAsrText = '这段只填不发'")
            page.click("#btnVoice")
            page.wait_for_function(
                "window.__audioProc && typeof window.__audioProc.onaudioprocess === 'function'",
                timeout=5000,
            )
            page.evaluate(FEED_AUDIO, 1.5)
            page.click("#btnVoice")
            page.wait_for_function(
                "document.getElementById('txtMessage').value === '这段只填不发'",
                timeout=8000,
            )
            self.assertEqual(page.evaluate("window.__humanCalls.length"), 0)
            self.assertIn("已填入输入框", page.inner_text("#voiceStatus"))
            self.assertEqual(self._errors, [])
            browser.close()

    def test_mic_permission_denied_shows_actionable_hint(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser, DENY_SCRIPT)
            self._connect_session(page)
            page.click("#btnVoice")
            page.wait_for_function(
                "document.getElementById('voiceStatus').textContent.indexOf('权限') >= 0",
                timeout=5000,
            )
            status = page.inner_text("#voiceStatus")
            self.assertEqual(page.evaluate("window.__micCalls"), 1)
            self.assertIn("允许", status)
            self.assertIn("is-error", page.get_attribute("#voiceStatus", "class") or "")
            self.assertEqual(self._errors, [])
            browser.close()

    def test_not_connected_does_not_open_mic(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            page.click("#btnVoice")
            page.wait_for_function(
                "document.getElementById('txtHint').classList.contains('show')",
                timeout=5000,
            )
            self.assertIn("还没连上", page.inner_text("#txtHint"))
            self.assertEqual(page.evaluate("window.__micCalls"), 0)
            self.assertEqual(self._errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
