"""Only synthetic records. Exercise the actual pages, including the /kunyu relay rewrite."""
import os
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from deploy.relay.kunyu_path_proxy import rewrite_text

WEB = Path(__file__).resolve().parents[1] / "web"
ORIGIN = "https://minutes.test"
MEETINGS = [
    dict(meeting_key=key, file=key + ".md", title=key + "会议", has_minutes=True)
    for key in ("A", "B")
]


def notes(key):
    return "# " + key + "会议\n## 对话记录\n- 00:00:01 " + key + "发言\n"


class MinutesSwitchBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"))
        cls.addClassCleanup(cls.browser.close)

    def open_page(self, name, prefix="", *, deep_link=False):
        page = self.browser.new_page(viewport={"width": 390 if prefix else 1366, "height": 850})
        self.addCleanup(page.close)
        page.set_default_timeout(10000)
        self.held = []
        page.expose_function("hasHeldRequest", lambda i: len(self.held) > i)
        page.add_init_script("window.print = () => window.printed = document.querySelector('#paper').innerText")

        def serve(route):
            url = urlsplit(route.request.url)
            path = url.path[len(prefix):]
            if url.netloc != "minutes.test" or not url.path.startswith(prefix + "/"):
                return route.abort()
            if path == "/api/history/meetings":
                return route.fulfill(json={"meetings": MEETINGS, "total": len(MEETINGS)})
            if path == "/api/host/minutes/list":
                if deep_link:
                    self.directory = route
                    return
                return route.fulfill(json={"data": {"items": MEETINGS}})
            if path.startswith("/api/history/meetings/") or path == "/api/host/minutes":
                self.held.append(route)
                return
            if path.startswith("/api/"):
                return route.fulfill(json={"data": {}})
            mime = {".js": "application/javascript", ".css": "text/css", ".html": "text/html"}
            file = WEB / path[1:]
            if file.suffix not in mime or not file.is_file():
                return route.fulfill(status=404)
            data, content_type = file.read_bytes(), mime[file.suffix]
            if prefix:
                data = rewrite_text(data, prefix, content_type, ORIGIN + prefix)
            route.fulfill(body=data, content_type=content_type + "; charset=utf-8")

        page.route("**/*", serve)
        page.goto(ORIGIN + prefix + "/" + name + ".html" + ("?file=A.md" if deep_link else ""))
        return page

    def release(self, page, index=0, **response):
        # Playwright can emit the request event before the route callback has run.
        page.wait_for_function("i => window.hasHeldRequest(i)", arg=index)
        route = self.held.pop(index)
        # Chromium can abort an unread HTTP error body once fetch delivers its
        # status. Successful payloads must still finish transferring.
        if response.get("status") == 503:
            with page.expect_response(lambda res: res.request == route.request) as reply:
                route.fulfill(**response)
            self.assertEqual(reply.value.status, 503)
        else:
            with page.expect_request_finished(lambda req: req == route.request):
                route.fulfill(**response)
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")

    def history_race(self, prefix, late_response, refresh=False):
        page = self.open_page("history", prefix)
        rows = page.locator(".hist-link")
        with page.expect_request("**/meetings/A"):
            rows.first.click()
        if refresh:
            with page.expect_request("**/meetings/A"):
                page.locator("#refreshBtn").click()
        else:
            page.locator("#backBtn").click()
            with page.expect_request("**/meetings/B"):
                rows.last.click()
        selected = "A" if refresh else "B"
        self.release(page, 1, json={"meeting": {"title": "当前会议"}, "minutes": {"markdown": notes(selected)}})
        expect(page.locator("#doc h1")).to_have_text(selected + "会议")
        self.release(page, **late_response)
        self.assertEqual(page.locator("#detailTitle").inner_text(), "当前会议")
        self.assertTrue(page.locator("#doc").is_visible())
        self.assertEqual(page.locator("#doc h1").inner_text(), selected + "会议")
        self.assertEqual(parse_qs(urlsplit(page.url).query)["id"], [selected])

    def test_slow_previous_meeting(self):
        self.history_race("", {"json": {"meeting": MEETINGS[0], "minutes": {"markdown": notes("A")}}})

    def test_slow_previous_error(self):
        self.history_race("/kunyu", {"status": 404, "json": {"code": "minutes_not_found", "meeting": MEETINGS[0]}})

    def test_refresh_same_meeting(self):
        self.history_race("", {"status": 409, "json": {"meeting_keys": ["A", "B"]}}, refresh=True)

    def select_second(self, prefix):
        page = self.open_page("minutes", prefix)
        page.wait_for_function("document.querySelector('#paper').hasAttribute('aria-busy')")
        self.release(page, body=notes("A"))
        expect(page.locator("#paper h1")).to_have_text("A会议")
        page.locator('[data-view="transcript"]').click()
        expect(page.locator("#paper")).to_contain_text("A发言")
        with page.expect_request("**/minutes?file=B.md"):
            page.locator('[data-file="B.md"]').click()
        return page

    def test_deep_link_paints_before_directory_and_binds_actions_afterward(self):
        page = self.open_page("minutes", "/kunyu", deep_link=True)
        self.release(page, body=notes("A"), headers={"X-Minutes-Meeting-Id": "A"})
        expect(page.locator("#paper h1")).to_have_text("A会议")
        expect(page.locator("#actionsPanel")).to_be_hidden()
        with page.expect_request("**/minutes/actions?meeting_key=A"):
            self.directory.fulfill(json={"data": {"items": [dict(MEETINGS[0], meeting_id="A")]}})
        expect(page.locator('[data-file="A.md"]')).to_have_attribute("aria-current", "true")
        expect(page.locator("#actionsPanel")).to_be_visible()

    def test_conflicting_directory_never_loads_another_meetings_actions(self):
        page = self.open_page("minutes", deep_link=True)
        reads = []
        page.on("request", lambda req: reads.append(req.url) if "/minutes/actions" in req.url else None)
        self.release(page, body=notes("A"), headers={"X-Minutes-Meeting-Id": "A"})
        self.directory.fulfill(json={"data": {"items": [dict(MEETINGS[0], meeting_id="B")]}})
        expect(page.locator('[data-file="A.md"]')).to_have_attribute("aria-current", "true")
        expect(page.locator("#paper h1")).to_have_text("A会议")
        expect(page.locator("#actionsPanel")).to_be_hidden()
        self.assertEqual(reads, [])

    def test_deep_link_failure_still_offers_latest_after_slow_directory(self):
        page = self.open_page("minutes", deep_link=True)
        self.release(page, status=503)
        self.directory.fulfill(json={"data": {"items": MEETINGS[::-1]}})
        with page.expect_request("**/minutes?file=B.md"):
            page.get_by_role("button", name="打开最新纪要").click()
        self.release(page, body=notes("B"))
        expect(page.locator("#paper h1")).to_have_text("B会议")

    def test_deep_link_late_body_does_not_replace_new_selection(self):
        page = self.open_page("minutes", deep_link=True)
        page.wait_for_function("() => window.hasHeldRequest(0)")
        self.directory.fulfill(json={"data": {"items": MEETINGS}})
        page.locator('[data-file="B.md"]').click()
        self.release(page, 1, body=notes("B"))
        self.release(page, 0, body=notes("A"), headers={"X-Minutes-Meeting-Id": "A"})
        expect(page.locator("#paper h1")).to_have_text("B会议")
        self.assertEqual(parse_qs(urlsplit(page.url).query)["file"], ["B.md"])

    def test_agenda_chapters_keep_host_generated_metadata_rows(self):
        # host.brain._legacy_minutes_sections appends these fields after the status.
        body = ("# B会议\n## 议程\n"
                "1. 验收开场（5分钟，done）｜负责人：编导\n"
                "2. 演示（含问答）（20分钟，done）｜目标：对齐｜完成判据：已演示；已回答｜负责人：李工\n"
                "3. 复盘（4分钟，skipped）｜完成判据：给出反馈\n"
                "4. 收尾（2分钟，done）\n"
                "5. 无效（10分钟，done）任意尾文\n")
        page = self.select_second("/kunyu")
        self.release(page, body=body)
        page.locator('[data-view="summary"]').click()
        expect(page.locator("#paper .md-chapter-title")).to_have_text(
            ["验收开场", "演示（含问答）", "复盘", "收尾"])
        expect(page.locator("#paper")).to_contain_text("3/4 项议程完成")

    def pending_clipboard(self, page):
        # Synthetic clipboard only. Complete permission prompts in a controlled order.
        page.evaluate("""() => {
            window.copies = [];
            window.fallbacks = [];
            Object.defineProperty(navigator, 'clipboard', {value: {
                writeText: text => new Promise((resolve, reject) => copies.push({text, resolve, reject}))
            }});
            document.execCommand = command => {
                if (command !== 'copy') return false;
                fallbacks.push(document.querySelector('textarea[data-copy-fallback]').value);
                return true;
            };
        }""")

    def test_late_copy_denial_cannot_replace_new_meeting(self):
        page = self.select_second("/kunyu")
        self.release(page, body=notes("B"))
        self.pending_clipboard(page)
        copy = page.locator("#copyMinutes")
        toast = page.locator("#copyToast")
        copy.click()
        expect(toast).to_contain_text("正在复制文字记录")
        page.locator('[data-file="A.md"]').click()
        expect(toast).to_have_text("")
        self.release(page, body=notes("A"))
        copy.click()
        page.evaluate("copies[1].resolve()")
        expect(toast).to_contain_text("已复制文字记录")
        self.assertIn("A发言", page.evaluate("copies[1].text"))
        page.evaluate("copies[0].reject()")
        self.assertEqual(page.evaluate("fallbacks"), [])
        page.emulate_media(media="print")
        expect(toast).to_be_hidden()

    def test_copy_feedback_belongs_to_the_current_view(self):
        page = self.select_second("")
        self.release(page, body=notes("B"))
        self.pending_clipboard(page)
        copy = page.locator("#copyMinutes")
        toast = page.locator("#copyToast")
        copy.click()
        page.locator('[data-view="summary"]').click()
        page.evaluate("copies[0].resolve()")
        expect(toast).to_have_text("")
        copy.click()
        page.evaluate("copies[1].reject()")
        expect(toast).to_contain_text("已复制会议纪要")
        self.assertEqual(page.evaluate("fallbacks"), [page.locator("#paper").inner_text().strip()])
        page.locator('[data-view="transcript"]').click()
        expect(toast).to_have_text("")

    def test_only_latest_click_can_fallback_and_offer_manual_copy(self):
        page = self.select_second("")
        self.release(page, body=notes("B"))
        self.pending_clipboard(page)
        copy = page.locator("#copyMinutes")
        toast = page.locator("#copyToast")
        copy.click()
        copy.click()
        page.evaluate("copies[0].reject()")
        self.assertEqual(page.evaluate("fallbacks"), [])
        page.evaluate("document.execCommand = () => false; copies[1].reject()")
        expect(toast).to_contain_text("请手动选中正文复制")
        self.assertEqual(page.locator("textarea[data-copy-fallback]").count(), 0)

    def test_print_only_current_meeting(self):
        page = self.select_second("/kunyu")
        pdf = page.locator("#downloadPdf")
        disabled = pdf.is_disabled()
        pending = page.locator("#paper").inner_text()
        self.release(page, body=notes("B"))
        self.assertTrue(disabled)
        self.assertNotIn("A发言", pending)
        pdf.click()
        self.assertIn("B发言", page.evaluate("window.printed"))
        self.assertNotIn("A发言", page.evaluate("window.printed"))

    def test_empty_and_retry(self):
        page = self.select_second("")
        self.release(page, body="")
        self.assertNotIn("A发言", page.locator("#paper").inner_text())
        self.assertTrue(page.locator("#downloadPdf").is_disabled())
        self.assertEqual(parse_qs(urlsplit(page.url).query)["file"], ["B.md"])
        with page.expect_request("**/minutes?file=B.md"):
            page.locator('[data-file="B.md"]').click()
        self.release(page, body=notes("B"))
        expect(page.locator("#paper")).to_contain_text("B发言")
        expect(page.locator("#downloadPdf")).to_be_enabled()

    def test_retry_keeps_selected_meeting_in_view(self):
        page = self.select_second("/kunyu")
        pdf = page.locator("#downloadPdf")
        for response in (dict(status=503), dict(content_type="text/html", body="login"), dict(body="  ")):
            self.release(page, **response)
            retry = page.locator("#paper .empty-actions button").first
            self.assertEqual(retry.inner_text(), "重新读取这场纪要")
            box = retry.bounding_box()
            self.assertGreaterEqual(box["height"], 44)
            self.assertLessEqual(box["y"] + box["height"], page.viewport_size["height"])
            self.assertTrue(pdf.is_disabled())
            self.assertNotIn("A发言", page.locator("#paper").inner_text())
            with page.expect_request("**/minutes?file=B.md"):
                retry.click()
            self.assertTrue(pdf.is_disabled())
        self.release(page, body=notes("B"))
        expect(page.locator("#paper")).to_contain_text("B发言")
        pdf.click()
        self.assertIn("B发言", page.evaluate("window.printed"))
        self.assertNotIn("A发言", page.evaluate("window.printed"))

    def test_retry_is_not_obscured_by_other_actions_at_layout_breakpoints(self):
        for width in (641, 981, 1024):
            with self.subTest(width=width):
                page = self.select_second("/kunyu")
                page.set_viewport_size({"width": width, "height": 844})
                self.release(page, status=503)
                retry = page.get_by_role("button", name="重新读取这场纪要")
                self.assertTrue(retry.evaluate(
                    "e => e.scrollWidth <= e.clientWidth + 1 && e.scrollHeight <= e.clientHeight + 1"))
                with page.expect_request("**/minutes?file=B.md"):
                    retry.click()
                self.assertEqual(parse_qs(urlsplit(page.url).query)["file"], ["B.md"])
                self.release(page, body=notes("B"))
                expect(page.locator("#paper")).to_contain_text("B发言")
                self.assertNotIn("A发言", page.locator("#paper").inner_text())

    def test_opening_latest_after_error_is_explicit(self):
        page = self.select_second("")
        self.release(page, status=404)
        with page.expect_request("**/minutes?file=A.md"):
            page.get_by_role("button", name="打开最新纪要").click()
        self.assertTrue(page.locator("#downloadPdf").is_disabled())
        self.release(page, body=notes("A"))
        expect(page.locator("#paper")).to_contain_text("A发言")
        self.assertEqual(parse_qs(urlsplit(page.url).query)["file"], ["A.md"])
