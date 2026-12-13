"""Use local wall time in preview, prepare payload and receipt; never start a meeting."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


WEB = Path(__file__).resolve().parents[1] / "web"


class HostScheduleClock(unittest.TestCase):
    def test_local_time_preview_payload_reset_and_retry(self):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("KUNYU_TEST_CHROMIUM"))
            try:
                for zone, offset in (("Asia/Shanghai", 8), ("America/New_York", -5), ("UTC", 0)):
                    with self.subTest(zone=zone):
                        page = browser.new_page(timezone_id=zone, viewport={"width": 390, "height": 844},
                                                is_mobile=True, has_touch=True)
                        try:
                            self.check_clock(page, zone, offset)
                        finally:
                            page.close()
            finally:
                browser.close()

    def check_clock(self, page, zone, offset):
        posts, errors = [], []

        def route(r):
            req = r.request
            path = urlsplit(req.url).path
            if req.method == "POST":
                posts.append((path, req.post_data_json))
            if path == "/api/meeting/prepare":
                return r.fulfill(json={"code": 0, "data": req.post_data_json})
            if path.startswith("/api/"):
                return r.fulfill(json={"code": 0, "data": {"brain": None, "running": False}})
            file = (WEB / path.lstrip("/")).resolve()
            if WEB in file.parents and file.is_file():
                return r.fulfill(path=str(file))
            return r.fulfill(status=404, body="")

        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", route)
        page.goto("https://host.invalid/host.html")
        page.wait_for_function("booted && !statusUnavailable")
        page.locator("#hostStartOptions > summary").tap()
        stamp = datetime(datetime.now().year + 2, 1, 5, 9, 0, tzinfo=timezone(timedelta(hours=offset)))
        field = page.locator("#startsAtCustom")
        submit = page.locator("#btnPrepareStart")
        hint = page.locator("#startHint")
        field.fill(stamp.strftime("%Y-%m-%dT%H:%M"))
        field.blur()
        expect(page.locator("#prepareScheduleValue")).to_contain_text("09:00")
        self.assertEqual(posts, [])
        submit.tap()
        expect(hint).to_contain_text("09:00")
        self.assertEqual(posts, [("/api/meeting/prepare", {"starts_at": int(stamp.timestamp() * 1000)})])
        page.locator("#startsAtNone").tap()
        self.assertEqual(field.input_value(), "")
        self.assertEqual(len(posts), 1)
        submit.tap()
        expect(hint).to_contain_text("即将开始")
        self.assertEqual(posts[-1], ("/api/meeting/prepare", {}))

        field.fill("2000-01-01T09:00")
        field.blur()
        submit.tap()
        expect(hint).to_contain_text("已经过去")
        if zone == "America/New_York":
            # New York skips 02:30 on the second Sunday of March.
            march = datetime(stamp.year, 3, 1)
            gap = march + timedelta(days=(6 - march.weekday()) % 7 + 7)
            field.fill(gap.strftime("%Y-%m-%dT02:30"))
            field.blur()
            submit.tap()
            expect(hint).to_contain_text("有效的开始时间")
        self.assertEqual(len(posts), 2)
        self.assertEqual(errors, [])
