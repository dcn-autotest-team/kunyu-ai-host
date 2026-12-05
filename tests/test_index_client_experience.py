"""index.html 客户端体验包回归测试。

覆盖三项体验改动，全部用静态页 + Playwright 假后端（假 RTCPeerConnection /
DataChannel / fetch），不连接 8010/8015/8002/18830，也不依赖真实模型：

1. 重连续播：最后一条 /human 未收到 end 时，自动重连成功后补发一次
   （interrupt=true）；收到 end 后绝不补发；RESUME_ON_RECONNECT=false 可关闭。
2. 录制收尾提示：停止录制成功后显示「录像已保存 / 下载可用」，2.6s 淡出，
   且提示位于画面上沿、不遮挡底部字幕。
3. 大屏模式眉标与主页品牌口径一致，并保留现有时钟/退出/视频同步逻辑与 id。
"""
import re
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


# 假后端：/offer 回 sessionid，/human 记录请求，/record 成功，HEAD /record 给大小。
# 测试通过 __pcs[n].setConnectionState() / __dcs[n].emit() 驱动连接与字幕事件。
INIT_SCRIPT = r"""
(() => {
  const RealResponse = window.Response;
  const realFetch = window.fetch.bind(window);
  let offerSeq = 0;
  window.__pcs = [];
  window.__dcs = [];
  window.__humanCalls = [];
  window.__recordCalls = [];
  window.__recordHeadCalls = 0;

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
      const seq = offerSeq++;
      return Promise.resolve(json({
        type: 'answer', sdp: 'v=0 fake answer', sessionid: 'sid-' + seq,
      }));
    }
    if (target === '/human') {
      window.__humanCalls.push(JSON.parse((opts && opts.body) || '{}'));
      return Promise.resolve(json({ code: 0, msg: 'ok' }));
    }
    if (target === '/record' && (!opts || opts.method !== 'HEAD')) {
      window.__recordCalls.push(JSON.parse((opts && opts.body) || '{}'));
      return Promise.resolve(json({ code: 0, msg: 'ok' }));
    }
    if (/^\/record\/[^/]+$/.test(target)) {
      window.__recordHeadCalls += 1;
      return Promise.resolve(new RealResponse('', {
        status: 200,
        headers: { 'Content-Length': String(2 * 1024 * 1024) },
      }));
    }
    if (target === '/api/avatar') {
      return Promise.resolve(json({ code: 0, data: { avatars: [] } }));
    }
    return realFetch(url, opts);
  };
})();
"""


class _StaticPageServer(unittest.TestCase):
    """起一个只读静态页服务器，不碰任何真实业务端口。"""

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

    def _open_page(self, browser):
        page = browser.new_page()
        page.add_init_script(INIT_SCRIPT)
        self._errors = []
        page.on("pageerror", lambda e: self._errors.append(str(e)))
        page.goto(self.base_url + "/index.html", wait_until="domcontentloaded")
        return page


class IndexBigscreenBrandingTest(unittest.TestCase):
    """大屏眉标改为主页品牌口径；id 和时钟/退出/同步逻辑不能丢。"""

    def test_bigscreen_eyebrow_uses_homepage_branding(self):
        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        start = html.index('<div id="bigscreen"')
        end = html.index("<script>", start)
        block = html[start:end]

        self.assertIn("神州鲲泰 · 智算神州 鲲泰领航", block)
        self.assertIn("KUNYU · AI HOST ON KUTAI COMPUTE", block)
        self.assertNotIn("KUNVOICE · AI MEETING HOST", block)
        # 标题保持主页口径，不动现有文案
        self.assertIn("鲲语 · AI 会议主持", block)

        for element_id in (
            "bigscreen",
            "bigscreenVideo",
            "bigscreenEmpty",
            "bigscreenCaption",
            "bigscreenDate",
            "bigscreenClock",
        ):
            self.assertIn('id="%s"' % element_id, block)

        # 现有交互入口与同步逻辑都还在
        self.assertIn('onclick="exitBigScreen()"', block)
        self.assertIn("function syncBigscreenVideo()", html)
        self.assertIn("function _updateBigscreenClock()", html)
        self.assertIn("function enterBigScreen()", html)
        self.assertIn("function exitBigScreen()", html)
        self.assertIn("setInterval(_updateBigscreenClock, 1000)", html)


class IndexResumeAfterReconnectTest(_StaticPageServer):
    """断线重连后补发最后一条未 finish 的 /human；end / 开关能拦住重发。"""

    def _connect_and_send(self, page, text="断线前还没说完的一句"):
        page.click("#btnStart")
        page.wait_for_function(
            "typeof sessionid !== 'undefined' && sessionid === 'sid-0'"
        )
        page.evaluate("window.__pcs[0].setConnectionState('connected')")
        page.wait_for_function("connState === 'connected'")
        page.select_option("#txtType", "chat")
        page.fill("#txtMessage", text)
        page.click("#btnSend")
        page.wait_for_function(
            "window.__humanCalls.length === 1"
            " && document.getElementById('txtMessage').value === ''"
        )
        return text

    def _disconnect_and_wait_auto_reconnect(self, page):
        page.evaluate("window.__pcs[0].setConnectionState('disconnected')")
        page.wait_for_function("connState === 'idle' && sessionid === null")
        # disconnected 的自动重连延迟 3s；等第二个 /offer 回来
        page.wait_for_function(
            "window.__pcs.length === 2 && typeof sessionid !== 'undefined'"
            " && sessionid === 'sid-1'",
            timeout=9000,
        )
        page.evaluate("window.__pcs[1].setConnectionState('connected')")
        page.wait_for_function("connState === 'connected'")

    def test_auto_reconnect_resends_last_unfinished_line_once(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            text = self._connect_and_send(page)
            line = page.evaluate("({ line: _lastHumanLine, armed: _autoReconnectArmed })")
            self.assertFalse(line["line"]["finished"], line)
            self.assertFalse(line["line"]["resent"], line)

            self._disconnect_and_wait_auto_reconnect(page)
            page.wait_for_function("window.__humanCalls.length === 2", timeout=5000)
            calls = page.evaluate("window.__humanCalls")
            self.assertEqual(calls[1]["text"], text)
            self.assertEqual(calls[1]["type"], "chat")
            self.assertEqual(calls[1]["sessionid"], "sid-1")
            self.assertTrue(calls[1]["interrupt"], "补发必须带 interrupt=true")

            # 只补发一次：继续等待也不能冒出第三次 /human
            page.wait_for_timeout(900)
            self.assertEqual(page.evaluate("window.__humanCalls.length"), 2)
            self.assertEqual(self._errors, [])
            browser.close()

    def test_received_end_prevents_resend(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            self._connect_and_send(page, "这句已经说完了")
            page.evaluate(
                "window.__dcs[0].emit({status: 'end', text: '这句已经说完了'})"
            )
            page.wait_for_function(
                "_lastHumanLine && _lastHumanLine.finished === true"
            )

            self._disconnect_and_wait_auto_reconnect(page)
            page.wait_for_timeout(1200)
            self.assertEqual(page.evaluate("window.__humanCalls.length"), 1,
                             "收到 end 的句子绝不能在重连后补发")
            self.assertEqual(self._errors, [])
            browser.close()

    def test_switch_off_disables_resend(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            page.evaluate("RESUME_ON_RECONNECT = false")
            self._connect_and_send(page, "开关关掉后不要补发")
            self._disconnect_and_wait_auto_reconnect(page)
            page.wait_for_timeout(1200)
            self.assertEqual(page.evaluate("window.__humanCalls.length"), 1)
            self.assertEqual(self._errors, [])
            browser.close()


class IndexRecordingToastTest(_StaticPageServer):
    """停止录制成功后轻提示出现、带大小/下载可用状态、2.6s 淡出且不挡字幕。"""

    def test_stop_recording_shows_toast_and_avoids_caption(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            page.click("#btnStart")
            page.wait_for_function(
                "typeof sessionid !== 'undefined' && sessionid === 'sid-0'"
            )
            page.evaluate("window.__pcs[0].setConnectionState('connected')")
            page.wait_for_function("connState === 'connected'")

            page.click("#btnRecToggle")
            page.wait_for_function(
                "document.getElementById('btnRecToggle').textContent.trim() === '停止录制'"
            )
            # 让底部字幕处于显示状态，验证提示不会盖住它
            page.evaluate("displaySubtitle({status: 'start', text: '底部字幕不能被提示遮挡'})")
            page.wait_for_function(
                "document.getElementById('videoCaption').classList.contains('show')"
            )

            page.click("#btnRecToggle")
            page.wait_for_function(
                "document.getElementById('btnRecToggle').textContent.trim() === '开始录制'"
                " && document.getElementById('btnDownload').disabled === false"
            )
            page.wait_for_function(
                "document.getElementById('recToast').classList.contains('show')"
            )
            # 文件大小来自假 HEAD 的 2 MB
            page.wait_for_function(
                "document.getElementById('recToast').textContent.indexOf('2.0 MB') >= 0"
            )
            toast_text = page.inner_text("#recToast")
            self.assertIn("录像已保存", toast_text)
            self.assertIn("下载录像", toast_text)
            self.assertIn("2.0 MB", toast_text)
            self.assertEqual(page.evaluate("window.__recordHeadCalls"), 1)

            # 提示贴画面上沿，和底部字幕矩形不相交
            overlap = page.evaluate(
                """() => {
                    const t = document.getElementById('recToast').getBoundingClientRect();
                    const c = document.getElementById('videoCaption').getBoundingClientRect();
                    return !(t.bottom <= c.top || t.top >= c.bottom ||
                             t.right <= c.left || t.left >= c.right);
                }"""
            )
            self.assertFalse(overlap, "录制提示不能遮挡字幕")
            toast_top = page.evaluate(
                "document.getElementById('recToast').getBoundingClientRect().top"
            )
            frame_top = page.evaluate(
                "document.getElementById('videoFrame').getBoundingClientRect().top"
            )
            self.assertLess(toast_top, frame_top + 80, "提示应贴在画面上沿")

            # 2.6s 后淡出
            page.wait_for_timeout(3100)
            self.assertFalse(
                page.evaluate("document.getElementById('recToast').classList.contains('show')")
            )
            self.assertEqual(self._errors, [])
            browser.close()


class IndexCaptionToolsTest(_StaticPageServer):
    """完整字幕抽屉：纯文本入库、搜索、按发言人筛选、显示设置持久化。"""

    def _connect(self, page):
        page.click("#btnStart")
        page.wait_for_function(
            "typeof sessionid !== 'undefined' && sessionid === 'sid-0'"
        )
        page.evaluate("window.__pcs[0].setConnectionState('connected')")
        page.wait_for_function("window.__dcs.length >= 1")

    def test_history_search_filter_and_settings_persist(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            page.evaluate(
                "() => { sessionStorage.removeItem('kunyu_caption_history_v1');"
                " localStorage.removeItem('kunyu_caption_size_v1');"
                " localStorage.removeItem('kunyu_caption_theme_v1'); }"
            )
            self._connect(page)

            t1 = ('一度以为必死。\n- 最终因**章惇、王安石**说情，'
                  '（"苏轼兄弟忠厚，不可杀之"）。')
            t2 = "加之证据牵强，改贬**黄州团练副使**。"
            for text in (t1, t2):
                page.evaluate(
                    "t => window.__dcs[0].emit({status: 'start', text: t, speaker: 'host'})",
                    text,
                )
                page.evaluate(
                    "t => window.__dcs[0].emit({status: 'end', text: t, speaker: 'host'})",
                    text,
                )
            page.evaluate(
                "window.__dcs[0].emit({text: '我先补充一个风险。', speaker: 'user'})"
            )
            page.evaluate(
                "window.__dcs[0].emit({text: '我负责后端权限验收。', speaker: '说话人 2'})"
            )
            page.wait_for_timeout(250)

            history = page.evaluate("() => _capHistory")
            self.assertEqual(len(history), 4, history)
            self.assertEqual([h["speaker"] for h in history],
                             ["鲲语", "鲲语", "你", "说话人 2"])
            joined = "\n".join(h["text"] for h in history)
            for marker in ("**", "\n- ", "#", "🗡"):
                self.assertNotIn(marker, joined)
            self.assertIn("“苏轼兄弟忠厚，不可杀之”", joined)

            page.click("#btnCaptions")
            page.wait_for_function(
                "document.querySelectorAll('.cd-item').length === 4"
            )
            page.fill("#captionSearch", "章惇")
            page.wait_for_function(
                "document.querySelectorAll('.cd-item').length === 1"
            )
            self.assertIn("1 / 4", page.inner_text("#captionCount"))
            page.fill("#captionSearch", "")
            page.select_option("#captionSpeakerFilter", "你")
            page.wait_for_function(
                "document.querySelectorAll('.cd-item').length === 1"
            )
            self.assertIn("我先补充一个风险", page.inner_text("#captionList"))

            page.evaluate("closeCaptionDrawer()")
            page.click("#btnCaptionSettings")
            page.select_option("#captionFontSize", "large")
            page.select_option("#captionTheme", "yellow")
            page.wait_for_function(
                "document.getElementById('videoCaption').classList.contains('caption-size-large')"
                " && document.getElementById('videoCaption').classList.contains('caption-theme-yellow')"
            )
            page.wait_for_timeout(150)
            saved = page.evaluate(
                "() => [localStorage.getItem('kunyu_caption_size_v1'),"
                " localStorage.getItem('kunyu_caption_theme_v1')]"
            )
            self.assertEqual(saved, ["large", "yellow"])

            # 刷新后设置和历史都还在（sessionStorage 保留本页会话字幕）
            page.reload(wait_until="domcontentloaded")
            page.wait_for_timeout(500)
            classes = page.evaluate(
                "() => Array.from(document.getElementById('videoCaption').classList)"
            )
            self.assertIn("caption-size-large", classes)
            self.assertIn("caption-theme-yellow", classes)
            page.wait_for_function("typeof _capHistory !== 'undefined'")
            self.assertEqual(page.evaluate("() => _capHistory.length"), 4)

            self.assertEqual(self._errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
