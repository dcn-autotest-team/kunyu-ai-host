"""#708 本场会议名称跨刷新/议程往返/模板起步保持，且不写进节目单。"""
import json
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
BASE = "http://127.0.0.1/kunyu/kickoff.html"
DRAFT = "kunyu.kickoff.local-draft.v1"
TITLE_DRAFT = "kunyu.kickoff.meeting-title.v1"
NAME = "客户成功大会 2026"


class MeetingTitle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        import os
        exe = os.getenv("KUNYU_TEST_CHROMIUM") or os.getenv("CHROMIUM_BIN")
        cls.browser = cls.pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        cls.addClassCleanup(cls.browser.close)

    def page_at(self, width, height):
        p = self.browser.new_page(viewport={"width": width, "height": height})
        self.addCleanup(p.close)
        errors, writes = [], []
        self.addCleanup(lambda: self.assertEqual(errors, []))
        self.addCleanup(lambda: self.assertEqual([w for w in writes if "rehearsal-plan" in w[1]], []))
        p.on("pageerror", lambda err: errors.append(str(err)))
        p.on("request", lambda r: writes.append((r.method, urlsplit(r.url).path)) if r.method != "GET" else None)
        p.route("**/*", self.serve)
        p.set_default_timeout(5000)
        return p

    @staticmethod
    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if req.method != "GET":
            return route.fulfill(status=405)
        if path.startswith("/kunyu/"):
            f = WEB / path[len("/kunyu/"):]
            if f.is_file():
                return route.fulfill(path=str(f))
        route.fulfill(status=404)

    def state(self, p):
        return p.evaluate("""() => ({
          input: document.getElementById('plan-title').value,
          header: document.getElementById('meetingTitleLabel').textContent,
          mast: document.getElementById('mastMeetingTitle').textContent,
          local: Object.fromEntries(Array.from({length: localStorage.length}, (_, i) =>
            [localStorage.key(i), localStorage.getItem(localStorage.key(i))]))})""")

    def draft_plan(self, p):
        raw = p.evaluate("k => { const d = JSON.parse(sessionStorage.getItem(k) || 'null'); return d && d.plan; }", DRAFT)
        self.assertIsNotNone(raw)
        return raw

    def rename_without_blur(self, p, name):
        # Focus stays in the input: the 250ms input debounce has to persist it (#708).
        p.locator("#plan-title").fill(name)
        p.wait_for_timeout(400)

    def reload(self, p):
        p.reload()
        p.wait_for_selector("#plan-title", state="visible")

    def test_title_survives_reload_rehearsal_and_template_start(self):
        for width, height in ((390, 844), (1440, 900)):
            with self.subTest(viewport=f"{width}x{height}"):
                p = self.page_at(width, height)
                p.goto(BASE + "?edit=1")
                p.wait_for_selector("#plan-title", state="visible")

                # 1) rename -> reload, no blur/change in between
                self.rename_without_blur(p, NAME)
                self.reload(p)
                st = self.state(p)
                expect(p.locator("#plan-title")).to_have_value(NAME)
                expect(p.locator("#meetingTitleLabel")).to_have_text(NAME)
                self.assertIn(NAME, st["mast"])
                self.assertIn(NAME, st["local"].get(TITLE_DRAFT, ""))
                self.assertIn(TITLE_DRAFT, st["local"])

                # 2) change writes both keys; the {schema,cues} plan bytes stay identical
                plan_before = self.draft_plan(p)
                p.locator("#plan-title").fill(NAME + " 修订")
                p.wait_for_timeout(400)
                p.locator("#plan-title").press("Tab")
                p.wait_for_timeout(300)
                self.rename_without_blur(p, NAME)
                st = self.state(p)
                rundown_titles = {k: v for k, v in st["local"].items() if k.startswith("kunyu.rundown-title.v1.")}
                self.assertEqual(list(rundown_titles.values()), [NAME])
                self.assertEqual(self.draft_plan(p), plan_before)
                self.assertEqual(sorted(json.loads(plan_before).keys()), ["cues", "schema"])

                # 3) into rehearsal and back (?from=agenda), then template start + rename + reload
                p.locator('.kt-flow-next[data-next-key="agenda"]').click()
                p.locator("dialog.ma-confirm [data-a=yes]").click()
                p.wait_for_url("**/meeting-agenda.html*", timeout=15000)
                p.wait_for_timeout(800)
                p.goto(BASE + "?from=agenda")
                p.wait_for_selector("#plan-title", state="visible")
                expect(p.locator("#plan-title")).to_have_value(NAME)
                expect(p.locator("#meetingTitleLabel")).to_have_text(NAME)

                p.goto(BASE + "?edit=1")
                p.wait_for_selector("#plan-title", state="visible")
                p.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
                p.reload()
                p.wait_for_selector("#plan-title", state="visible")
                p.locator("#template-select").select_option("annual-180")
                p.locator("#template-apply").click()
                p.locator("dialog.ma-confirm [data-a=yes]").click()
                p.locator("dialog.ma-confirm").wait_for(state="detached")
                self.rename_without_blur(p, NAME)
                self.reload(p)
                expect(p.locator("#plan-title")).to_have_value(NAME)
                expect(p.locator("#meetingTitleLabel")).to_have_text(NAME)

                # 4) 主控复验路径：普通 kickoff 改名 -> 直接打开 ?from=agenda（query 不能另开一桶）
                p.goto(BASE)
                p.wait_for_selector("#plan-title", state="visible")
                p.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
                self.reload(p)
                self.rename_without_blur(p, NAME)
                p.goto(BASE + "?from=agenda")
                p.wait_for_selector("#plan-title", state="visible")
                expect(p.locator("#plan-title")).to_have_value(NAME)
                expect(p.locator("#meetingTitleLabel")).to_have_text(NAME)
                buckets = [json.loads(k)[0] for k in json.loads(self.state(p)["local"][TITLE_DRAFT])]
                self.assertEqual(set(buckets), {"/kunyu/kickoff.html"})


if __name__ == "__main__":
    unittest.main()
