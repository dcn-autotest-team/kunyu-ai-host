"""History freshness on the actual management page; all browser requests are local fixtures."""
import mimetypes
import os
from pathlib import Path
import unittest
from urllib.parse import unquote, urlsplit

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


WEB = Path(__file__).resolve().parents[1] / "web"
HISTORY = "/api/admin/metrics/history"


def sample(meeting):
    return {"code": 0, "data": {"available": True, "samples": [],
                               "meetings": [{"meeting_id": meeting, "turn_p90_ms": 1234}]}}


@unittest.skipIf(sync_playwright is None, "Playwright required for browser checks")
class HistoryFreshnessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        options = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        cls.browser = cls.pw.chromium.launch(headless=True, **options)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        ctx = self.browser.new_context(service_workers="block", timezone_id="Asia/Shanghai")
        self.addCleanup(ctx.close)
        self.reply = (200, sample("MEETING_A"))
        self.calls = 0

        def route(req):
            url = urlsplit(req.request.url)
            if url.hostname != "kunyu.test":
                return req.abort()
            if url.path == HISTORY:
                self.calls += 1
                status, data = self.reply
                return req.fulfill(status=status, json=data)
            if url.path.startswith("/api/"):
                return req.fulfill(status=503, json={"code": 503})
            path = (WEB / unquote(url.path).lstrip("/")).resolve()
            if WEB in path.parents and path.is_file():
                return req.fulfill(body=path.read_bytes(),
                                   content_type=mimetypes.guess_type(str(path))[0] or "application/octet-stream")
            return req.abort()
        ctx.route("**/*", route)
        self.page = ctx.new_page()
        self.page.set_default_timeout(2500)
        self.page.clock.set_fixed_time("2026-12-08T01:02:03Z")

    def load(self):
        with self.page.expect_response(lambda r: urlsplit(r.url).path == HISTORY):
            self.page.goto("https://kunyu.test/manage.html#admin")

    def refresh(self, retry=False):
        with self.page.expect_response(lambda r: urlsplit(r.url).path == HISTORY):
            if retry:
                self.page.locator("#historyRow").get_by_role("button", name="重试").click()
            else:
                self.page.get_by_role("button", name="刷新数据").click()

    def test_stale_values_keep_success_time_and_local_retry_recovers(self):
        self.load()
        row = self.page.locator("#historyRow")
        table = self.page.locator("#sliContainer")
        expect(table).to_contain_text("MEETING_A")
        expect(row).to_contain_text("09:02:03")

        self.page.clock.set_fixed_time("2026-12-08T02:03:04Z")
        self.reply = (503, {"code": 503})
        self.refresh()
        expect(row).to_contain_text("上次成功", timeout=2000)
        expect(row).to_contain_text("09:02:03")
        expect(row).not_to_contain_text("10:03:04")
        expect(table).to_contain_text("MEETING_A")
        expect(table).to_contain_text("1.23s")
        expect(table.locator("..")).to_contain_text("非最新")

        # A 404 after a successful load is an outage, not first-load compatibility.
        self.reply = (404, {"code": 404})
        self.refresh(retry=True)
        expect(row).to_be_visible()
        expect(row).to_contain_text("上次成功")
        self.reply = (200, sample("MEETING_B"))
        self.refresh(retry=True)
        expect(table).to_contain_text("MEETING_B")
        expect(table).not_to_contain_text("MEETING_A")
        expect(row).to_contain_text("10:03:04")
        expect(row).not_to_contain_text("非最新")
        expect(row.get_by_role("button", name="重试")).to_be_hidden()

    def test_only_initial_404_hides_optional_history(self):
        self.reply = (404, {"code": 404})
        self.load()
        row = self.page.locator("#historyRow")
        expect(row).to_be_hidden()
        self.reply = (503, {"code": 503})
        self.refresh()
        expect(row).to_be_visible(timeout=2000)
        expect(row).to_contain_text("加载失败")
        expect(row).not_to_contain_text("还没有历史会议")
        expect(row).not_to_contain_text("09:02:03")
        self.reply = (200, {"code": 0, "data": {"available": True, "meetings": [], "samples": []}})
        self.refresh(retry=True)
        expect(row).to_contain_text("还没有历史会议")
        expect(row).not_to_contain_text("加载失败")
        expect(row.get_by_role("button", name="重试")).to_be_hidden()
