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
ARCHIVE_ITEMS = [
    # 30 条窗口之外的旧纪要：真实库里标题算在服务端命中，页面不再本地过滤 30 条。
    {
        "meeting_id": "mid0200-a1b2c3d4e5f6", "title": "旧会议 Alpha 预算复盘", "status": "closed",
        "file": "20260105-101500-202020.md", "mtime": 1767579300.0,
        "time": "01-05 10:15", "date": "2026-01-05", "clock": "10:15",
        "size": 820, "duration_s": 310,
        "agenda": ["预算复核"], "latest": False,
    },
    {
        "meeting_id": "mid0201-b1b2c3d4e5f6", "title": "历史会议 201 复盘", "status": "closed",
        "file": "20260104-090000-202021.md", "mtime": 1767498000.0,
        "time": "01-04 09:00", "date": "2026-01-04", "clock": "09:00",
        "size": 760, "duration_s": 180,
        "agenda": ["排期"], "latest": False,
    },
]
# 服务端全库：最近 4 份 + 窗口外旧纪要；无参接口只发前 30。
LIBRARY_ITEMS = ITEMS + ARCHIVE_ITEMS
SEARCH_LIMIT = 500

MARKDOWN = {
    "20261210-192037-409562.md": "# 会议纪要 2026-12-10 19:23\n\n## 议程\n1. 项目进展（1分钟，done）\n\n"
                                  "## 结论（decision）\n- 第一份结论｜负责人：张伟\n",
    "20261210-191304-322744.md": "# 会议纪要 2026-12-10 19:15\n\n## 议程\n1. 权限审计（1分钟，done）\n\n"
                                  "## 结论（decision）\n- 第二份结论｜负责人：张伟\n",
    "20261210-175652-342177.md": "# 会议纪要 2026-12-10 17:56\n\n"
                                  "## 结论（decision）\n- 第三份结论｜负责人：张伟\n",
    "20261209-104500-111111.md": "# 会议纪要 2026-12-09 10:45\n\n"
                                  "## 结论（decision）\n- 昨日结论｜负责人：张伟\n",
    "20260105-101500-202020.md": "# 会议纪要 2026-01-05 10:15\n\n## 结论（decision）\n"
                                  "- Alpha 预算复盘结论｜负责人：张伟\n",
    "20260104-090000-202021.md": "# 会议纪要 2026-01-04 09:00\n\n## 结论（decision）\n"
                                  "- 第 201 份旧纪要结论｜负责人：张伟\n",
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

# 服务端筛选契约（docs/MINUTES-LIST-QUERY.md）：q 匹配标题/日期/meeting_id，limit 1..500。
LIST_ROUTE = re.compile(r".*/api/host/minutes/list(?:\?|$)")


def make_list_route(recent_rows, search_rows=None):
    searchable = recent_rows if search_rows is None else search_rows

    def handler(route):
        query = parse_qs(urlparse(route.request.url).query)
        q = (query.get("q") or [""])[0].strip()
        raw_limit = (query.get("limit") or [""])[0].strip()
        limit, limit_given = 30, False
        if raw_limit:
            if not re.fullmatch(r"\d+", raw_limit) or not 1 <= int(raw_limit) <= SEARCH_LIMIT:
                route.fulfill(status=400, content_type="application/json",
                              body=json.dumps({"code": "invalid",
                                               "message": "limit 必须是 1–500 的整数"},
                                              ensure_ascii=False))
                return
            limit, limit_given = int(raw_limit), True
        if q:
            needle = q[:200].lower()
            hits = [item for item in searchable
                    if needle in (item.get("title") or "").lower()
                    or needle in (item.get("date") or "").lower()
                    or needle in (item.get("meeting_id") or "").lower()]
            data = {"dir": "test/meetings.db", "items": hits[:limit], "total": len(hits)}
        else:
            data = {"dir": "test/meetings.db", "items": recent_rows[:limit]}
            if limit_given:
                data["total"] = len(recent_rows)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"code": 0, "data": data}, ensure_ascii=False))
    return handler


# 无参只发最近 4 份；q 则在“全库”（含 30 条之外的旧纪要）里搜。
list_route = make_list_route(ITEMS, LIBRARY_ITEMS)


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
        page.route(LIST_ROUTE, make_list_route(
            ITEMS if items is None else items,
            LIBRARY_ITEMS if items is None else items))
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
        requests = []
        page.on("request", lambda r: requests.append(r.url)
                if "/api/host/minutes/list" in r.url else None)
        page.fill("#railSearch", "权限")
        page.wait_for_function("() => document.querySelectorAll('#railList .rail-item').length === 1")
        self.assertEqual(page.get_attribute("#railList .rail-item", "data-file"),
                         "20261210-191304-322744.md")
        # 议程/时刻不在服务端 q 的范围，仍保留为近 30 份的客户端补充。
        self.assertIn("近 4 份里议程/时间匹配 1 份", page.inner_text("#railSub"))
        # 输入框的筛选一定带 q 与 limit=500 打服务端，而不是本地过滤。
        sent = parse_qs(urlparse(requests[-1]).query)
        self.assertEqual(sent.get("q"), ["权限"])
        self.assertEqual(sent.get("limit"), ["500"])
        page.fill("#railSearch", "")
        page.wait_for_function("() => document.querySelectorAll('#railList .rail-item').length === 4")
        self.assertEqual(page.inner_text("#railSub").strip(), "最近 4 份 · 更早在会议历史")
        self.assertEqual(errors, [])
        context.close()

    def test_old_item_outside_recent_30_is_reachable_via_server_q(self):
        context, page, errors, _ = self.open_page()
        page.wait_for_selector("#railList .rail-item", timeout=10000)
        # 无参目录只有最近 4 份；修前本地过滤永远碰不到第 201 份的 Alpha。
        self.assertEqual(page.locator(
            '.rail-item[data-file="20260105-101500-202020.md"]').count(), 0)
        page.fill("#railSearch", "Alpha")
        page.press("#railSearch", "Enter")     # Enter 立即搜，不等 250ms 防抖
        page.wait_for_function("() => document.querySelectorAll('#railList .rail-item').length === 1")
        self.assertEqual(page.get_attribute("#railList .rail-item", "data-file"),
                         "20260105-101500-202020.md")
        self.assertEqual(page.inner_text("#railCount").strip(), "1")
        self.assertIn("全库命中 1 份", page.inner_text("#railSub"))
        self.assertEqual(page.inner_text("#railFoot").strip(), "共 1 份")
        page.click('#railList .rail-item[data-file="20260105-101500-202020.md"]')
        self.wait_doc(page, "Alpha 预算复盘结论")
        self.assertIn("file=20260105-101500-202020.md", page.url)
        # Esc 清空筛选回到最近 4 份；正文保持当前打开的旧纪要。
        page.press("#railSearch", "Escape")
        page.wait_for_function("() => document.querySelectorAll('#railList .rail-item').length === 4")
        self.assertIn("当前纪要不在最近 4 份", page.inner_text("#railSub"))
        self.assertEqual(errors, [])
        context.close()

    def test_no_match_search_shows_message(self):
        context, page, errors, _ = self.open_page()
        page.wait_for_selector("#railList .rail-item", timeout=10000)
        page.fill("#railSearch", "不存在的议程")
        page.wait_for_selector("#railList .rail-empty", timeout=5000)
        self.assertEqual(page.inner_text("#railSub").strip(), "没有匹配")
        self.assertEqual(page.inner_text("#railCount").strip(), "0")
        rail = page.inner_text("#railList")
        # #486：零结果不宣称「全库没有」；只列实际搜过的字段并给可用的收窄方式。
        self.assertNotIn("全库没有", rail)
        self.assertIn("没有标题、日期、会议编号或议程包含「不存在的议程」", rail)
        self.assertIn("日期可写 20261208 或 2026-12-08", rail)
        self.assertEqual(errors, [])
        context.close()

    def test_search_error_is_actionable_and_clear_recovers(self):
        context, page, errors, _ = self.open_page()
        page.wait_for_selector("#railList .rail-item", timeout=10000)

        def failing_route(route):
            query = parse_qs(urlparse(route.request.url).query)
            if query.get("q"):
                route.fulfill(status=500, content_type="application/json",
                              body=json.dumps({"code": "internal",
                                               "message": "Traceback: {\"raw\": true}"},
                                              ensure_ascii=False))
                return
            list_route(route)

        page.route(LIST_ROUTE, failing_route)
        page.fill("#railSearch", "Alpha")
        page.wait_for_function(
            "() => document.getElementById('railSub').textContent.indexOf('搜索失败') === 0")
        rail = page.inner_text("#railList")
        self.assertIn("纪要搜索暂时不可用（HTTP 500）", rail)
        self.assertIn("打开会议历史搜索", rail)
        # 错误提示是可操作的人话，不把接口原始 JSON/Traceback 抛给用户
        self.assertNotIn("Traceback", rail)
        self.assertNotIn("{", rail)
        self.assertEqual(page.inner_text("#railCount").strip(), "—")
        page.fill("#railSearch", "")
        page.wait_for_function("() => document.querySelectorAll('#railList .rail-item').length === 4")
        self.assertEqual(errors, [])
        context.close()

    def test_search_caps_at_500_and_explains(self):
        context, page, errors, _ = self.open_page()
        page.wait_for_selector("#railList .rail-item", timeout=10000)

        def capped_route(route):
            query = parse_qs(urlparse(route.request.url).query)
            if (query.get("q") or [""])[0].strip() != "历史会议":
                list_route(route)
                return
            items = [{
                "meeting_id": "midh%04d-c1c2c3d4e5f6" % index,
                "title": "历史会议 %d" % index, "status": "closed",
                "file": "hist-%03d.md" % index, "mtime": 1760000000.0 - index,
                "time": "01-01 10:00", "date": "2025-12-01", "clock": "10:00",
                "size": 100, "duration_s": 0, "agenda": [], "latest": index == 0,
            } for index in range(SEARCH_LIMIT)]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"code": 0, "data": {
                              "dir": "test/meetings.db", "items": items, "total": 601}},
                              ensure_ascii=False))

        page.route(LIST_ROUTE, capped_route)
        page.fill("#railSearch", "历史会议")
        page.wait_for_function("() => document.getElementById('railCount').textContent === '500'")
        sub = page.inner_text("#railSub")
        self.assertIn("全库命中 601 份", sub)
        self.assertIn("当前显示 500 份", sub)
        self.assertEqual(page.inner_text("#railFoot").strip(), "只显示前 500 份")
        self.assertEqual(page.locator("#railList .rail-note").count(), 1)
        self.assertIn("limit 500", page.inner_text("#railList .rail-note"))
        self.assertEqual(errors, [])
        context.close()

    def test_stale_search_is_aborted_and_late_result_ignored(self):
        context, page, errors, _ = self.open_page()
        page.wait_for_selector("#railList .rail-item", timeout=10000)
        failed = []
        page.on("requestfailed", lambda r: failed.append(r.url)
                if "/api/host/minutes/list" in r.url else None)
        held = []

        def delayed_route(route):
            query = parse_qs(urlparse(route.request.url).query)
            q = (query.get("q") or [""])[0]
            if q == "Alpha" and not held:
                held.append(route)      # 先挂起：模拟第一个请求很慢
                return
            list_route(route)

        page.route(LIST_ROUTE, delayed_route)
        page.fill("#railSearch", "Alpha")
        page.wait_for_timeout(700)
        self.assertEqual(len(held), 1, "Alpha 的旧请求没有被挂起")
        page.fill("#railSearch", "NoSuch")
        page.wait_for_timeout(700)
        page.wait_for_function(
            "() => document.getElementById('railSub').textContent === '没有匹配'")
        # 旧请求已取消；迟到的 Alpha 结果不能覆盖 NoSuch 的空结果。
        self.assertEqual(page.locator("#railList .rail-item").count(), 0)
        self.assertIn("NoSuch", page.inner_text("#railList"))
        self.assertTrue([url for url in failed if "q=Alpha" in url], failed)
        for route in held:
            try:
                route.abort()
            except Exception:
                pass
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
        self.assertAlmostEqual(
            page.evaluate("() => document.getElementById('railSearch').getBoundingClientRect().height"),
            44, places=0)
        overflow = page.evaluate(
            "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
        self.assertLessEqual(overflow, 1, "mobile horizontal overflow: %s" % overflow)
        rail_height = page.evaluate("() => document.getElementById('railList').clientHeight")
        self.assertLessEqual(rail_height, 240)
        # 搜索态（长结果文案 + 500 上限说明）同样不撑出横向滚动。
        page.fill("#railSearch", "Alpha")
        page.wait_for_function("() => document.querySelectorAll('#railList .rail-item').length === 1")
        searched_overflow = page.evaluate(
            "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
        self.assertLessEqual(searched_overflow, 1,
                             "mobile search overflow: %s" % searched_overflow)
        # #486 空态文案带着原样关键词：200 字符无空格的词也不能撑破左栏。
        long_query = "Z" * 160
        page.fill("#railSearch", long_query)
        page.wait_for_function(
            "() => document.getElementById('railSub').textContent === '没有匹配'")
        empty_overflow = page.evaluate(
            "() => { const rail = document.getElementById('railList');"
            " return rail.scrollWidth - rail.clientWidth; }")
        self.assertLessEqual(empty_overflow, 1,
                             "mobile empty-state overflow: %s" % empty_overflow)
        document_overflow = page.evaluate(
            "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
        self.assertLessEqual(document_overflow, 1,
                             "mobile empty-state page overflow: %s" % document_overflow)
        self.assertEqual(errors, [])
        context.close()


if __name__ == "__main__":
    unittest.main()
