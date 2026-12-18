"""#711 会名只随 rundown 身份：同一标签页切到另一场，议程标题不得沿用上一场会名。"""
import json
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
KICKOFF = "http://127.0.0.1/kunyu/kickoff.html"
AGENDA = "http://127.0.0.1/kunyu/meeting-agenda.html"
TITLE_KEYS = "kunyu.rundown-title.v1."


class AgendaTitleIsolation(unittest.TestCase):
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
        writes = []
        p.on("request", lambda r: writes.append((r.method, urlsplit(r.url).path)) if r.method != "GET" else None)
        self.addCleanup(lambda: self.assertEqual([w for w in writes if "rehearsal-plan" in w[1]], []))
        p.route("**/*", self.serve)
        p.set_default_timeout(8000)
        return p

    @staticmethod
    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if req.method != "GET":
            return route.fulfill(status=405)
        target = None
        if path.startswith("/kunyu/"):
            target = WEB / path[len("/kunyu/"):]
        elif path.startswith("/assets/"):
            target = WEB / path[1:]
        if target and target.is_file():
            return route.fulfill(path=str(target))
        route.fulfill(status=404)

    def title(self, p):
        return p.locator("#agendaMeetingTitle")

    def setup_a(self, p):
        p.goto(KICKOFF + "?edit=1")
        p.wait_for_selector("#plan-title", state="visible")
        p.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
        p.reload()
        p.wait_for_selector("#plan-title", state="visible")
        p.locator("#template-select").select_option("annual-180")
        p.locator("#template-apply").click()
        p.locator("dialog.ma-confirm [data-a=yes]").click()
        p.locator("dialog.ma-confirm").wait_for(state="detached")
        p.locator("#plan-title").fill("北区模拟会议")
        p.wait_for_timeout(400)
        p.locator("#plan-title").press("Tab")  # change: this meeting gets its own rundown
        p.wait_for_timeout(300)
        p.locator('.kt-flow-next[data-next-key="agenda"]').click()
        p.locator("dialog.ma-confirm [data-a=yes]").click()
        p.wait_for_url("**/meeting-agenda.html*", timeout=15000)
        p.wait_for_timeout(1000)
        expect(self.title(p)).to_have_text("本场：北区模拟会议")

    def test_other_rundown_never_shows_previous_meeting_title(self):
        for width, height in ((390, 844), (1366, 768)):
            with self.subTest(viewport=f"{width}x{height}"):
                p = self.page_at(width, height)
                self.setup_a(p)

                # Same tab, explicit other programme with no local title: nothing from the previous meeting.
                p.goto(AGENDA + "?rundown=ref-b&rehearsal=1")
                p.wait_for_timeout(1000)
                expect(self.title(p)).to_be_hidden()

                # That programme has its own title: its own name, not the previous one.
                p.goto(KICKOFF + "?rundown=ref-b&edit=1")
                p.wait_for_selector("#plan-title", state="visible")
                expect(p.locator("#meetingTitleLabel")).to_have_text("年度启动会")
                p.locator("#plan-title").fill("南区复盘会")
                p.wait_for_timeout(400)
                p.locator("#plan-title").press("Tab")
                p.wait_for_timeout(300)
                p.goto(AGENDA + "?rundown=ref-b&rehearsal=1")
                p.wait_for_timeout(1000)
                expect(self.title(p)).to_have_text("本场：南区复盘会")
                p.reload(); p.wait_for_timeout(1000)
                expect(self.title(p)).to_have_text("本场：南区复盘会")

                stored = p.evaluate("""() => Object.fromEntries(Array.from({length: localStorage.length}, (_, i) => {
                  const k = localStorage.key(i); return [k, localStorage.getItem(k)]; }))""")
                keys = {k[len(TITLE_KEYS):]: v for k, v in stored.items() if k.startswith(TITLE_KEYS)}
                self.assertEqual(sorted(keys.values()), ["北区模拟会议", "南区复盘会"], keys)
                a_id = [k for k, v in keys.items() if v == "北区模拟会议"][0]

                p.goto(AGENDA + f"?rundown={a_id}&rehearsal=1")
                p.wait_for_timeout(1000)
                expect(self.title(p)).to_have_text("本场：北区模拟会议")
                p.reload(); p.wait_for_timeout(1000)
                expect(self.title(p)).to_have_text("本场：北区模拟会议")

                # The handoff title is no longer a tab-wide key that another rundown could inherit.
                session_title = p.evaluate(
                    "() => sessionStorage.getItem('kunyu.meeting-agenda.title.v1')")
                self.assertIsNone(session_title)
                p.goto(KICKOFF + "?rundown=ref-b")
                p.wait_for_selector("#plan-title", state="visible")
                expect(p.locator("#meetingTitleLabel")).to_have_text("南区复盘会")
                p.goto(KICKOFF + f"?rundown={a_id}")
                p.wait_for_selector("#plan-title", state="visible")
                expect(p.locator("#meetingTitleLabel")).to_have_text("北区模拟会议")


if __name__ == "__main__":
    unittest.main()
