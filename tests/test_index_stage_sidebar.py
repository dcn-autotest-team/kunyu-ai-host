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
        # 自动收起有最短停留：刚上屏的表格不能 1 秒内就被下一轮状态撤掉。
        page.wait_for_timeout(500)
        self.assertFalse(page.evaluate("document.getElementById('stageSidebar').hidden"))
        page.wait_for_function(
            "document.getElementById('stageSidebar').hidden === true"
        )
        self.assertFalse(page.evaluate(
            "document.querySelector('.stage-layout').classList.contains('has-sidebar')"))
        self.assertEqual(self._errors, [])

    def test_sidebar_overlays_without_resizing_video(self):
        page = self._open_page()
        # >1400 是广播覆盖层；<=1400 也保留右侧覆盖（见下一条用例）。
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

    def test_1366_keeps_video_visible_with_right_overlay(self):
        # 1366/1440 投影是广播尺寸：资料层必须收窄成右侧覆盖层，不能用
        # 整屏 sheet 把数字人和口型一起盖住（现场会误判成掉线）。
        page = self._open_page()
        page.set_viewport_size({"width": 1366, "height": 768})
        frame_before = page.locator("#videoFrame").bounding_box()
        self._set_status(STATUS_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.wait_for_timeout(400)
        rect = page.locator("#stageSidebar").bounding_box()
        frame = page.locator("#videoFrame").bounding_box()
        view = page.viewport_size
        self.assertEqual(
            page.locator("#stageSidebar").evaluate(
                "el => getComputedStyle(el).position"), "absolute")
        self.assertLessEqual(rect["width"], view["width"] * 0.5 + 1)
        self.assertLess(rect["width"], frame["width"])
        self.assertLessEqual(rect["height"], frame["height"] + 1)
        self.assertNotIn("sidebar-sheet-open", page.evaluate("document.body.className"))
        # 视频尺寸不变，右侧只是覆盖，不是重排。
        self.assertAlmostEqual(frame_before["width"], frame["width"], delta=0.5)
        self.assertAlmostEqual(frame_before["height"], frame["height"], delta=0.5)
        self.assertIn("has-sidebar", page.locator("#videoFrame").get_attribute("class") or "")
        self.assertEqual(self._errors, [])

    def test_program_graphic_two_box_and_pagination(self):
        # Show Control 的正式资料：默认两栏构图，数字人缩进左 62%，资料右 38%；
        # 表格按 6 行分页、表头重复、页码写在类型徽标里。
        page = self._open_page()
        page.set_viewport_size({"width": 1600, "height": 1000})
        rows = "\n".join("| 项目%d | 完成 | 张三 |" % i for i in range(1, 9))
        table = "| 项目 | 状态 | 负责人 |\n| --- | --- | --- |\n" + rows
        graphic = {"id": "g-test", "title": "联调验收", "layout": "side",
                   "text": table, "citations": [], "page": 1, "pages": 2}
        page.evaluate(
            "(g) => window.kunyuApplyProgramGraphic(g, 'avatar_live')", graphic)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.wait_for_timeout(400)
        frame = page.locator("#videoFrame").bounding_box()
        side = page.locator("#stageSidebar").bounding_box()
        video = page.locator("#video").bounding_box()
        classes = page.locator("#videoFrame").get_attribute("class") or ""
        self.assertIn("has-graphic", classes)
        self.assertIn("graphic-side", classes)
        self.assertIn("is-docked",
                      page.locator("#stageSidebar").get_attribute("class") or "")
        self.assertEqual(
            page.locator("#stageSidebar").evaluate(
                "el => getComputedStyle(el).position"), "absolute")
        self.assertGreaterEqual(side["width"], frame["width"] * 0.30)
        self.assertLessEqual(side["width"], frame["width"] * 0.40)
        self.assertGreaterEqual(video["width"], frame["width"] * 0.55)
        self.assertLessEqual(video["width"], frame["width"] * 0.65)
        kind = page.inner_text("#stageSidebar [data-ss-kind]")
        self.assertIn("表格", kind)
        self.assertIn("1/2", kind)
        self.assertLessEqual(
            page.locator("#stageSidebar .ss-table tbody tr").count(), 6)

        page.evaluate(
            """(g) => window.kunyuApplyProgramGraphic(
                 Object.assign({}, g, {page: 2}), 'avatar_live')""", graphic)
        page.wait_for_function(
            "document.getElementById('stageSidebar').innerText.includes('2/2')")
        self.assertGreaterEqual(
            page.locator("#stageSidebar .ss-table tbody tr").count(), 1)
        self.assertIn("项目7", page.inner_text("#stageSidebar [data-ss-body]"))

        # 离开 avatar_live（如 holding/PANIC）图形必须下屏，不能压在安全画面上。
        page.evaluate(
            "(g) => window.kunyuApplyProgramGraphic(g, 'holding')", graphic)
        page.wait_for_function("document.getElementById('stageSidebar').hidden === true")
        self.assertNotIn("has-graphic",
                         page.locator("#videoFrame").get_attribute("class") or "")
        self.assertEqual(self._errors, [])

    def test_program_graphic_frozen_page_rows_keeps_all_rows(self):
        # 编导台冻结的 page_rows 优先于舞台自己的视口高度：即使舞台较矮，
        # 也按同一份 3 页切分，12 行数据逐页全部可见且不重不漏。
        page = self._open_page()
        page.set_viewport_size({"width": 1440, "height": 720})
        rows = "\n".join(
            "| %d | 重点工程%d | 负责人%d | 里程碑事项%d | %d%% |"
            % (i, i, i, i, 90 + i) for i in range(1, 13))
        table = ("### 年度战略重点跟踪表\n\n"
                 "| 序号 | 项目 | 负责人 | 关键里程碑 | 目标值 |\n"
                 "|---|---|---|---|---|\n" + rows)
        graphic = {"id": "g-long", "title": "年度战略重点跟踪表", "layout": "side",
                   "text": table, "citations": [], "page": 1, "pages": 3,
                   "page_rows": 6}
        page.evaluate(
            "(g) => window.kunyuApplyProgramGraphic(g, 'avatar_live')", graphic)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.wait_for_function(
            "document.querySelector('#stageSidebar [data-ss-kind]').textContent.includes('1/3')")
        seen = []
        counts = []
        for number in range(1, 4):
            if number > 1:
                page.evaluate(
                    """(g) => window.kunyuApplyProgramGraphic(
                         Object.assign({}, g, {page: %d}), 'avatar_live')""" % number,
                    graphic)
                page.wait_for_function(
                    "document.querySelector('#stageSidebar [data-ss-kind]').textContent.includes('%d/3')" % number)
            page.wait_for_timeout(120)
            cells = page.locator(
                "#stageSidebar .ss-table tbody tr td:first-child").all_inner_texts()
            counts.append(len(cells))
            seen.extend(cell.strip() for cell in cells)
            self.assertIn("3", page.inner_text("#stageSidebar [data-ss-kind]"))
        self.assertEqual(counts, [5, 6, 1])
        self.assertEqual(seen, [str(i) for i in range(1, 13)])
        self.assertEqual(self._errors, [])

    def test_program_graphic_mismatched_page_count_keeps_all_rows(self):
        # 兼容旧状态：服务端只写 pages=1 而没有分页参数时，舞台不能仅在 DOM
        # 里放第 1 页两行；应退回整段资料（可滚动）展示全部 12 行。
        page = self._open_page()
        page.set_viewport_size({"width": 1440, "height": 757})
        rows = "\n".join("| %d | 重点工程%d | 负责人%d |" % (i, i, i)
                          for i in range(1, 13))
        table = "| 序号 | 项目 | 负责人 |\n| --- | --- | --- |\n" + rows
        graphic = {"id": "g-legacy", "title": "长表格", "layout": "side",
                   "text": table, "citations": [], "page": 1, "pages": 1}
        page.evaluate(
            "(g) => window.kunyuApplyProgramGraphic(g, 'avatar_live')", graphic)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.wait_for_timeout(250)
        body = page.inner_text("#stageSidebar [data-ss-body]")
        for index in range(1, 13):
            self.assertIn("重点工程%d" % index, body)
        self.assertEqual(
            page.locator("#stageSidebar .ss-table tbody tr").count(), 12)
        self.assertNotIn("/", page.inner_text("#stageSidebar [data-ss-kind]"))
        self.assertEqual(self._errors, [])

    def test_show_control_suppresses_host_log_auto_material(self):
        # v1 控制面生效时，资料只认编导台 TAKE 的 graphic；host_log 轮询不能
        # 再自动把答疑表格弹上屏（这就是“闪一下”的来源）。
        page = self._open_page()
        page.evaluate("window.__kunyuShowControl = true")
        self._set_status(STATUS_TABLE)
        page.wait_for_timeout(600)
        self.assertTrue(page.evaluate("document.getElementById('stageSidebar').hidden"))
        self.assertEqual(self._errors, [])

    def test_graphic_over_shoulder_keeps_full_video(self):
        page = self._open_page()
        table = "| 指标 | 数值 |\n| --- | --- |\n| 覆盖率 | 92% |"
        graphic = {"id": "g-over", "title": "指标", "layout": "over_shoulder",
                   "text": table, "citations": [], "page": 1, "pages": 1}
        page.evaluate(
            "(g) => window.kunyuApplyProgramGraphic(g, 'avatar_live')", graphic)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.wait_for_timeout(300)
        frame = page.locator("#videoFrame").bounding_box()
        video = page.locator("#video").bounding_box()
        self.assertIn("graphic-over",
                      page.locator("#videoFrame").get_attribute("class") or "")
        self.assertIn("is-over",
                      page.locator("#stageSidebar").get_attribute("class") or "")
        self.assertGreaterEqual(video["width"], frame["width"] * 0.95)
        self.assertEqual(self._errors, [])

    def test_program_graphic_full_layout_uses_graphic_title(self):
        # 整屏资料（layout=full）头部标题沿用编导台 TAKE 的 graphic.title；
        # 没有 title（或非整屏版式）时保持默认「会议资料」，不残留上一条。
        page = self._open_page()
        page.set_viewport_size({"width": 1280, "height": 720})
        graphic = {"id": "a" * 32, "title": "E2E 全屏资料", "layout": "full",
                   "text": "| 项目 | 状态 |\n| --- | --- |\n| 联调 | 完成 |",
                   "citations": [], "page": 1, "pages": 1}
        page.evaluate(
            "(g) => window.kunyuApplyProgramGraphic(g, 'avatar_live')", graphic)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.wait_for_timeout(500)
        self.assertEqual(page.inner_text("#stageSidebar .ss-title"), "E2E 全屏资料")
        self.assertIn("E2E 全屏资料", page.inner_text("#stageSidebar .ss-head"))
        # 同一份资料的重复事件（sig 不变、走保留 DOM 分支）也不能丢标题。
        page.evaluate(
            "(g) => window.kunyuApplyProgramGraphic(Object.assign({}, g), 'avatar_live')",
            graphic)
        page.wait_for_timeout(400)
        self.assertEqual(page.inner_text("#stageSidebar .ss-title"), "E2E 全屏资料")
        # 换一条没有标题的资料：回到默认文案。
        page.evaluate(
            """(g) => window.kunyuApplyProgramGraphic(
                 Object.assign({}, g, {id: 'b' * 32, title: ''}), 'avatar_live')""",
            graphic)
        page.wait_for_timeout(500)
        self.assertEqual(page.inner_text("#stageSidebar .ss-title"), "会议资料")
        self.assertEqual(self._errors, [])

    def test_normal_sheet_does_not_cover_bigscreen(self):
        page = self._open_page()  # 1280：右侧覆盖层；进大屏时让位给大屏资料层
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

    def _assert_theme_contrast(self, theme):
        """浮层（默认，盖在视频上）在该主题下的可读性与层次。

        规则（2026-12-10 用户确认，同日二次调整）：盖住画面时用半透明玻璃
        （0.55≤α<1，α<0.8 时必须同时有背景模糊，否则正文会糊）；
        不盖画面（两栏/整屏）必须与页面面色一致，见 _assert_docked_uses_page_surface。
        对比度用 WCAG 算，不锁具体色号。
        """
        page = self._open_page(f"?theme={theme}")
        self.assertEqual(page.evaluate("document.documentElement.dataset.theme"), theme)
        self._set_status(STATUS_RICH_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        measured = page.evaluate("""() => {
            const rgb = (s) => s.match(/[0-9.]+/g).slice(0, 3).map(Number);
            const alpha = (s) => { const m = s.match(/[0-9.]+/g).map(Number);
                return m.length > 3 ? m[3] : 1; };
            const lum = (c) => {
                const f = (v) => { v /= 255; return v <= .03928 ? v / 12.92
                    : Math.pow((v + .045) / 1.055, 2.4); };
                return .2126 * f(c[0]) + .7152 * f(c[1]) + .0722 * f(c[2]);
            };
            const ratio = (a, b) => {
                const la = lum(a), lb = lum(b);
                return (Math.max(la, lb) + .05) / (Math.min(la, lb) + .05);
            };
            const panel = getComputedStyle(document.querySelector('#stageSidebar'));
            const td = getComputedStyle(document.querySelector('#stageSidebar .ss-table td'));
            const th = getComputedStyle(document.querySelector('#stageSidebar .ss-table th'));
            return {
                panelAlpha: alpha(panel.backgroundColor),
                panelLum: lum(rgb(panel.backgroundColor)),
                panelBlur: panel.backdropFilter || panel.webkitBackdropFilter || 'none',
                tdLum: lum(rgb(td.color)),
                bodyRatio: ratio(rgb(td.color), rgb(panel.backgroundColor)),
                thRatio: ratio(rgb(th.color), rgb(th.backgroundColor)),
            };
        }""")
        self.assertGreaterEqual(measured["bodyRatio"], 7.0, f"{theme}: 正文对底色对比度不足")
        self.assertGreaterEqual(measured["thRatio"], 4.5, f"{theme}: 表头对比度不足")
        # 浮层必须半透明（能看出下面还有画面），但不能薄到看不清字。
        self.assertLess(measured["panelAlpha"], 1.0, f"{theme}: 浮层应当半透明")
        self.assertGreaterEqual(measured["panelAlpha"], .55, f"{theme}: 浮层过透，正文会糊")
        # 底色薄于 0.8 时必须用背景模糊托底：视频/海报在面板后面，
        # 没有模糊的话再稳的底色也会被花纹吃掉。
        if measured["panelAlpha"] < .8:
            self.assertNotEqual(measured["panelBlur"], "none",
                                f"{theme}: 玻璃底色 {measured['panelAlpha']} 必须配背景模糊")
        if theme == "light":
            self.assertGreater(measured["panelLum"], .8, "浅色主题下浮层应是浅底")
            self.assertLess(measured["tdLum"], .2, "浅色主题下正文应是深字")
        else:
            self.assertLess(measured["panelLum"], .1, "深色主题下浮层应是深底")
            self.assertGreater(measured["tdLum"], .7, "深色主题下正文应是浅字")
        self.assertEqual(self._errors, [])

    def _assert_docked_uses_page_surface(self, theme):
        """两栏（is-docked）在“有数字人画面可让位”时必须用页面卡片面色。

        待机海报态没有可让位的画面，资料层其实是盖在海报上，按浮层（半透明）处理；
        这里把海报（#videoEmpty）隐藏模拟已出画面，再验证实体面色。
        """
        page = self._open_page(f"?theme={theme}")
        self._set_status(STATUS_RICH_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.evaluate("""() => {
            const start = document.getElementById('btnStart');
            if (start) start.hidden = true;
            const empty = document.getElementById('videoEmpty');
            if (empty) empty.classList.add('hide');   // 首帧到了：海报退场，只留直播画面
            document.getElementById('stageSidebar').classList.add('is-docked');
        }""")
        measured = page.evaluate("""() => {
            const rgb = (s) => {
                if (s.startsWith('#')) {
                    let h = s.slice(1);
                    if (h.length === 3) h = h.split('').map((c) => c + c).join('');
                    return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
                }
                return s.match(/[0-9.]+/g).slice(0, 3).map(Number);
            };
            const alpha = (s) => { const m = s.match(/[0-9.]+/g).map(Number);
                return m.length > 3 ? m[3] : 1; };
            const el = document.querySelector('#stageSidebar');
            const panel = getComputedStyle(el);
            const root = getComputedStyle(document.documentElement);
            const token = root.getPropertyValue('--kt-surface-solid').trim();
            return {
                panel: rgb(panel.backgroundColor).join(','),
                alpha: alpha(panel.backgroundColor),
                pageCard: rgb(token).join(','),
            };
        }""")
        self.assertEqual(measured["alpha"], 1, f"{theme}: 两栏不该半透明（它不盖画面）")
        self.assertEqual(measured["panel"], measured["pageCard"],
                         f"{theme}: 两栏应与页面卡片同色 {measured}")
        self.assertEqual(self._errors, [])

    def _assert_standby_docked_is_overlay(self, theme):
        """待机海报态：没有数字人可让位，面板盖在海报上，必须是半透明浮层。"""
        page = self._open_page(f"?theme={theme}")
        self._set_status(STATUS_RICH_TABLE)
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.evaluate("document.getElementById('stageSidebar').classList.add('is-docked')")
        alpha = page.evaluate("""() => {
            const s = getComputedStyle(document.getElementById('stageSidebar'));
            const m = s.backgroundColor.match(/[0-9.]+/g).map(Number);
            return m.length > 3 ? m[3] : 1;
        }""")
        self.assertLess(alpha, 1, f"{theme}: 待机海报态下面的资料层应是半透明浮层")
        self.assertEqual(self._errors, [])

    def test_light_theme_sidebar_is_light_with_dark_text(self):
        self._assert_theme_contrast("light")

    def test_dark_theme_sidebar_is_dark_with_light_text(self):
        self._assert_theme_contrast("dark")

    def test_light_theme_docked_sidebar_matches_page_card(self):
        self._assert_docked_uses_page_surface("light")

    def test_dark_theme_docked_sidebar_matches_page_card(self):
        self._assert_docked_uses_page_surface("dark")

    def test_standby_docked_sidebar_is_translucent_overlay(self):
        self._assert_standby_docked_is_overlay("light")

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

    def test_chat_stream_fragments_do_not_open_sidebar(self):
        # LLM chat 的 _display_text 是逐句 TTS 片段：片段里恰好带两个标题时
        # 会被 isStructured 当成资料，弹 1.5s 又消失。服务端 chat 分支标
        # _display_partial，舞台资料层必须拒收；字幕不受影响。
        page = self._open_page()
        chunk = ("\n\n## 第一章：远古传说与文明起源\n\n"
                 "### 一、盘古开天与女娲造人\n\n"
                 "在遥远的上古时代，中国大地上流传着各种美丽的传说。")
        page.evaluate(
            """(chunk) => displaySubtitle({
                status: 'start', text: '第一章：远古传说。',
                kind: 'manual', _display_partial: true,
                _display_text: chunk, _remote_speech_id: 42,
            })""",
            chunk,
        )
        page.wait_for_timeout(500)
        self.assertTrue(page.evaluate("document.getElementById('stageSidebar').hidden"))
        # 字幕仍按 _display_text 正常出现，只是不进资料层。
        page.wait_for_timeout(1600)
        self.assertTrue(page.evaluate("document.getElementById('stageSidebar').hidden"))
        self.assertEqual(self._errors, [])

    def test_channel_material_survives_status_polls_without_meeting(self):
        # 编导台直控（echo 整段原稿）时没有会议 brain；资料不能因为 1.5s
        # 状态轮询看到 brain=null 就被撤掉，否则现场只看到一闪。
        page = self._open_page()
        table = "| 指标 | 数值 |\n| --- | --- |\n| 覆盖率 | 92% |"
        page.evaluate(
            """(table) => displaySubtitle({
                status: 'start', text: '覆盖率 92%。',
                kind: 'manual', _display_full: true,
                _display_text: table, _remote_speech_id: 'echo-1',
            })""",
            table,
        )
        page.wait_for_function("!document.getElementById('stageSidebar').hidden")
        page.evaluate("pollStageSidebar()")
        page.wait_for_timeout(2000)  # 跨过至少一次 1.5s 轮询
        self.assertFalse(page.evaluate("document.getElementById('stageSidebar').hidden"))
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
