"""会议历史页「全部 / 正式 / 测试」分类芯片：本地静态服务 + Playwright。

口径（主控已批准）：按 instance_id / meeting_key / title 里的明确测试标记
（host-baseline*、m-test*、冒烟、baseline、test 整词）判「测试」，其余「正式」；
默认「全部」展示完整历史，芯片只筛当前已载列表（client-side），不动分页/详情/导出。
标题为空或去空格只剩 1 个字（如「a」）的记录额外显示中性徽标「无标题记录」，
但仍按现有规则归「正式」，不改变任何筛选结果。instance_id=default 但标题完整的
真实会议不再显示任何徽标（R39 收窄：只描述标题状态，不推断来源）。
"""
import json
import re
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlparse

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

OFFICIAL_1 = {
    "instance_id": "5f6a7b8c9d0e4f1a2b3c4d5e6f708192",
    "meeting_key": "20261210-100000-111111-structured",
    "title": "产品评审会", "started_at": "2026-12-10 10:00", "ended_at": "2026-12-10 10:41",
    "state": "closed", "duration_seconds": 2460, "has_minutes": True,
    "minutes_ref": "20261210-100000-111111-structured", "host": "",
}
OFFICIAL_2 = {
    "instance_id": "6a7b8c9d0e1f4a2b3c4d5e6f70819203",
    "meeting_key": "20261211-140000-222222",
    "title": "客户沟通会", "started_at": "2026-12-11 14:00", "ended_at": "2026-12-11 14:32",
    "state": "closed", "duration_seconds": 1920, "has_minutes": True,
    "minutes_ref": "20261211-140000-222222", "host": "",
}
TEST_1 = {
    "instance_id": "host-baseline-v1",
    "meeting_key": "host-baseline-20261212-1",
    "title": "", "started_at": "2026-12-12 08:00", "ended_at": "2026-12-12 08:03",
    "state": "closed", "duration_seconds": 180, "has_minutes": False,
    "minutes_ref": None, "host": "",
}
TEST_2 = {
    "instance_id": "m-test-20261212-01",
    "meeting_key": "20261212-093000-333333",
    "title": "冒烟测试场次", "started_at": "2026-12-12 09:30", "ended_at": "2026-12-12 09:36",
    "state": "closed", "duration_seconds": 360, "has_minutes": True,
    "minutes_ref": "20261212-093000-333333", "host": "",
}
# 标题状态记录（3 条，用于徽标判定）：
# - SHORT_TITLE：默认实例 + 单字标题「a」→ 有「无标题记录」徽标；
# - DEFAULT_BLANK：默认实例 + 空标题 → 有徽标；
# - DEFAULT_TITLED：默认实例 + 完整标题 → 无徽标（R39 收窄的关键用例）。
# 分类仍按原有规则：这三条都归「正式」，徽标不改筛选结果。
SHORT_TITLE = {
    "instance_id": "default",
    "meeting_key": "20261212-110000-555555",
    "title": "a", "started_at": "2026-12-12 11:00", "ended_at": "2026-12-12 11:02",
    "state": "closed", "duration_seconds": 120, "has_minutes": True,
    "minutes_ref": "20261212-110000-555555", "host": "",
}
DEFAULT_BLANK = {
    "instance_id": "default",
    "meeting_key": "20261212-120000-666666",
    "title": "", "started_at": "2026-12-12 12:00", "ended_at": "2026-12-12 12:01",
    "state": "closed", "duration_seconds": 90, "has_minutes": False,
    "minutes_ref": None, "host": "",
}
DEFAULT_TITLED = {
    "instance_id": "default",
    "meeting_key": "20261212-100000-777777",
    "title": "开场与议程说明", "started_at": "2026-12-12 10:00", "ended_at": "2026-12-12 10:05",
    "state": "closed", "duration_seconds": 300, "has_minutes": True,
    "minutes_ref": "20261212-100000-777777", "host": "",
}
ITEMS = [OFFICIAL_1, OFFICIAL_2, TEST_1, TEST_2, SHORT_TITLE, DEFAULT_TITLED, DEFAULT_BLANK]

# 「测试」二字出现在真实会议名里不算测试标记（只认批准口径里的整词标记）。
QA_MEETING = {
    "instance_id": "7b8c9d0e1f2a4b3c4d5e6f7081920304",
    "meeting_key": "20261211-160000-444444",
    "title": "测试组周会", "started_at": "2026-12-11 16:00", "ended_at": "2026-12-11 16:20",
    "state": "closed", "duration_seconds": 1200, "has_minutes": True,
    "minutes_ref": "20261211-160000-444444", "host": "",
}

CSV_BODY = "开始时间,会议名称,时长,状态,主持人,纪要,meeting_key,instance_id,纪要文件\n"


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def handle_error(self, request, client_address):
        pass


def _matches_q(item, q):
    if not q:
        return True
    return q in (item.get("title") or "") or q in (item.get("agenda_json") or "")


class HistoryFiltersPageTest(unittest.TestCase):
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

    # ── 路由 ───────────────────────────────────────────────
    def _list_route(self, dataset):
        def handler(route):
            url = urlparse(route.request.url)
            qs = parse_qs(url.query)
            q = qs.get("q", [""])[0].strip()
            day = qs.get("date", [""])[0]
            host = qs.get("host", [""])[0]
            recorded = any(row["host"] for row in dataset)
            applied = bool(host and recorded)
            selected = [item for item in dataset if _matches_q(item, q)
                        and (not day or item["started_at"][:10] == day)
                        and (not applied or host.casefold() in item["host"].casefold())]
            if qs.get("format", [""])[0].lower() == "csv":
                route.fulfill(status=200, content_type="text/csv; charset=utf-8",
                              headers={"X-Kunyu-Export-Rows": str(len(selected)),
                                       "X-Kunyu-Host-Recorded": str(int(recorded)),
                                       "X-Kunyu-Host-Filter-Applied": str(int(applied))},
                              body=CSV_BODY)
                return
            limit = int(qs.get("limit", ["50"])[0] or 50)
            offset = int(qs.get("offset", ["0"])[0] or 0)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({
                              "meetings": selected[offset:offset + limit],
                              "total": len(selected),
                              "limit": limit, "offset": offset,
                              "host_recorded": recorded, "host_filter_applied": applied,
                              "filters": {"q": q, "date": day, "host": host},
                          }, ensure_ascii=False))
        return handler

    def _detail_route(self, dataset):
        def handler(route):
            tail = unquote(urlparse(route.request.url).path.rsplit("/", 1)[-1])
            item = next((row for row in dataset
                         if tail in (row["meeting_key"], row["instance_id"])), None)
            if item is None:
                route.fulfill(status=404, content_type="application/json",
                              body=json.dumps({"code": "not_found", "message": "会议不存在"}))
                return
            body = {
                "meeting": {key: value for key, value in item.items()
                            if key not in ("minutes_ref",)},
                "minutes": {
                    "markdown": "# %s\n## 纪要\n- 只读验证内容\n" % (item["title"] or "未命名会议"),
                    "truncated": False, "name": item["meeting_key"],
                },
            }
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body, ensure_ascii=False))
        return handler

    def open_page(self, path="/history.html", items=None, viewport=None, ready="#rows .hist-row"):
        context = self.browser.new_context(viewport=viewport or {"width": 1440, "height": 900})
        page = context.new_page()
        errors, console_errors, requests = [], [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: console_errors.append(m.text)
                if m.type == "error" else None)
        page.on("request", lambda req: requests.append(req.url)
                if "/api/history/meetings" in req.url else None)
        dataset = ITEMS if items is None else items
        detail_re = re.compile(r".*/api/history/meetings/[^?]*$")
        list_re = re.compile(r".*/api/history/meetings(?:[?].*)?$")
        page.route(detail_re, self._detail_route(dataset))
        page.route(list_re, self._list_route(dataset))
        page.goto(self.base_url + path, wait_until="load", timeout=20000)
        page.wait_for_selector(ready, timeout=10000)
        return context, page, errors, console_errors, requests

    @staticmethod
    def rows(page):
        return page.locator("#rows .hist-row")

    def wait_rows(self, page, count):
        page.wait_for_function(
            "count => document.querySelectorAll('#rows .hist-row').length === count",
            arg=count, timeout=10000)

    # ── 用例 ───────────────────────────────────────────────
    def test_default_all_shows_every_meeting_and_all_chip_pressed(self):
        context, page, errors, console_errors, _ = self.open_page()
        # 默认「全部」不隐藏任何历史（含无标题、测试、默认实例记录）。
        self.assertEqual(self.rows(page).count(), 7)
        self.assertEqual(page.get_attribute("#kindAll", "aria-pressed"), "true")
        self.assertEqual(page.get_attribute("#kindOfficial", "aria-pressed"), "false")
        self.assertEqual(page.get_attribute("#kindTest", "aria-pressed"), "false")
        self.assertEqual(page.inner_text("#countText").strip(), "共 7 场会议")
        self.assertEqual(page.inner_text("#listTitle").strip(), "全部会议")
        self.assertEqual(page.inner_text("#footText").strip(), "已显示 7 / 7 场")
        rows_text = page.inner_text("#rows")
        for title in ("产品评审会", "客户沟通会", "冒烟测试场次", "开场与议程说明", "未命名会议"):
            self.assertIn(title, rows_text)
        self.assertEqual(errors, [])
        self.assertEqual(console_errors, [])
        context.close()

    def test_official_chip_shows_only_official_rows(self):
        context, page, errors, _, _ = self.open_page()
        page.click("#kindOfficial")
        self.wait_rows(page, 5)
        self.assertEqual(page.get_attribute("#kindOfficial", "aria-pressed"), "true")
        self.assertEqual(page.get_attribute("#kindAll", "aria-pressed"), "false")
        rows_text = page.inner_text("#rows")
        self.assertIn("产品评审会", rows_text)
        self.assertIn("客户沟通会", rows_text)
        self.assertIn("开场与议程说明", rows_text)
        self.assertNotIn("冒烟测试场次", rows_text)
        self.assertNotIn("host-baseline", rows_text)
        self.assertEqual(page.inner_text("#footText").strip(), "已载 7 场 · 正式 5 场")
        self.assertEqual(page.inner_text("#listTitle").strip(), "正式会议")
        self.assertEqual(page.inner_text("#countText").strip(), "共 7 场会议")
        self.assertEqual(errors, [])
        context.close()

    def test_test_chip_shows_only_test_rows(self):
        context, page, errors, _, _ = self.open_page()
        page.click("#kindTest")
        self.wait_rows(page, 2)
        self.assertEqual(page.get_attribute("#kindTest", "aria-pressed"), "true")
        rows_text = page.inner_text("#rows")
        self.assertIn("冒烟测试场次", rows_text)
        self.assertIn("未命名会议", rows_text)
        self.assertNotIn("产品评审会", rows_text)
        self.assertNotIn("客户沟通会", rows_text)
        self.assertEqual(page.inner_text("#footText").strip(), "已载 7 场 · 测试 2 场")
        self.assertEqual(page.inner_text("#listTitle").strip(), "测试会议")
        self.assertEqual(errors, [])
        context.close()

    def test_default_instance_with_full_title_gets_no_badge(self):
        # R39 收窄：instance_id=default 但标题完整（真实会议）不再显示任何徽标。
        context, page, errors, _, _ = self.open_page()
        self.assertEqual(
            page.inner_text("#kindNote").strip(),
            "按来源/编号命名近似分类，可能漏判 · 仅筛当前列表")
        row = page.locator("#rows .hist-row", has_text="开场与议程说明")
        self.assertEqual(row.count(), 1)
        self.assertEqual(row.locator(".hist-source").count(), 0)
        self.assertIn("开场与议程说明", page.inner_text("#rows"))
        self.assertEqual(errors, [])
        context.close()

    def test_blank_or_short_title_gets_untitled_badge_and_stays_official(self):
        context, page, errors, _, _ = self.open_page()
        # 空标题 + 单字标题「a」各一条，徽标文案统一为中性「无标题记录」。
        self.assertEqual(page.locator("#rows .hist-source").count(), 3)
        badges = page.locator("#rows .hist-source")
        self.assertEqual([badges.nth(i).inner_text().strip() for i in range(3)],
                         ["无标题记录", "无标题记录", "无标题记录"])
        rows_text = page.inner_text("#rows")
        self.assertIn("无标题记录", rows_text)
        self.assertNotIn("无来源标记", rows_text)
        # 「正式」：空标题/单字标题仍按现有规则归正式，徽标保留 2 条（不含 host-baseline）。
        page.click("#kindOfficial")
        self.wait_rows(page, 5)
        self.assertEqual(page.locator("#rows .hist-source").count(), 2)
        self.assertIn("无标题记录", page.inner_text("#rows"))
        self.assertEqual(errors, [])
        context.close()

    def test_untitled_badge_follows_title_state_into_test_chip(self):
        # 徽标只看标题状态：host-baseline 空标题在「测试」分类里同样有「无标题记录」。
        context, page, errors, _, _ = self.open_page()
        page.click("#kindTest")
        self.wait_rows(page, 2)
        self.assertEqual(page.locator("#rows .hist-source").count(), 1)
        row = page.locator("#rows .hist-row", has_text="未命名会议")
        self.assertEqual(row.locator(".hist-source").count(), 1)
        self.assertEqual(row.locator(".hist-source").inner_text().strip(), "无标题记录")
        self.assertEqual(errors, [])
        context.close()

    def test_back_to_all_restores_full_list(self):
        context, page, errors, _, _ = self.open_page()
        page.click("#kindTest")
        self.wait_rows(page, 2)
        page.click("#kindAll")
        self.wait_rows(page, 7)
        self.assertEqual(page.get_attribute("#kindAll", "aria-pressed"), "true")
        self.assertEqual(page.get_attribute("#kindTest", "aria-pressed"), "false")
        self.assertEqual(page.inner_text("#footText").strip(), "已显示 7 / 7 场")
        self.assertEqual(page.inner_text("#listTitle").strip(), "全部会议")
        self.assertIn("产品评审会", page.inner_text("#rows"))
        self.assertEqual(errors, [])
        context.close()

    def test_empty_class_combination_keeps_honest_empty_state(self):
        context, page, errors, _, _ = self.open_page()
        page.fill("#qInput", "客户")
        self.wait_rows(page, 1)
        page.click("#kindTest")
        self.wait_rows(page, 0)
        self.assertFalse(page.locator("#tableWrap").is_visible())
        self.assertTrue(page.locator("#listState").is_visible())
        self.assertEqual(
            page.inner_text("#listStateTitle").strip(), "当前列表里没有「测试」会议")
        self.assertIn("切回「全部」", page.inner_text("#listStateText"))
        self.assertEqual(page.inner_text("#footText").strip(), "已载 1 场 · 测试 0 场")
        self.assertEqual(page.inner_text("#countText").strip(), "共 1 场（筛选自 7 场）")
        page.click("#kindAll")
        self.wait_rows(page, 1)
        self.assertTrue(page.locator("#tableWrap").is_visible())
        self.assertFalse(page.locator("#listState").is_visible())
        self.assertEqual(errors, [])
        context.close()

    def test_qa_meeting_named_with_test_word_stays_official(self):
        context, page, errors, _, _ = self.open_page(items=[QA_MEETING])
        self.assertEqual(self.rows(page).count(), 1)
        page.click("#kindOfficial")
        self.wait_rows(page, 1)
        self.assertIn("测试组周会", page.inner_text("#rows"))
        page.click("#kindTest")
        self.wait_rows(page, 0)
        self.assertIn("没有「测试」会议", page.inner_text("#listStateTitle"))
        self.assertEqual(errors, [])
        context.close()

    def test_filter_link_first_request_pagination_detail_and_return(self):
        params = dict(date="2026-12-10", q="评审+会 &", host="陈", kind="official")
        data = [dict(OFFICIAL_1, meeting_key=f"session-{i}", host="陈老师",
                     title=f"评审+会 & 第{i}场") for i in range(51)]
        data.insert(0, dict(TEST_2, host="陈老师", started_at=OFFICIAL_1["started_at"],
                            title="冒烟 评审+会 &"))
        data += [dict(OFFICIAL_1, host="陈老师"),
                 dict(data[1], host="李老师"), dict(data[1], started_at=OFFICIAL_2["started_at"])]
        context, page, errors, _, requests = self.open_page(
            "/history.html?" + urlencode(params) + "#listView", data, viewport={"width": 390, "height": 844})
        self.addCleanup(context.close)

        def query(url):
            return {key: value[0] for key, value in parse_qs(urlparse(url).query).items()}

        server = {k: v for k, v in params.items() if k != "kind"}
        self.assertEqual([query(url) for url in requests], [dict(server, offset="0", limit="50")])
        for key, value in server.items():
            self.assertEqual(page.input_value(f"#{key}Input"), value)
        self.assertEqual(page.get_attribute("#kindOfficial", "aria-pressed"), "true")
        self.assertEqual(self.rows(page).count(), 49)
        page.click("#moreBtn")
        self.wait_rows(page, 51)
        self.assertEqual(query(requests[-1]), dict(server, offset="50", limit="50"))
        self.rows(page).last.click()
        page.wait_for_selector("#doc")
        self.assertEqual(query(page.url), dict(params, id="session-50"))
        page.go_back()
        page.wait_for_selector("#listView")
        self.assertEqual(query(page.url), params)
        self.assertEqual(self.rows(page).count(), 51)
        self.assertEqual(urlparse(page.url).fragment, "listView")
        self.assertIn("第50场", page.inner_text("#rows .hist-row:focus", timeout=4000))
        page.go_forward()
        page.wait_for_selector("#doc")
        self.assertIn("第50场", page.inner_text("#detailTitle"))
        page.click("#backBtn")
        page.wait_for_selector("#listView")
        page.click("#kindTest")
        self.assertEqual(query(page.url), dict(params, kind="test"))
        page.reload()
        self.wait_rows(page, 1)
        self.assertIn("冒烟", page.inner_text("#rows"))
        page.click("#clearBtn")
        self.wait_rows(page, 50)
        self.assertFalse(query(page.url))
        self.assertEqual(page.get_attribute("#kindAll", "aria-pressed"), "true")
        self.assertEqual(errors, [])

    def test_empty_day_edit_refresh_and_direct_detail(self):
        context, page, errors, _, requests = self.open_page(
            "/history.html?date=2099-01-01", ready="#listState[data-kind='empty']")
        self.addCleanup(context.close)
        self.assertEqual(len(requests), 1)
        self.assertIn("date=2099-01-01", requests[0])
        self.assertIn("没有匹配", page.inner_text("#listStateTitle"))
        page.fill("#dateInput", "2026-12-11")
        page.fill("#qInput", "客户")
        self.wait_rows(page, 1)
        filters = {"date": ["2026-12-11"], "q": ["客户"]}
        self.assertEqual(parse_qs(urlparse(page.url).query), filters)
        self.rows(page).first.click()
        page.wait_for_selector("#doc")
        page.reload()
        page.wait_for_selector("#doc")
        self.assertEqual(page.inner_text("#detailTitle"), "客户沟通会")
        page.click("#backBtn")
        page.wait_for_selector("#rows .hist-row")
        self.assertEqual(parse_qs(urlparse(page.url).query), filters)
        self.assertEqual(errors, [])

    def test_invalid_or_unapplied_filter_cannot_show_or_export_everything(self):
        for query in ("date=2026-02-29", "kind=unknown", "q=a&q=b", "host=no-data", "q=" + "x" * 201):
            with self.subTest(query=query[:24]):
                context, page, errors, _, requests = self.open_page(
                    "/history.html?" + query, ready="#listState[data-kind='blocked']")
                self.addCleanup(context.close)
                self.assertEqual(self.rows(page).count(), 0)
                self.assertTrue(page.is_disabled("#exportBtn"))
                self.assertFalse(page.is_visible("#moreBtn"))
                self.assertEqual(len(requests), int(query.startswith("host=")))
                page.click("#listStateClear")
                self.wait_rows(page, 7)
                self.assertEqual(urlparse(page.url).query, "")
                self.assertTrue(page.is_enabled("#exportBtn"))
                self.assertEqual(errors, [])

    def test_export_needs_applied_host_even_after_list_succeeds(self):
        data = [dict(OFFICIAL_1, host="Chen"), dict(OFFICIAL_2, host="Li")]
        context, page, errors, _, requests = self.open_page("/history.html?host=chen", data)
        self.addCleanup(context.close)
        self.assertEqual(self.rows(page).count(), 1)
        downloads = []
        page.on("download", lambda item: downloads.append(item))
        page.route("**/api/history/meetings?*format=csv", lambda route: route.fulfill(
            status=200, content_type="text/csv", body=CSV_BODY,
            headers={"X-Kunyu-Host-Filter-Applied": "0"}))
        page.click("#exportBtn")
        page.wait_for_selector("#listState[data-kind='blocked']")
        self.assertIn("未导出", page.inner_text("#listStateText"))
        self.assertIn("host=chen", requests[-1])
        self.assertTrue(page.is_disabled("#exportBtn"))
        self.assertEqual(downloads, [])
        self.assertEqual(errors, [])

    def test_detail_and_export_unaffected_by_chip(self):
        context, page, errors, _, requests = self.open_page()
        page.click("#kindTest")
        self.wait_rows(page, 2)
        # 详情：点行进入纪要，返回列表后仍是「测试」筛选
        page.locator("#rows .hist-row", has_text="冒烟测试场次").click()
        page.wait_for_selector("#detailView:not([hidden])", timeout=5000)
        page.wait_for_function(
            "() => !document.getElementById('detailTitle').textContent.includes('正在读取')",
            timeout=10000)
        self.assertEqual(page.inner_text("#detailTitle").strip(), "冒烟测试场次")
        page.click("#backBtn")
        page.wait_for_selector("#listView:not([hidden])", timeout=5000)
        self.assertEqual(page.get_attribute("#kindTest", "aria-pressed"), "true")
        self.assertEqual(self.rows(page).count(), 2)
        # 导出：分类不影响导出请求与结果（仍服务端口径 4 行）
        page.click("#exportBtn")
        page.wait_for_function(
            "() => /已导出/.test(document.getElementById('exportStatus').textContent)",
            timeout=10000)
        self.assertEqual(page.inner_text("#exportStatus").strip(), "已导出 7 场")
        csv_calls = [url for url in requests if "format=csv" in url]
        self.assertTrue(csv_calls, "export 请求未发出")
        self.assertTrue(all("kind" not in url for url in csv_calls))
        self.assertEqual(errors, [])
        context.close()


if __name__ == "__main__":
    unittest.main()
