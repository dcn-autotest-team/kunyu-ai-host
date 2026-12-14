"""Close a synthetic meeting in the real host UI. Never contact a meeting server."""
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from deploy.relay.kunyu_path_proxy import rewrite_text

WEB = Path(__file__).resolve().parents[1] / "web"
ORIGIN = "https://drawer.test"
ITEMS = [
    dict(file="A.md", meeting_id="meet-aaaaaaaa-0001", time="12-12 09:00", latest=True, title="销售复盘"),
    dict(file="B.md", meeting_id="meet-bbbbbbbb-0002", time="12-11 15:00", title="项目周会"),
]


def note(key):
    title = {"A": "销售复盘", "B": "项目周会"}.get(key, "历史会议")
    return f"# {title}\n## 结论\n- {key}场决策\n## 对话记录\n- 00:00:01 {key}场发言\n"

def note_with_actions(key):
    return (f"# {key}场周会\n## 结论\n- {key}场决策\n"
            "## 待办（action）\n"
            "- 权限联调｜负责人：张伟｜截止：2026-12-20｜状态：已完成\n"
            "- 预算确认｜负责人：待确认｜状态：阻塞\n"
            "## 对话记录\n- 00:00:01 {key}场发言\n")


class HostMinutesBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"))
        cls.addClassCleanup(cls.browser.close)

    def open_drawer(self, prefix="", width=1366, items=None, hold_list=False):
        self.pending = []
        self.closed = False
        self.initial = True
        self.hold_list = hold_list
        self.items = ITEMS if items is None else items
        self.errors = []
        self.context = self.browser.new_context(viewport={"width": width, "height": 820},
                                                is_mobile=width < 600, has_touch=width < 600)
        self.addCleanup(self.context.close)
        self.context.add_init_script("""window.writes = [];
            Object.defineProperty(navigator, 'clipboard', {value: {
                writeText: async text => {window.writes.push(text)}
            }});""")

        def serve(route):
            url = urlsplit(route.request.url)
            path = url.path[len(prefix):]
            if url.netloc != "drawer.test" or not url.path.startswith(prefix + "/"):
                return route.abort()
            # #333 会前 Brief 复用纪要接口；本用例只验证抽屉，先给空数据隔离。
            if route.request.headers.get("x-kunyu-brief") == "1":
                if path == "/api/kb/brief":
                    return route.fulfill(json={"code": 0, "data": {
                        "brief_ready": False, "brief_md": "", "docs": []}})
                if path == "/api/host/minutes/list":
                    return route.fulfill(json={"code": 0, "data": {"items": []}})
                return route.fulfill(json={"code": 0, "data": {}})
            if path == "/api/host/stop" and route.request.method == "POST":
                self.closed = True
                return route.fulfill(json={"code": 0, "data": {}})
            if path == "/api/host/status":
                if self.initial:
                    self.initial = False  # Restore idle first; a running first load is spectator-only.
                    return route.fulfill(json={"code": 0, "data": {"running": False}})
                brain = dict(state="closed" if self.closed else "discussing",
                             meeting_id="meet-aaaaaaaa-0001", minutes_path="A.md" if self.closed else "")
                return route.fulfill(json={"code": 0, "data": {"brain": brain, "running": not self.closed}})
            if path == "/api/host/minutes/list" and not self.hold_list:
                return route.fulfill(json={"code": 0, "data": {"items": self.items}})
            if path in ("/api/host/minutes", "/api/host/minutes/list", "/api/host/minutes/share"):
                self.pending.append(route)
                return
            if path.startswith("/api/"):
                return route.fulfill(json={"code": 0, "data": {}})
            mime = {".js": "application/javascript", ".css": "text/css", ".html": "text/html",
                    ".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp"}
            file = WEB / path[1:]
            if file.suffix not in mime or not file.is_file():
                return route.fulfill(status=404)
            data, kind = file.read_bytes(), mime[file.suffix]
            if prefix and file.suffix in (".js", ".css", ".html"):
                data = rewrite_text(data, prefix, kind, ORIGIN + prefix)
            route.fulfill(body=data, content_type=kind)

        self.context.expose_function("hasMinutesRequest", lambda i: len(self.pending) > i)
        self.context.route("**/*", serve)
        self.page = p = self.context.new_page()
        p.on("pageerror", lambda error: self.errors.append(str(error)))
        p.set_default_timeout(5000)
        p.goto(ORIGIN + prefix + "/host.html")
        p.locator("#btnStop").click()
        with p.expect_request("**/minutes/list" if hold_list else "**/minutes?file=A.md"):
            p.locator("#stopConfirmOk").click()
        expect(p.locator("#minutesMask")).to_be_visible()
        self.assertTrue(self.closed)
        return p

    def deliver(self, index=0, **response):
        self.page.wait_for_function("i => window.hasMinutesRequest(i)", arg=index)
        route = self.pending.pop(index)
        with self.page.expect_request_finished(lambda req: req == route.request):
            route.fulfill(**response)
        self.page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")

    def pick(self, file):
        with self.page.expect_request("**/minutes?file=" + file):
            self.page.locator('#minutesList [data-file="' + file + '"]').click()

    def test_late_minutes_cannot_replace_selected_body_or_copy(self):
        p = self.open_drawer()
        self.pick("B.md")
        self.deliver(1, body=note("B"))
        p.locator('.kt-minutes-tab[data-view="transcript"]').click()
        expect(p.locator("#minutesBody")).to_contain_text("B场发言")
        self.deliver(body=note("A"))
        p.locator("#minutesCopyBtn").click()
        self.assertEqual(p.evaluate("window.writes"), [note("B")])
        self.assertIn("B场发言", p.locator("#minutesBody").inner_text())
        self.assertTrue(p.locator("#minutesOpen").get_attribute("href").endswith("file=B.md"))
        self.assertFalse(self.errors)

    def test_mobile_empty_error_retry_stays_on_selected_file(self):
        p = self.open_drawer("/kunyu", 320)
        self.deliver(body=note("A"))
        self.pick("B.md")
        for response in (dict(body=" \n"), dict(status=503), dict(content_type="text/html", body="login")):
            self.assertIsNone(p.locator("#minutesOpen").get_attribute("href"))
            expect(p.locator("#minutesCopyBtn")).to_be_disabled()
            self.deliver(**response)
            self.assertFalse(p.locator("#minutesBody").get_attribute("aria-busy"))
            self.assertTrue(p.locator("#minutesShareBtn").is_disabled())
            self.assertNotIn("A场", p.locator("#minutesBody").inner_text())
            with p.expect_request("**/minutes?file=B.md"):
                p.get_by_role("button", name="重新读取", exact=True).tap()
        self.deliver(body=note("B"))
        expect(p.locator("#minutesBody")).to_contain_text("B场决策")
        link = p.locator("#minutesOpen")
        self.assertGreaterEqual(link.bounding_box()["height"], 44)
        with p.expect_popup() as popup:
            link.tap()
        reader = popup.value
        self.assertTrue(reader.url.endswith("/kunyu/minutes.html?file=B.md"))
        reader.wait_for_function("document.querySelector('#paper').hasAttribute('aria-busy')")
        self.assertTrue(reader.locator("#downloadPdf").is_disabled())
        reader.wait_for_function("() => window.hasMinutesRequest(0)")
        self.pending.pop().fulfill(body=note("B"))
        expect(reader.locator("#paper")).to_contain_text("B场决策")
        expect(reader.locator("#downloadPdf")).to_be_enabled()
        self.assertFalse(self.errors)

    def test_reopen_while_previous_directory_or_body_is_late(self):
        p = self.open_drawer(hold_list=True)
        self.hold_list = False
        for previous in (dict(json={"data": {"items": [ITEMS[1]]}}), dict(status=503)):
            p.get_by_role("button", name="关闭会议纪要").click()
            with p.expect_request("**/minutes?file=A.md"):
                p.locator("#btnMinutes").click()
            self.deliver(0, **previous)
            self.assertEqual(p.locator(".kt-minutes-item").count(), 2)
            self.assertEqual(len(self.pending), 1)
        self.deliver(body=note("A"))
        expect(p.locator("#minutesBody")).to_contain_text("A场决策")
        self.assertFalse(self.errors)

    def test_late_share_never_copies_to_another_meeting(self):
        p = self.open_drawer("/kunyu", 390)
        self.deliver(body=note("A"))
        for item in ITEMS:
            if p.locator(".kt-minutes-more summary").count() and not p.locator("#minutesShareBtn").is_visible():
                p.locator(".kt-minutes-more summary").tap()
            with p.expect_request("**/minutes/share?meeting_id=" + item["meeting_id"]):
                p.locator("#minutesShareBtn").tap()
            if item == ITEMS[0]:
                self.pick("B.md")
                self.deliver(1, body=note("B"))
        self.deliver(json={"data": {"share_url": ORIGIN + "/stale-A"}})
        self.assertEqual(p.evaluate("window.writes"), [])
        self.assertTrue(p.locator("#minutesShareBtn").is_disabled())
        self.deliver(json={"data": {"share_url": ORIGIN + "/current-B"}})
        self.assertEqual(p.evaluate("window.writes"), [ORIGIN + "/current-B"])
        expect(p.locator("#minutesShareHint")).to_contain_text("已复制客户链接")
        self.assertFalse(self.errors)

    def test_no_cross_meeting_share_if_id_missing_or_reused(self):
        p = self.open_drawer(items=[*ITEMS, dict(file="C.md", meeting_id=ITEMS[0]["meeting_id"]),
                                    dict(file="D.md", meeting_id="")])
        for key in ("A", "D"):
            if key == "D":
                self.pick("D.md")
            self.deliver(body=note(key))
            if not p.locator("#minutesShareBtn").is_visible():
                p.locator(".kt-minutes-more summary").click()
            p.locator("#minutesShareBtn").click()
            self.assertIn("无法确认", p.locator("#minutesShareHint").inner_text())
            self.assertEqual(self.pending, [])
            self.assertTrue(p.locator("#minutesOpen").get_attribute("href").endswith("file=" + key + ".md"))
        self.assertFalse(self.errors)

    def test_actions_status_chips_and_markdown_copy(self):
        # #326：主持页待办区与纪要页同源（后端重写的 Markdown），状态可见且可复制清单。
        p = self.open_drawer()
        self.deliver(body=note_with_actions("A"))
        body = p.locator("#minutesBody")
        expect(body).to_contain_text("已完成")
        expect(body).to_contain_text("阻塞")
        expect(body).to_contain_text("责任人 张伟")
        expect(body).to_contain_text("截止 2026-12-20")
        expect(p.locator("#minutesActionsCopyBtn")).to_be_enabled()
        p.locator(".kt-minutes-more summary").click()
        p.locator("#minutesActionsCopyBtn").click()
        p.wait_for_function("() => window.writes.length > 0")
        self.assertEqual(p.evaluate("window.writes")[-1].splitlines(), [
            "- [x] 权限联调｜负责人：张伟｜截止：2026-12-20",
            "- [ ] 预算确认｜负责人：待确认｜状态：阻塞",
        ])
        expect(p.locator("#minutesShareHint")).to_contain_text("已复制待办清单")
        self.assertFalse(self.errors)
