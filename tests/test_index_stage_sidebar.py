"""index.html 屏幕资料侧栏的浏览器回归测试。

假后端只实现 /api/host/status：主持链路的 answer 原文（表格）必须出现在
舞台页右侧栏；大屏覆盖层内有独立的一份，真全屏时也能看到。DataChannel
的 _display_text 只有在编导台整段 echo（_display_full）时才触发侧栏；
主持链路的 TTS 分段文本不能当资料，否则会把单句/半个列表弹上屏。

不连接 8010/8002/18830，也不依赖真实模型；只验证 DOM 与数据接线。
"""
import json
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

STATUS_TABLE = {
    "brain": {
        "state": "discussing",
        "meeting_key": "stage-sidebar-test",
        "host_log": [
            {"t": 1, "kind": "host", "text": "现在进入下一项。"},
            {
                "t": 2,
                "kind": "answer",
                "text": "| 项目 | 状态 | 负责人 |\n| --- | --- | --- |\n"
                        "| 联调 | 完成 | 张三 |\n| 验收 | 周三 | 李四 |",
                "citations": [{"n": 1, "title": "联调方案", "section": "验收计划", "page": 3}],
            },
        ],
    }
}

STATUS_PLAIN = {
    "brain": {
        "state": "discussing",
        "meeting_key": "stage-sidebar-test",
        "host_log": [
            {"t": 1, "kind": "answer", "text": "下一项议程是风险评审。"},
        ],
    }
}

STATUS_MARKDOWN = {
    "brain": {
        "state": "discussing",
        "meeting_key": "stage-sidebar-markdown",
        "host_log": [
            {
                "t": 2,
                "kind": "answer",
                "text": "## 联调验收安排\n\n"
                        "### 注意事项\n"
                        "1. **周三前**完成申请\n"
                        "2. `audit` 回归\n\n"
                        "> 依据：资料1\n\n"
                        "补充：~~旧方案~~ 已废弃，*务必*复核。",
            },
        ],
    }
}

RICH_TABLE = (
    "## 接口验收\n\n"
    "| 阶段 | 负责人 | 结论 |\n"
    "| :---: | --- | --- |\n"
    "| **接口联调** | `张伟` | [方案](https://example.com/plan) |\n"
    "| 验收 | 李四 | [坏链](javascript:evil) |"
)

STATUS_RICH_TABLE = {
    "brain": {
        "state": "discussing",
        "meeting_key": "stage-sidebar-rich",
        "host_log": [
            {"t": 3, "kind": "answer", "text": RICH_TABLE},
        ],
    }
}

STATUS_UNSAFE = {
    "brain": {
        "state": "discussing",
        "meeting_key": "stage-sidebar-unsafe",
        "host_log": [
            {
                "t": 4,
                "kind": "answer",
                "text": "## 安全\n\n<script>alert(1)</script>\n\n"
                        "![图](http://127.0.0.1:9/x.png)\n\n"
                        "- [点我](javascript:evil)\n"
                        "- 第二项\n"
                        "- 第三项",
            },
        ],
    }
}

WIDE_TABLE = (
    "| 指标一 | 指标二 | 指标三 | 指标四 | 指标五 | 指标六 |\n"
    "| --- | --- | --- | --- | --- | --- |\n"
    "| 12345678 | 87654321 | 11223344 | 44332211 | 55667788 | 88776655 |"
)

LONG_ROWS = "\n".join(
    "| %d | 联调环境资源冲突与接口权限复核 | %s | 张伟 / 李四 | 12/%02d |"
    % (i, "高" if i % 3 == 0 else ("中" if i % 3 == 1 else "低"), 8 + i)
    for i in range(1, 21)
)
STATUS_LONG = {
    "brain": {
        "state": "discussing",
        "meeting_key": "stage-sidebar-long",
        "host_log": [
            {"t": 6, "kind": "answer",
             "text": "## 项目风险清单\n\n"
                     "| 序号 | 风险项 | 等级 | 负责人 | 截止 |\n"
                     "| ---: | --- | :---: | --- | --- |\n" + LONG_ROWS},
        ],
    }
}

STATUS_WIDE = {
    "brain": {
        "state": "discussing",
        "meeting_key": "stage-sidebar-wide",
        "host_log": [
            {"t": 5, "kind": "answer", "text": WIDE_TABLE},
        ],
    }
}

INIT_SCRIPT = r"""
(() => {
  const RealResponse = window.Response;
  const realFetch = window.fetch.bind(window);
  window.__stageStatus = { brain: null };
  window.fetch = (url, opts) => {
    const target = String(url);
    if (target === '/api/host/status') {
      return Promise.resolve(new RealResponse(
        JSON.stringify({ code: 0, data: window.__stageStatus }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      ));
    }
    return realFetch(url, opts);
  };
})();
"""


def _playwright_or_skip():
    try:
        import playwright.sync_api  # noqa: F401
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest("playwright not installed") from exc


class StageSidebarBrowserTest(unittest.TestCase):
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

    def _open_page(self, query=""):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch(headless=True)
        self.page = self.browser.new_page()
        self.page.add_init_script(INIT_SCRIPT)
        self._errors = []
        self.page.on("pageerror", lambda e: self._errors.append(str(e)))
        self.page.goto(self.base_url + "/index.html" + query, wait_until="domcontentloaded")
        return self.page

    def tearDown(self):
        try:
            self.browser.close()
        finally:
            self._pw.stop()

    def _set_status(self, status):
        self.page.evaluate(
            """async (status) => {
                window.__stageStatus = status;
                await pollStageSidebar();
            }""",
            status,
        )

    def test_host_answer_table_shows_in_sidebar_and_bigscreen(self):
        page = self._open_page()
        self._set_status(STATUS_TABLE)
        page.wait_for_function(
            "!document.getElementById('stageSidebar').hidden"
        )

        self.assertTrue(page.evaluate(
            "document.querySelector('.stage-layout').classList.contains('has-sidebar')"))
        body = page.inner_text("#stageSidebar [data-ss-body]")
        self.assertIn("项目", body)
        self.assertIn("联调", body)
        self.assertIn("周三", body)
        cites = page.inner_text("#stageSidebar [data-ss-cites]")
        self.assertIn("[1] 联调方案", cites)
        self.assertIn("第3页", cites)
        self.assertEqual(page.inner_text("#stageSidebar [data-ss-kind]"), "表格")

        # 大屏覆盖层内是另一份 DOM；进入大屏后必须同样可见。
        page.evaluate("enterBigScreen()")
        page.wait_for_function("!document.getElementById('bigscreen').hidden")
        self.assertFalse(page.evaluate("document.getElementById('bigscreenSidebar').hidden"))
        big_body = page.inner_text("#bigscreenSidebar [data-ss-body]")
        self.assertIn("联调", big_body)
        self.assertEqual(len(page.query_selector_all("#bigscreenSidebar .ss-table")), 1)

        # 关闭后两份都隐藏；同一内容不会因为轮询/重复事件弹回。
        page.evaluate("closeStageSidebar()")
        page.wait_for_function(
            "document.getElementById('stageSidebar').hidden "
            "&& document.getElementById('bigscreenSidebar').hidden")
        self.assertFalse(page.evaluate(
            "document.querySelector('.stage-layout').classList.contains('has-sidebar')"))

        self.assertEqual(self._errors, [])

    def test_new_plain_answer_clears_old_table(self):
        page = self._open_page()
        self._set_status(STATUS_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        self._set_status(STATUS_PLAIN)
        page.wait_for_function(
            "document.getElementById('stageSidebar').hidden === true"
        )
        self.assertFalse(page.evaluate(
            "document.querySelector('.stage-layout').classList.contains('has-sidebar')"))
        self.assertEqual(self._errors, [])

    def test_sidebar_overlays_without_resizing_video(self):
        page = self._open_page()
        # <=1400 常态舞台是全屏阅读 sheet；>1400 才是广播覆盖层。
        page.set_viewport_size({"width": 1600, "height": 900})
        frame_before = page.locator("#videoFrame").bounding_box()
        self._set_status(STATUS_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.wait_for_timeout(400)
        frame_after = page.locator("#videoFrame").bounding_box()
        self.assertAlmostEqual(frame_before["width"], frame_after["width"], delta=0.5)
        self.assertAlmostEqual(frame_before["height"], frame_after["height"], delta=0.5)
        side = page.locator("#stageSidebar").bounding_box()
        self.assertGreaterEqual(side["x"], frame_after["x"] - 0.5)
        self.assertLessEqual(side["x"] + side["width"], frame_after["x"] + frame_after["width"] + 0.5)
        self.assertLessEqual(side["y"] + side["height"], frame_after["y"] + frame_after["height"] + 0.5)
        self.assertIn("has-sidebar", page.locator("#videoFrame").get_attribute("class") or "")
        self.assertEqual(self._errors, [])

    def test_new_structured_answer_switches_in_place(self):
        page = self._open_page()
        self._set_status(STATUS_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        self.assertIn("项目", page.inner_text("#stageSidebar [data-ss-body]"))
        self._set_status(STATUS_RICH_TABLE)
        page.wait_for_function(
            "document.getElementById('stageSidebar').innerText.includes('接口验收')")
        self.assertFalse(page.evaluate("document.getElementById('stageSidebar').hidden"))
        self.assertIn("is-visible",
                      page.locator("#stageSidebar").get_attribute("class") or "")
        self.assertEqual(len(page.query_selector_all("#stageSidebar .ss-auto")), 1)
        self.assertEqual(self._errors, [])

    def test_normal_sheet_is_full_viewport(self):
        page = self._open_page()  # 1280 <= 1400：常态页使用全屏阅读层
        self._set_status(STATUS_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.wait_for_timeout(350)
        rect = page.locator("#stageSidebar").bounding_box()
        view = page.viewport_size
        self.assertAlmostEqual(rect["x"], 0, delta=0.5)
        self.assertAlmostEqual(rect["y"], 0, delta=0.5)
        self.assertAlmostEqual(rect["width"], view["width"], delta=0.5)
        self.assertAlmostEqual(rect["height"], view["height"], delta=0.5)
        self.assertIn("sidebar-sheet-open", page.evaluate("document.body.className"))
        self.assertEqual(self._errors, [])

    def test_normal_sheet_does_not_cover_bigscreen(self):
        page = self._open_page()  # 1280 <= 1400：常态页使用全屏阅读层
        self._set_status(STATUS_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        self.assertNotEqual(
            page.locator("#stageSidebar").evaluate("el => getComputedStyle(el).display"),
            "none")
        page.evaluate("enterBigScreen()")
        page.wait_for_function("!document.getElementById('bigscreen').hidden")
        self.assertEqual(
            page.locator("#stageSidebar").evaluate("el => getComputedStyle(el).display"),
            "none")
        self.assertFalse(page.evaluate("document.getElementById('bigscreenSidebar').hidden"))
        page.evaluate("exitBigScreen()")
        page.wait_for_function("document.getElementById('bigscreen').hidden === true")
        self.assertNotEqual(
            page.locator("#stageSidebar").evaluate("el => getComputedStyle(el).display"),
            "none")
        self.assertEqual(self._errors, [])

    def test_bigscreen_overlay_does_not_resize_video(self):
        page = self._open_page()
        self._set_status(STATUS_PLAIN)
        page.evaluate("enterBigScreen()")
        page.wait_for_function("!document.getElementById('bigscreen').hidden")
        page.wait_for_timeout(350)
        before = page.locator("#bigscreenVideo").bounding_box()
        self._set_status(STATUS_TABLE)
        page.wait_for_function("!document.getElementById('bigscreenSidebar').hidden")
        page.wait_for_timeout(400)
        after = page.locator("#bigscreenVideo").bounding_box()
        self.assertAlmostEqual(before["width"], after["width"], delta=0.5)
        self.assertAlmostEqual(before["height"], after["height"], delta=0.5)
        self.assertIn("has-sidebar",
                      page.locator(".bigscreen-video-wrap").get_attribute("class") or "")
        self.assertEqual(self._errors, [])

    def test_pure_markdown_opens_sidebar_and_renders(self):
        page = self._open_page()
        self._set_status(STATUS_MARKDOWN)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        self.assertEqual(page.inner_text("#stageSidebar [data-ss-kind]"), "资料")
        body = page.inner_text("#stageSidebar [data-ss-body]")
        self.assertIn("联调验收安排", body)
        self.assertIn("周三前完成申请", body)
        self.assertNotIn("##", body)
        self.assertNotIn("**", body)
        self.assertNotIn("`", body)
        self.assertNotIn("> ", body)
        self.assertNotIn("~~", body)
        self.assertNotIn("*务必*", body)
        self.assertEqual(len(page.query_selector_all("#stageSidebar .ss-h")), 2)
        self.assertEqual(len(page.query_selector_all("#stageSidebar .ss-li")), 2)
        self.assertEqual(len(page.query_selector_all("#stageSidebar strong")), 1)
        self.assertEqual(len(page.query_selector_all("#stageSidebar code.ss-code")), 1)
        self.assertEqual(len(page.query_selector_all("#stageSidebar .ss-quote")), 1)
        self.assertEqual(len(page.query_selector_all("#stageSidebar del.ss-del")), 1)
        self.assertEqual(len(page.query_selector_all("#stageSidebar em")), 1)
        self.assertEqual(len(page.query_selector_all("#stageSidebar .ss-table")), 0)
        self.assertEqual(
            page.get_attribute("#stageSidebar [data-ss-body]", "tabindex"), "0")

        # 大屏覆盖层是另一份 DOM，独立解析结果必须同样生效。
        page.evaluate("enterBigScreen()")
        page.wait_for_function("!document.getElementById('bigscreen').hidden")
        self.assertFalse(page.evaluate("document.getElementById('bigscreenSidebar').hidden"))
        self.assertEqual(len(page.query_selector_all("#bigscreenSidebar .ss-h")), 2)
        self.assertEqual(len(page.query_selector_all("#bigscreenSidebar .ss-li")), 2)
        self.assertEqual(self._errors, [])

    def test_table_cells_keep_inline_format_and_alignment(self):
        page = self._open_page()
        self._set_status(STATUS_RICH_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        body = page.inner_text("#stageSidebar [data-ss-body]")
        self.assertNotIn("**", body)
        self.assertNotIn("`张伟`", body)
        self.assertEqual(len(page.query_selector_all("#stageSidebar th.is-center")), 1)
        self.assertEqual(len(page.query_selector_all("#stageSidebar td strong")), 1)
        self.assertEqual(len(page.query_selector_all("#stageSidebar td code.ss-code")), 1)
        links = page.query_selector_all("#stageSidebar td a.ss-link")
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].get_attribute("href"), "https://example.com/plan")
        self.assertEqual(links[0].get_attribute("rel"), "noopener noreferrer")
        # 不安全的链接不生成可点击节点，只保留可读文本。
        self.assertEqual(len(page.query_selector_all(
            "#stageSidebar a[href^='javascript']")), 0)
        self.assertIn("坏链", body)
        self.assertEqual(self._errors, [])

    def test_unsafe_html_links_and_images_are_not_executed(self):
        page = self._open_page()
        self._set_status(STATUS_UNSAFE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        self.assertEqual(len(page.query_selector_all("#stageSidebar script")), 0)
        self.assertEqual(len(page.query_selector_all("#stageSidebar img")), 0)
        self.assertEqual(len(page.query_selector_all(
            "#stageSidebar a[href^='javascript']")), 0)
        self.assertEqual(len(page.query_selector_all("#stageSidebar a.ss-link")), 0)
        body = page.inner_text("#stageSidebar [data-ss-body]")
        self.assertIn("<script>alert(1)</script>", body)
        self.assertIn("点我", body)
        self.assertEqual(self._errors, [])

    def test_overflow_shows_scroll_hint_and_scrolls(self):
        page = self._open_page()
        self._set_status(STATUS_LONG)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.wait_for_function(
            "!document.querySelector('#stageSidebar [data-ss-scroll-hint]').hidden")
        body = page.locator("#stageSidebar [data-ss-body]")
        before = body.evaluate("el => el.scrollTop")
        page.click("#stageSidebar [data-ss-scroll-hint]")
        page.wait_for_timeout(450)
        self.assertGreater(body.evaluate("el => el.scrollTop"), before)
        # 隐藏的大屏 DOM 先渲染、后进入大屏时，提示也必须重新出现。
        page.evaluate("enterBigScreen()")
        page.wait_for_function("!document.getElementById('bigscreen').hidden")
        page.wait_for_function(
            "!document.querySelector('#bigscreenSidebar [data-ss-scroll-hint]').hidden")
        self.assertEqual(self._errors, [])

    def test_wide_table_scrolls_inside_sidebar_on_narrow_screen(self):
        page = self._open_page()
        page.set_viewport_size({"width": 420, "height": 800})
        self._set_status(STATUS_WIDE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        metrics = page.evaluate("""() => {
            const wrap = document.querySelector('#stageSidebar .ss-table-wrap');
            const layout = document.querySelector('.stage-layout');
            return {
                wrapScroll: wrap.scrollWidth,
                wrapClient: wrap.clientWidth,
                layoutWidth: layout.getBoundingClientRect().width,
            };
        }""")
        self.assertGreater(metrics["wrapScroll"], metrics["wrapClient"])
        self.assertLessEqual(metrics["layoutWidth"], 421)
        self.assertEqual(self._errors, [])

    def test_duplicate_display_text_keeps_dom_and_new_speech_id_rebuilds(self):
        page = self._open_page()

        def emit(status, speech_id):
            page.evaluate(
                """({status, speechId, table}) => displaySubtitle({
                    status: status,
                    text: '接口验收安排已同步。',
                    _display_text: table,
                    _display_full: true,
                    _remote_speech_id: speechId,
                    speaker: 'host',
                })""",
                {"status": status, "speechId": speech_id, "table": RICH_TABLE},
            )

        emit("start", "speech-1")
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.evaluate("window.__firstTable = document.querySelector('#stageSidebar .ss-table')")
        emit("end", "speech-1")  # 同一合成单元的重复事件
        self.assertTrue(page.evaluate(
            "window.__firstTable === document.querySelector('#stageSidebar .ss-table')"))
        emit("start", "speech-2")  # 新播报：即使文字相同也必须刷新
        self.assertFalse(page.evaluate(
            "window.__firstTable === document.querySelector('#stageSidebar .ss-table')"))
        self.assertEqual(self._errors, [])

    def test_light_theme_keeps_table_legible(self):
        page = self._open_page("?theme=light")
        self.assertEqual(page.evaluate("document.documentElement.dataset.theme"), "light")
        self._set_status(STATUS_RICH_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        colors = page.evaluate("""() => {
            const td = document.querySelector('#stageSidebar .ss-table td');
            const th = document.querySelector('#stageSidebar .ss-table th');
            return {
                td: getComputedStyle(td).color,
                th: getComputedStyle(th).color,
                thBg: getComputedStyle(th).backgroundColor,
                h: getComputedStyle(document.querySelector('#stageSidebar .ss-h2')).color,
            };
        }""")
        self.assertEqual(colors["td"], "rgb(232, 233, 236)")
        self.assertEqual(colors["h"], "rgb(255, 255, 255)")
        self.assertEqual(colors["th"], "rgb(217, 219, 226)")
        self.assertNotEqual(colors["thBg"], "rgb(255, 255, 255)")
        self.assertEqual(self._errors, [])

    def test_channel_material_hides_when_meeting_closes(self):
        page = self._open_page()
        table = "| 指标 | 数值 |\n| --- | --- |\n| 覆盖率 | 92% |"
        page.evaluate(
            """(table) => displaySubtitle({
                status: 'start', text: '覆盖率 92%。', _display_text: table,
                _display_full: true, speaker: 'host', _remote_speech_id: 'speech-close',
            })""",
            table,
        )
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        closed = {"brain": {"state": "closed", "meeting_key": "stage-sidebar-test",
                            "host_log": []}}
        self._set_status(closed)
        page.wait_for_function("document.getElementById('stageSidebar').hidden === true")
        self.assertEqual(self._errors, [])

    def test_material_returns_after_meeting_closure(self):
        page = self._open_page()
        self._set_status(STATUS_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        closed = {"brain": {"state": "closed", "meeting_key": "stage-sidebar-test",
                            "host_log": STATUS_TABLE["brain"]["host_log"]}}
        self._set_status(closed)
        page.wait_for_function("document.getElementById('stageSidebar').hidden === true")
        self._set_status(STATUS_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        self.assertEqual(self._errors, [])

    def test_new_material_reopens_after_manual_close(self):
        page = self._open_page()
        self._set_status(STATUS_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.evaluate("closeStageSidebar()")
        page.wait_for_function("document.getElementById('stageSidebar').hidden === true")
        self._set_status(STATUS_RICH_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        self.assertIn("接口验收", page.inner_text("#stageSidebar [data-ss-body]"))
        self.assertEqual(self._errors, [])

    def test_escape_closes_normal_stage_panel(self):
        page = self._open_page()
        self._set_status(STATUS_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.keyboard.press("Escape")
        page.wait_for_function("document.getElementById('stageSidebar').hidden === true")
        self.assertFalse(page.evaluate(
            "document.querySelector('.stage-layout').classList.contains('has-sidebar')"))
        self.assertEqual(self._errors, [])

    def test_escape_priority_between_caption_drawer_and_material(self):
        page = self._open_page()
        self._set_status(STATUS_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.evaluate("openCaptionDrawer()")
        page.keyboard.press("Escape")
        self.assertFalse(page.evaluate(
            "document.getElementById('captionDrawer').classList.contains('open')"))
        self.assertFalse(page.evaluate("document.getElementById('stageSidebar').hidden"))
        page.keyboard.press("Escape")
        page.wait_for_function("document.getElementById('stageSidebar').hidden === true")
        self.assertEqual(self._errors, [])

    def test_host_tts_segments_and_partial_lists_do_not_open_sidebar(self):
        page = self._open_page()
        table = "| 指标 | 数值 |\n| --- | --- |\n| 覆盖率 | 92% |"
        # 主持链路的 TTS 分段：即便长得像表格，也不能当完整原稿。
        page.evaluate(
            """(table) => displaySubtitle({
                status: 'start', text: '覆盖率 92%。', _display_text: table,
                kind: 'answer', speaker: 'host', _trace_id: 'host-seg-1',
            })""",
            table,
        )
        # 主持链路的一句口语 bullet，没有 _display_full。
        page.evaluate(
            """() => displaySubtitle({
                status: 'start', text: '云服务：与AWS合作，',
                _display_text: '- 云服务：与AWS合作，',
                kind: 'answer', speaker: 'host', _trace_id: 'host-seg-2',
            })""",
        )
        # 编导台 echo 但只是一条分段 bullet：上屏门槛也应拦住。
        page.evaluate(
            """() => displaySubtitle({
                status: 'start', text: '云服务：与AWS合作，',
                _display_text: '- 云服务：与AWS合作，',
                _display_full: true, speaker: 'host', _remote_speech_id: 'short-1',
            })""",
        )
        page.wait_for_timeout(450)
        self.assertTrue(page.evaluate("document.getElementById('stageSidebar').hidden"))
        self.assertEqual(self._errors, [])

    def test_manual_echo_without_server_marker_still_shows(self):
        page = self._open_page()
        table = "| 指标 | 数值 |\n| --- | --- |\n| 覆盖率 | 92% |"
        # 服务端新标记要等重启；旧版 show 路由的 kind=manual 整段 echo 立即可用。
        page.evaluate(
            """(table) => displaySubtitle({
                status: 'start', text: '覆盖率 92%。', _display_text: table,
                kind: 'manual', speaker: 'host', _remote_speech_id: 'manual-1',
            })""",
            table,
        )
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        self.assertIn("覆盖率", page.inner_text("#stageSidebar [data-ss-body]"))
        self.assertEqual(self._errors, [])

    def test_datachannel_display_text_shows_table(self):
        page = self._open_page()
        table = "| 指标 | 数值 |\n| --- | --- |\n| 覆盖率 | 92% |\n| 延迟 | 300ms |"
        page.evaluate(
            """(table) => displaySubtitle({
                status: 'start',
                text: '覆盖率 92%，延迟 300ms。',
                _display_text: table,
                _display_full: true,
                speaker: 'host',
            })""",
            table,
        )
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        body = page.inner_text("#stageSidebar [data-ss-body]")
        self.assertIn("覆盖率", body)
        self.assertIn("92%", body)
        self.assertIn("300ms", body)
        self.assertEqual(self._errors, [])


if __name__ == "__main__":
    unittest.main()
