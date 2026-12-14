"""#246 会议历史页手机端（390 宽）表头与行内单元格数必须一致，且「时长」「状态」仍可见。

复现（改前）：390 宽下 `thead th` 可见 4 列（日期/会议/纪要/操作），
`tbody tr` 有 6 个单元格但只显示 4 个——被 CSS 硬藏的正是「时长」「状态」。

断言：
1. 390 宽：可见 `thead th` 数量 === 每行可见单元格数量（表格结构正确）；
2. 「状态」文字在手机端仍出现（已结束/进行中），且不靠整列硬藏；
3. 「时长」信息在手机端仍可读（折叠进日期第二行小字），不再整列消失；
4. 390 宽无横向溢出。

用本地静态服务 + Playwright 路由模拟 /api/history/meetings，不接触 8010 真实数据。
"""
import json
import re
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

CLOSED = {
    "instance_id": "5f6a7b8c9d0e4f1a2b3c4d5e6f708192",
    "meeting_key": "20261210-100000-111111",
    "title": "产品评审会", "started_at": "2026-12-10 10:00", "ended_at": "2026-12-10 10:41",
    "state": "closed", "duration_seconds": 2460, "has_minutes": True,
    "minutes_ref": "20261210-100000-111111", "host": "",
}
LIVE = {
    "instance_id": "6a7b8c9d0e1f4a2b3c4d5e6f70819203",
    "meeting_key": "20261211-140000-222222",
    "title": "客户沟通会", "started_at": "2026-12-11 14:00", "ended_at": "",
    "state": "live", "duration_seconds": 125, "has_minutes": False,
    "minutes_ref": None, "host": "",
}
ITEMS = [CLOSED, LIVE]


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def handle_error(self, request, client_address):
        pass


def _matches_q(item, q):
    if not q:
        return True
    return q in " ".join([item.get("title") or "", item.get("meeting_key") or "",
                          item.get("instance_id") or ""])


class HistoryMobileColumnsTest(unittest.TestCase):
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

    def open_page(self, viewport):
        context = self.browser.new_context(viewport=viewport)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route(re.compile(r".*/api/history/meetings/(?!\?).*$"), self._detail_route)
        page.route(re.compile(r".*/api/history/meetings(?:[?].*)?$"), self._list_route)
        page.goto(self.base_url + "/history.html", wait_until="load", timeout=20000)
        page.wait_for_selector("#rows .hist-row", timeout=10000)
        return context, page, errors

    @staticmethod
    def _list_route(route):
        qs = parse_qs(urlparse(route.request.url).query)
        q = qs.get("q", [""])[0].strip()
        selected = [item for item in ITEMS if _matches_q(item, q)]
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({
                          "meetings": selected, "total": len(selected),
                          "limit": 50, "offset": 0,
                          "host_recorded": False, "host_filter_applied": False,
                          "filters": {"q": q, "date": "", "host": ""},
                      }, ensure_ascii=False))

    @staticmethod
    def _detail_route(route):
        tail = unquote(urlparse(route.request.url).path.rsplit("/", 1)[-1])
        item = next((row for row in ITEMS
                     if tail in (row["meeting_key"], row["instance_id"])), None)
        if item is None:
            route.fulfill(status=404, content_type="application/json",
                          body=json.dumps({"code": "not_found", "message": "会议不存在"}))
            return
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({
                          "meeting": {k: v for k, v in item.items() if k != "minutes_ref"},
                          "minutes": {"markdown": "# 纪要\n- 只读验证内容\n",
                                      "truncated": False, "name": item["meeting_key"]},
                      }, ensure_ascii=False))

    def visible_counts(self, page):
        """返回 (可见 thead th 数, 每行可见单元格数列表, 可见表头文案)。"""
        return page.evaluate("""() => {
            const visible = (el) => {
                const st = getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden') return false;
                const box = el.getBoundingClientRect();
                return box.width > 0 && box.height > 0;
            };
            const ths = Array.from(document.querySelectorAll('.hist-table thead th')).filter(visible);
            const rows = Array.from(document.querySelectorAll('#rows .hist-row')).map(
                (row) => Array.from(row.children).filter(visible).length);
            return {
                headers: ths.map((th) => th.innerText.trim()),
                headerCount: ths.length,
                rowCounts: rows,
            };
        }""")

    def test_mobile_header_and_row_cell_counts_match(self):
        context, page, errors = self.open_page({"width": 390, "height": 844})
        counts = self.visible_counts(page)
        totals = page.eval_on_selector_all(
            "#rows .hist-row", "rows => rows.map(r => r.children.length)")
        self.assertEqual(len(counts["rowCounts"]), len(ITEMS))
        # 行内仍是 6 个单元格，不能靠“删单元格”让表头对得上
        for total in totals:
            self.assertEqual(total, 6)
        # 表头与每行可见单元格数必须一致（改前是 4 vs 4、状态/时长被整列硬藏）
        for row_count in counts["rowCounts"]:
            self.assertEqual(
                counts["headerCount"], row_count,
                "390 宽下表头 %d 列、行内 %d 格：%s" % (
                    counts["headerCount"], row_count, counts["headers"]))
        self.assertGreaterEqual(counts["headerCount"], 3)
        self.assertEqual(errors, [])
        context.close()

    def test_mobile_keeps_state_and_duration_visible(self):
        context, page, errors = self.open_page({"width": 390, "height": 844})
        counts = self.visible_counts(page)
        joined = "".join(counts["headers"])
        self.assertIn("状态", joined, "手机端表头仍要有状态列：%s" % counts["headers"])
        rows_text = page.inner_text("#rows")
        # 状态徽标在手机端仍可见
        self.assertIn("已结束", rows_text)
        self.assertIn("进行中", rows_text)
        # 时长不能整列消失：折叠进日期第二行小字（2460s -> 41 分，125s -> 2 分）
        self.assertIn("41 分", rows_text)
        self.assertIn("2 分", rows_text)
        # 会议名与纪要入口也都在
        self.assertIn("产品评审会", rows_text)
        self.assertIn("查看纪要", rows_text)
        self.assertEqual(errors, [])
        context.close()

    def test_mobile_no_horizontal_overflow(self):
        context, page, errors = self.open_page({"width": 390, "height": 844})
        overflow = page.evaluate(
            "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth)"
            " - window.innerWidth")
        self.assertLessEqual(overflow, 1, "390 宽横向溢出 %s px" % overflow)
        self.assertEqual(errors, [])
        context.close()

    def test_desktop_keeps_full_six_columns(self):
        context, page, errors = self.open_page({"width": 1440, "height": 900})
        counts = self.visible_counts(page)
        self.assertEqual(counts["headerCount"], 6)
        for row_count in counts["rowCounts"]:
            self.assertEqual(row_count, 6)
        self.assertEqual(errors, [])
        context.close()


if __name__ == "__main__":
    unittest.main()
