"""纪要页左侧目录：多份纪要可切换、可筛选、深链选中，移动端不横向溢出。

用本地静态服务器 + Playwright 路由模拟接口，不接触 8010 的真实数据。
"""
import json
import re
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

ITEMS = [
    {
        "meeting_id": "host-baseline-v1", "title": "", "status": "closed",
        "file": "20261210-192037-409562.md", "mtime": 1796901807.0,
        "time": "12-10 19:23", "date": "2026-12-10", "clock": "19:23",
        "size": 1458, "duration_s": 170,
        "agenda": ["项目进展", "联调风险", "行动确认"], "latest": True,
    },
    {
        "meeting_id": "host-baseline-v1", "title": "", "status": "closed",
        "file": "20261210-191304-322744.md", "mtime": 1796901355.0,
        "time": "12-10 19:15", "date": "2026-12-10", "clock": "19:15",
        "size": 1554, "duration_s": 0,
        "agenda": ["权限审计", "发布窗口"], "latest": False,
    },
    {
        "meeting_id": "default", "title": "", "status": "closed",
        "file": "20261210-175652-342177.md", "mtime": 1796896811.0,
        "time": "12-10 17:56", "date": "2026-12-10", "clock": "17:56",
        "size": 900, "duration_s": 32,
        "agenda": [], "latest": False,
    },
    {
        "meeting_id": "default", "title": "", "status": "closed",
        "file": "20261209-104500-111111.md", "mtime": 1796811900.0,
        "time": "12-09 10:45", "date": "2026-12-09", "clock": "10:45",
        "size": 700, "duration_s": 180,
        "agenda": ["预算确认"], "latest": False,
    },
]

MARKDOWN = {
    "20261210-192037-409562.md": "# 会议纪要 2026-12-10 19:23\n\n## 议程\n1. 项目进展（1分钟，done）\n\n"
                                  "## 结论（decision）\n- 第一份结论｜负责人：张伟\n",
    "20261210-191304-322744.md": "# 会议纪要 2026-12-10 19:15\n\n## 议程\n1. 权限审计（1分钟，done）\n\n"
                                  "## 结论（decision）\n- 第二份结论｜负责人：张伟\n",
    "20261210-175652-342177.md": "# 会议纪要 2026-12-10 17:56\n\n"
                                  "## 结论（decision）\n- 第三份结论｜负责人：张伟\n",
    "20261209-104500-111111.md": "# 会议纪要 2026-12-09 10:45\n\n"
                                  "## 结论（decision）\n- 昨日结论｜负责人：张伟\n",
}


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def handle_error(self, request, client_address):
        pass


def json_route(payload):
    def handler(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(payload, ensure_ascii=False))
    return handler


def minutes_route(route):
    file_name = parse_qs(urlparse(route.request.url).query).get("file", [""])[0]
    body = MARKDOWN.get(file_name)
    if body is None:
        route.fulfill(status=404, content_type="application/json",
                      body=json.dumps({"code": "invalid", "message": "minutes not ready"}))
        return
    route.fulfill(status=200, content_type="text/markdown", body=body)


DOC_ROUTE = re.compile(r".*/api/host/minutes(?:\?|$)")
# #326 待办执行接口：本文件专注目录/复制，桩成 404 并校验页面不崩。
ACTIONS_ROUTE = re.compile(r".*/api/host/minutes/actions(?:\?|$)")
LABELS_ROUTE = re.compile(r".*/api/host/speaker-labels(?:\?|$)")


class MinutesPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as exc:  # pragma: no cover - 环境无 playwright 时跳过
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(QuietHandler, directory=str(WEB_DIR))
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def open_page(self, path="/minutes.html", items=None, doc_status=200, viewport=None):
        context = self.browser.new_context(viewport=viewport or {"width": 1440, "height": 900})
        page = context.new_page()
        errors, console_errors = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        # 会议主线横幅（另一工作流）会轮询这两个接口，桩掉避免 404 噪音
        page.route("**/api/host/status", json_route({"code": 0, "data": {"running": False}}))
        page.route("**/api/show/state", json_route(
            {"code": 0, "data": {"revision": 0, "meeting": {"running": False}, "lease": None}}))
        page.route("**/api/host/minutes/list", json_route(
            {"code": 0, "data": {"dir": "test/meetings.db", "items": ITEMS if items is None else items}}))
        page.route(DOC_ROUTE, minutes_route if doc_status == 200 else self._missing_route)
        page.route(ACTIONS_ROUTE, json_route(
            {"code": 0, "data": {"meeting_id": "", "meeting_key": "", "actions": []}}))
        page.route(LABELS_ROUTE, json_route({"code": 0, "data": []}))
        page.goto(self.base_url + path, wait_until="load", timeout=20000)
        return context, page, errors, console_errors

    @staticmethod
    def _missing_route(route):
        route.fulfill(status=404, content_type="application/json",
                      body=json.dumps({"code": "invalid", "message": "minutes not ready"}))

    def wait_doc(self, page, marker):
        page.wait_for_function(
            "marker => document.getElementById('paper').innerText.includes(marker)",
            arg=marker, timeout=10000)

    def assert_toolbar(self, page):
        """顶栏不再暴露原始 Markdown 入口；复制/导出文案必须与真实行为一致（#247）。"""
        self.assertEqual(page.locator("#rawLink").count(), 0)
        # 「复制全文」是真实控件（说明里承诺的「阅读、复制、导出」要能兑现）
        self.assertEqual(page.locator("#copyMinutes").count(), 1)
        self.assertIn("复制", page.inner_text("#copyMinutes"))
        self.assertEqual(page.get_attribute("#copyMinutes", "aria-label"), "复制纪要全文")
        # 「下载 PDF」实际是 window.print()，文案要写清楚
        self.assertEqual(page.get_attribute("#downloadPdf", "aria-label"), "打印 / 另存为 PDF")
        self.assertEqual(page.get_attribute("#downloadPdf", "onclick"), "window.print()")
        self.assertIn("打印", page.inner_text("#downloadPdf"))
        self.assertEqual(page.locator("#downloadPdf svg").count(), 1)

    def test_rail_lists_all_meetings_and_opens_latest(self):
        context, page, errors, console_errors = self.open_page()
        page.wait_for_selector("#railList .rail-item", timeout=10000)
        self.assertEqual(page.locator("#railList .rail-item").count(), len(ITEMS))
        self.assertEqual(page.inner_text("#railCount").strip(), str(len(ITEMS)))
        rail_text = page.inner_text("#railList")
        for agenda in ("项目进展", "权限审计", "预算确认"):
            self.assertIn(agenda, rail_text)
        # 最新一份默认被选中并加载
        self.assertEqual(page.locator(".rail-item.is-active").count(), 1)
        self.assertEqual(page.get_attribute(".rail-item.is-active", "data-file"), ITEMS[0]["file"])
        self.assertIn("最新", page.inner_text(".rail-item.is-active"))
        self.wait_doc(page, "第一份结论")
        self.assertIn("19:23", page.title())
        self.assert_toolbar(page)
        self.assertEqual(errors, [])
        self.assertEqual(console_errors, [])
        context.close()

    def test_clicking_rail_item_switches_document_and_url(self):
        context, page, errors, _ = self.open_page()
        page.wait_for_selector("#railList .rail-item", timeout=10000)
        self.wait_doc(page, "第一份结论")
        page.locator('.rail-item[data-file="20261210-191304-322744.md"]').click()
        self.wait_doc(page, "第二份结论")
        self.assertEqual(page.get_attribute(".rail-item.is-active", "data-file"),
                         "20261210-191304-322744.md")
        self.assertIn("file=20261210-191304-322744.md", page.url)
        self.assert_toolbar(page)
        # 没有可用时长时不编造时长
        self.assertEqual(page.locator(
            '.rail-item[data-file="20261210-191304-322744.md"] .rail-dur').count(), 0)
        self.assertEqual(errors, [])
        context.close()

    def test_search_filters_agenda_and_can_be_cleared(self):
        context, page, errors, _ = self.open_page()
        page.wait_for_selector("#railList .rail-item", timeout=10000)
        page.fill("#railSearch", "权限")
        page.wait_for_function("() => document.querySelectorAll('#railList .rail-item').length === 1")
        self.assertEqual(page.get_attribute("#railList .rail-item", "data-file"),
                         "20261210-191304-322744.md")
        self.assertEqual(page.inner_text("#railSub").strip(), "最近 4 份中筛出 1 份")
        page.fill("#railSearch", "")
        page.wait_for_function("() => document.querySelectorAll('#railList .rail-item').length === 4")
        self.assertEqual(errors, [])
        context.close()

    def test_no_match_search_shows_message(self):
        context, page, errors, _ = self.open_page()
        page.wait_for_selector("#railList .rail-item", timeout=10000)
        page.fill("#railSearch", "不存在的议程")
        page.wait_for_selector("#railList .rail-empty", timeout=5000)
        self.assertEqual(page.inner_text("#railSub").strip(), "最近 4 份里没有匹配")
        self.assertEqual(page.inner_text("#railCount").strip(), "0")
        self.assertEqual(errors, [])
        context.close()

    def test_deep_link_opens_requested_file(self):
        context, page, errors, _ = self.open_page("/minutes.html?file=20261209-104500-111111.md")
        page.wait_for_selector("#railList .rail-item", timeout=10000)
        self.wait_doc(page, "昨日结论")
        self.assertEqual(page.get_attribute(".rail-item.is-active", "data-file"),
                         "20261209-104500-111111.md")
        self.assert_toolbar(page)
        self.assertEqual(errors, [])
        context.close()

    def test_empty_library_keeps_rail_and_explains(self):
        context, page, errors, _ = self.open_page(items=[], doc_status=404)
        page.wait_for_selector("#railList .rail-empty", timeout=5000)
        self.assertIn("还没有纪要", page.inner_text("#railList"))
        page.wait_for_selector("#paper .empty-copy h3", timeout=10000)
        self.assertIn("还没有可显示的纪要", page.inner_text("#paper"))
        self.assertEqual(errors, [])
        context.close()

    def test_copy_button_copies_full_text_and_toasts(self):
        context, page, errors, console_errors = self.open_page()
        page.wait_for_selector("#railList .rail-item", timeout=10000)
        self.wait_doc(page, "第一份结论")
        page.wait_for_function(
            "() => !document.getElementById('copyMinutes').disabled", timeout=10000)
        # 用页面内探针替掉剪贴板，真点按钮、取实际写进剪贴板的文本
        page.evaluate("""() => {
            window.__copied = null;
            Object.defineProperty(navigator, 'clipboard', {
                configurable: true,
                value: {writeText: (text) => { window.__copied = text; return Promise.resolve(); }},
            });
        }""")
        page.click("#copyMinutes")
        page.wait_for_function("() => window.__copied !== null", timeout=5000)
        copied = page.evaluate("() => window.__copied")
        paper_text = page.inner_text("#paper")
        self.assertIn("第一份结论", copied)
        self.assertIn("议程", copied)
        # 复制的是当前显示的整份正文（全文），不是只言片语
        self.assertEqual(copied.strip(), paper_text.strip())
        page.wait_for_selector("#copyToast.is-visible", timeout=3000)
        self.assertIn("已复制", page.inner_text("#copyToast"))
        self.assertEqual(errors, [])
        self.assertEqual(console_errors, [])
        context.close()

    def test_copy_button_falls_back_when_clipboard_api_missing(self):
        context, page, errors, _ = self.open_page()
        page.wait_for_selector("#railList .rail-item", timeout=10000)
        self.wait_doc(page, "第一份结论")
        page.wait_for_function(
            "() => !document.getElementById('copyMinutes').disabled", timeout=10000)
        page.evaluate("""() => {
            window.__execCalls = [];
            window.__execValue = '';
            Object.defineProperty(navigator, 'clipboard', {configurable: true, value: undefined});
            document.execCommand = (cmd) => {
                window.__execCalls.push(cmd);
                const area = document.querySelector('textarea[data-copy-fallback]');
                window.__execValue = area ? area.value : '';
                return true;
            };
        }""")
        page.click("#copyMinutes")
        page.wait_for_function("() => window.__execCalls.length > 0", timeout=5000)
        calls = page.evaluate("() => window.__execCalls")
        self.assertEqual(calls, ["copy"])
        fallback_value = page.evaluate("() => window.__execValue")
        self.assertIn("第一份结论", fallback_value)
        page.wait_for_selector("#copyToast.is-visible", timeout=3000)
        # 回退用的临时 textarea 不能留在页面上
        self.assertEqual(page.locator("textarea[data-copy-fallback]").count(), 0)
        self.assertEqual(errors, [])
        context.close()

    def test_mobile_layout_does_not_overflow_horizontally(self):
        context, page, errors, _ = self.open_page(viewport={"width": 390, "height": 844})
        page.wait_for_selector("#railList .rail-item", timeout=10000)
        self.wait_doc(page, "第一份结论")
        overflow = page.evaluate(
            "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
        self.assertLessEqual(overflow, 1, "mobile horizontal overflow: %s" % overflow)
        rail_height = page.evaluate("() => document.getElementById('railList').clientHeight")
        self.assertLessEqual(rail_height, 240)
        self.assertEqual(errors, [])
        context.close()


if __name__ == "__main__":
    unittest.main()
