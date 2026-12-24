"""index.html 舞台页体验回归测试。

全部用静态页 + Playwright 假后端（假 RTCPeerConnection / DataChannel / fetch），
不连接 8010/8015/8002/18830，也不依赖真实模型。主页只负责舞台画面与现场声音；
文本/语音播报已迁到 /console.html，因此这里只覆盖：

1. 录制收尾提示：停止录制成功后显示「录像已保存 / 下载可用」，2.6s 淡出，
   且提示位于画面上沿、不遮挡底部字幕。
2. 大屏模式眉标与主页品牌口径一致，并保留现有时钟/退出/视频同步逻辑与 id。
3. 完整字幕抽屉的搜索、筛选与显示设置持久化。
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
        # 2026-12-24：大屏底栏精简为主标题 + 一行副标题，英文眉标不再重复堆叠。
        self.assertNotIn("KUNYU · AI HOST ON KUTAI COMPUTE", block)
        self.assertNotIn("KUNVOICE · AI MEETING HOST", block)
        # 2026-12-24：左下角主标题改为主持人名「小泰」。
        self.assertIn('<div class="bigscreen-title">小泰</div>', block)

        for element_id in (
            "bigscreen",
            "bigscreenVideo",
            "bigscreenEmpty",
            "bigscreenCaption",
            "bigscreenBreak",
            "bigscreenBreakClock",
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


class IndexRecordingToastTest(_StaticPageServer):
    """停止录制成功后轻提示出现、带大小/下载可用状态、2.6s 淡出且不挡字幕。"""

    def test_stop_recording_shows_toast_and_avoids_caption(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            self.assertTrue(page.locator("#btnRecToggle").is_hidden())
            self.assertTrue(page.locator("#btnDownload").is_hidden())
            page.click("#btnStart")
            page.wait_for_function(
                "typeof sessionid !== 'undefined' && sessionid === 'sid-0'"
            )
            page.evaluate("window.__pcs[0].setConnectionState('connected')")
            page.wait_for_function("connState === 'connected'")

            page.click("#btnRecToggle")
            page.wait_for_function(
                "document.getElementById('btnRecToggle').getAttribute('aria-label') === '停止录制'"
            )
            # 让底部字幕处于显示状态，验证提示不会盖住它
            page.evaluate("displaySubtitle({status: 'start', text: '底部字幕不能被提示遮挡'})")
            page.wait_for_function(
                "document.getElementById('videoCaption').classList.contains('show')"
            )

            page.click("#btnRecToggle")
            page.wait_for_function(
                "document.getElementById('btnRecToggle').getAttribute('aria-label') === '开始录制'"
                " && document.getElementById('btnDownload').disabled === false"
            )
            page.wait_for_function(
                "document.getElementById('recToast').classList.contains('show')"
            )
            self.assertTrue(page.locator("#btnDownload").is_visible())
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
                             ["小泰", "小泰", "你", "说话人 2"])
            joined = "\n".join(h["text"] for h in history)
            for marker in ("**", "\n- ", "#", "🗡"):
                self.assertNotIn(marker, joined)
            self.assertIn("“苏轼兄弟忠厚，不可杀之”", joined)

            page.click("#btnCaptions")
            # 同一发言人的连续分段合并成一段（一人一段），不再是每条 TTS
            # 分段各占一行；4 条记录 → 3 个发言段。
            page.wait_for_function(
                "document.querySelectorAll('.cd-item').length === 3"
            )
            page.fill("#captionSearch", "章惇")
            page.wait_for_function(
                "document.querySelectorAll('.cd-item').length === 1"
            )
            self.assertIn("1 / 4", page.inner_text("#captionCount"))
            page.fill("#captionSearch", "")
            page.click('.cd-chip[data-speaker="你"]')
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

    def test_live_follow_grouping_and_draft(self):
        """长列表：一人一段分组、翻阅时暂停跟随、回到最新、正在说草稿。"""
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            page.set_viewport_size({"width": 1280, "height": 720})
            page.evaluate("() => sessionStorage.removeItem('kunyu_caption_history_v1')")
            self._connect(page)

            for i in range(24):
                # 每两位换人：连续同发言人应合并成一段
                speaker = ["host", "host", "user", "user", "说话人 2", "说话人 2"][i % 6]
                page.evaluate(
                    "(args) => window.__dcs[0].emit({text: args.t, speaker: args.s})",
                    {"t": f"第 {i + 1} 条测试字幕，用来验证长列表滚动与分组。",
                     "s": speaker},
                )
            page.wait_for_timeout(250)
            page.click("#btnCaptions")
            page.wait_for_function("document.querySelectorAll('.cd-item').length >= 10")

            # 同一发言人连续发言合并成一段，24 条记录不应渲染成 24 段
            turns = page.evaluate(
                "document.querySelectorAll('.cd-item:not(.is-draft)').length"
            )
            self.assertLess(turns, 24)

            # 用户向上翻阅后，新字幕不能抢滚动位置，并出现“回到最新”
            page.evaluate(
                "() => { const l = document.getElementById('captionList');"
                " l.scrollTop = 0; l.dispatchEvent(new Event('scroll')); }"
            )
            page.wait_for_timeout(150)
            page.evaluate(
                "window.__dcs[0].emit({text: '这是一条新到的字幕。', speaker: 'host'})"
            )
            page.wait_for_function("!document.getElementById('captionFollow').hidden")
            self.assertIn("1 条新发言", page.inner_text("#captionFollowText"))
            self.assertLess(
                page.evaluate("document.getElementById('captionList').scrollTop"), 5
            )

            page.click("#captionFollow")
            page.wait_for_function("document.getElementById('captionFollow').hidden")
            gap = page.evaluate(
                "() => { const l = document.getElementById('captionList');"
                " return l.scrollHeight - l.scrollTop - l.clientHeight; }"
            )
            self.assertLess(gap, 5)

            # 正在播报的尾巴先以草稿出现，分段结束后入库并移除草稿
            page.evaluate(
                "window.__dcs[0].emit({status: 'start', text: '正在播报中。', speaker: 'host'})"
            )
            page.wait_for_function(
                "!!document.getElementById('captionDraft')"
                " && document.querySelector('.cd-draft-text').textContent.trim().length > 0"
            )
            self.assertIn("正在说", page.inner_text(".cd-item.is-draft"))
            self.assertTrue(page.inner_text(".cd-draft-text").strip())
            page.evaluate(
                "window.__dcs[0].emit({status: 'end', text: '正在播报中。', speaker: 'host'})"
            )
            page.wait_for_function("!document.getElementById('captionDraft')")
            self.assertEqual(
                page.evaluate("() => _capHistory.length"), 26
            )

            self.assertEqual(self._errors, [])
            browser.close()


class IndexBigscreenVideoSelectionTest(_StaticPageServer):
    """大屏覆盖层盖住 #video 后，统计/预览必须切到可见的 #bigscreenVideo。"""

    def test_video_stats_follow_visible_element(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            # 静态测试服务器没有 /api/show/state 探测接口；直接加载
            # show-agent，验证其统计选择逻辑本身。
            page.add_script_tag(
                url=self.base_url + "/assets/js/show-agent.js?v=test-visible-video"
            )
            page.wait_for_function(
                "window.ShowAgent && typeof window.ShowAgent.status === 'function'"
            )
            page.evaluate(
                """
                () => {
                    const main = document.getElementById('video');
                    const big = document.getElementById('bigscreenVideo');
                    main.getVideoPlaybackQuality = () => ({
                        totalVideoFrames: 111, droppedVideoFrames: 11,
                    });
                    big.getVideoPlaybackQuality = () => ({
                        totalVideoFrames: 222, droppedVideoFrames: 22,
                    });
                }
                """
            )

            self.assertEqual(page.evaluate("ShowAgent.status().video.frames"), 111)
            page.evaluate("enterBigScreen()")
            page.wait_for_function("document.getElementById('bigscreen').hidden === false")
            self.assertEqual(page.evaluate("ShowAgent.status().video.frames"), 222)
            page.evaluate("exitBigScreen()")
            page.wait_for_function("document.getElementById('bigscreen').hidden === true")
            self.assertEqual(page.evaluate("ShowAgent.status().video.frames"), 111)
            self.assertEqual(self._errors, [])
            browser.close()

    def _play_stage_frames(self, page):
        # Empty MediaStreams never play; freeze real canvas frames, not a synthetic age.
        page.evaluate("""async () => {
            const canvas = document.createElement('canvas');
            canvas.width = canvas.height = 32;
            const ctx = canvas.getContext('2d');
            const stream = canvas.captureStream(0);
            const track = stream.getVideoTracks()[0];
            let n = 0;
            function draw() {
                ctx.fillStyle = ++n % 2 ? '#432' : '#234';
                ctx.fillRect(0, 0, 32, 32);
                track.requestFrame();
            }
            const main = document.getElementById('video');
            main.muted = true;
            main.srcObject = stream;
            window.__stageFrames = setInterval(draw, 60);
            draw();
            await main.play();
        }""")

    def test_bigscreen_frame_clock_only_runs_when_visible(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            page.add_script_tag(url=self.base_url + "/assets/js/show-agent.js")
            self._play_stage_frames(page)
            page.evaluate("""() => {
                window.__tick = {};
                for (const id of ['video', 'bigscreenVideo']) {
                    const el = document.getElementById(id);
                    el.requestVideoFrameCallback = cb => { __tick[id] = cb; return 1; };
                    el.cancelVideoFrameCallback = () => {};
                }
                visibleStageVideoStalled();
            }""")
            age = "ShowAgent.status().video.last_frame_age_ms"
            self.assertIsNone(page.evaluate(age))
            page.evaluate("__tick.video()")
            self.assertIsNotNone(page.evaluate(age))

            # 已遮住或已退出的画面即使迟到一帧，也不能冒充当前画面。
            page.evaluate("void enterBigScreen()")
            page.wait_for_function("!document.getElementById('bigscreenVideo').paused")
            page.evaluate("visibleStageVideoStalled(); __tick.video()")
            self.assertIsNone(page.evaluate(age))
            page.evaluate("__tick.bigscreenVideo()")
            self.assertIsNotNone(page.evaluate(age))
            page.keyboard.press("Escape")
            page.wait_for_function("document.getElementById('bigscreen').hidden")
            page.evaluate("visibleStageVideoStalled(); __tick.bigscreenVideo()")
            self.assertIsNone(page.evaluate(age))
            page.evaluate("__tick.video()")
            self.assertIsNotNone(page.evaluate(age))
            self.assertEqual(self._errors, [])
            browser.close()

    def _connected_stage(self, page):
        page.evaluate("start()")
        page.wait_for_function("__pcs.length === 1 && sessionid === 'sid-0'")
        page.evaluate("__pcs[0].setConnectionState('connected')")
        page.add_script_tag(url=self.base_url + "/assets/js/show-agent.js")
        self._play_stage_frames(page)
        page.evaluate("""() => {
            window.__stallCalls = 0;
            const real = scheduleAutoReconnect;
            scheduleAutoReconnect = function(kind) {
                if (kind === 'stalled') window.__stallCalls += 1;
                return real.apply(this, arguments);
            };
        }""")

    def test_visibility_grace_prevents_false_reconnect(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            self._connected_stage(page)
            page.wait_for_function("() => { visibleStageVideoStalled(); return stagePresentedFrameAgeMs() !== null; }")
            page.evaluate("""() => {
                clearInterval(window.__stageFrames);
                Object.defineProperty(document, 'hidden', {configurable: true, value: true});
                document.dispatchEvent(new Event('visibilitychange'));
            }""")
            page.wait_for_timeout(12000)
            self.assertEqual(page.evaluate("window.__stallCalls"), 0)
            self.assertEqual(page.evaluate("__pcs.length"), 1)
            page.evaluate("""() => {
                Object.defineProperty(document, 'hidden', {configurable: true, value: false});
                document.dispatchEvent(new Event('visibilitychange'));
            }""")
            page.wait_for_timeout(3000)
            self.assertFalse(page.evaluate("visibleStageVideoStalled()"))
            self.assertEqual(page.evaluate("window.__stallCalls"), 0)
            self.assertEqual(page.evaluate("__pcs.length"), 1)
            self.assertEqual(self._errors, [])
            browser.close()

    def test_visible_bigscreen_stall_still_reconnects(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            self._connected_stage(page)
            page.evaluate("void enterBigScreen()")
            page.wait_for_function("() => { visibleStageVideoStalled(); return stagePresentedFrameAgeMs() !== null; }")
            page.evaluate("clearInterval(window.__stageFrames)")
            # 已经播放的大屏真的停止出帧：必须触发一次重连，不能被宽限期掩盖。
            page.wait_for_function("__pcs.length === 2", timeout=17000)
            self.assertEqual(page.evaluate("window.__stallCalls"), 1)
            self.assertEqual(page.evaluate("__pcs.length"), 2)
            self.assertEqual(self._errors, [])
            browser.close()

    def test_capture_frame_uses_visible_bigscreen(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = self._open_page(browser)
            page.evaluate(
                """
                () => {
                    // 主视频 320x180，大屏视频 640x360；抓帧必须取后者。
                    const mk = (w, h, color) => {
                        const c = document.createElement('canvas');
                        c.width = w; c.height = h;
                        const ctx = c.getContext('2d');
                        const draw = () => { ctx.fillStyle = color; ctx.fillRect(0, 0, w, h); requestAnimationFrame(draw); };
                        draw();
                        return c.captureStream(25);
                    };
                    const main = document.getElementById('video');
                    const big = document.getElementById('bigscreenVideo');
                    main.srcObject = mk(320, 180, '#ff0000');
                    big.srcObject = mk(640, 360, '#0000ff');
                    document.getElementById('bigscreen').hidden = false;
                    document.body.classList.add('bigscreen-on');
                    window.__sent = [];
                    class FakeWS {
                        constructor(url) {
                            this.url = url; this.readyState = 0; this.bufferedAmount = 0;
                            setTimeout(() => {
                                this.readyState = 1;
                                if (this.onopen) this.onopen();
                            }, 50);
                        }
                        send(data) { window.__sent.push(String(data)); }
                        close() { this.readyState = 3; }
                    }
                    FakeWS.CONNECTING = 0; FakeWS.OPEN = 1; FakeWS.CLOSING = 2; FakeWS.CLOSED = 3;
                    window.WebSocket = FakeWS;
                }
                """
            )
            page.add_script_tag(
                url=self.base_url + "/assets/js/show-agent.js?v=test-capture"
            )
            page.wait_for_function("window.ShowAgent && typeof ShowAgent.status === 'function'")
            page.wait_for_timeout(1800)
            frames = page.evaluate(
                """
                () => (window.__sent || []).map(s => {
                    try { return JSON.parse(s); } catch (e) { return null; }
                }).filter(m => m && m.type === 'frame' && m.data)
                """
            )
            self.assertTrue(frames, "captureFrame did not send any frame")
            last = frames[-1]["data"]
            self.assertEqual((last["w"], last["h"]), (640, 360))
            self.assertEqual(self._errors, [])
            browser.close()

    def test_capture_and_stats_use_active_video_helper(self):
        source = (WEB_DIR / "assets" / "js" / "show-agent.js").read_text(encoding="utf-8")
        self.assertIn("function activeVideo()", source)
        self.assertIn("const video = activeVideo();", source)
        self.assertIn("function syncBigscreenClock(force)", source)
        self.assertIn("lastVideoFrameAt = Date.now()", source)
        self.assertIn("syncBigscreenClock: syncBigscreenClock", source)
        self.assertIn("document.addEventListener('visibilitychange'", source)

    def test_control_link_loss_is_visible_and_recovery_clears_it(self):
        # T-04：控制面 WS 断开不能静默重连。断线提示复用页面 #monitorNotice
        # 的 flashMonitorNotice（sticky 模式），恢复后换成「已重新连接」并淡出；
        # 浏览器断网（offline 事件）也要主动结束死连接，避免 WS 一直挂着。
        source = (WEB_DIR / "assets" / "js" / "show-agent.js").read_text(encoding="utf-8")
        index = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("everConnected", source)
        self.assertIn("连接中断，正在重连", source)
        self.assertIn("已重新连接", source)
        self.assertIn("{sticky: true, warn: true}", source)
        self.assertIn("function bindNetworkLink()", source)
        self.assertIn("addEventListener('offline'", source)
        self.assertIn("addEventListener('online'", source)
        self.assertIn("function flashMonitorNotice(text, opts)", index)
        self.assertIn("const sticky = !!(opts && opts.sticky)", index)


if __name__ == "__main__":
    unittest.main()
