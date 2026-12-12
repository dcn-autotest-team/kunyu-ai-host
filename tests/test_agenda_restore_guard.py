"""Offline Chromium: a named rehearsal must never fall back to the sample rundown."""
import json
import os
from pathlib import Path
import unittest
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


WEB = Path(__file__).resolve().parents[1] / "web"
PLAN = {"schema": "kunyu-kickoff-plan/1", "cues": [
    {"id": "real", "kind": "fixed", "title": "现场致辞", "minutes": 3,
     "owner": "", "content": "欢迎来到技术交流会。", "backup": ""}
]}
RECORD = {"version": 8, "rundown_id": "show09", "plan": PLAN}


class AgendaRestoreGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_BIN"))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(3000)
        self.reads, self.writes, self.dialogs, self.errors = [], [], [], []
        self.code, self.record, self.client_missing = 503, None, False
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("dialog", self.confirm)
        self.page.route("**/*", self.serve)
        self.addCleanup(lambda: self.assertEqual(self.errors, []))

    def confirm(self, dialog):
        self.dialogs.append(dialog.message)
        if self.record == RECORD:
            dialog.accept()
        else:
            dialog.dismiss()

    def serve(self, route):
        req = route.request
        url = urlsplit(req.url)
        path = url.path.removeprefix("/kunyu/")
        if path == "api/show/rehearsal-plan":
            if req.method == "GET":
                self.reads.append(parse_qs(url.query)["rundown_id"][0])
                return route.fulfill(status=self.code, json={"plan": self.record})
            self.writes.append(req.post_data_json)
            return route.fulfill(json={"version": 9})
        if req.method != "GET":
            return route.abort()
        if path == "console.html":
            return route.fulfill(content_type="text/html", body="<title>编导台</title>")
        if self.client_missing and path.endswith("rehearsal-plan-client.js"):
            return route.fulfill(status=404)
        if path == "meeting-agenda.html" or path.startswith("assets/js/"):
            return route.fulfill(path=str(WEB / path))
        if path.endswith(".css"):
            return route.fulfill(content_type="text/css", body="")
        return route.fulfill(status=404)

    def open(self, suffix="?rundown=show09"):
        self.page.goto("http://127.0.0.1/kunyu/meeting-agenda.html" + suffix)
        self.page.wait_for_function("""() => !document.querySelector('#meetingAgendaDesk')
            .textContent.includes('正在加载会议议程')""")

    def assert_blocked(self):
        self.dialogs.clear()
        self.page.locator(".kt-flow-next").evaluate("a => a.click()")
        self.assertEqual(self.dialogs, [])
        expect(self.page.locator("dialog[open]")).to_have_count(0)
        self.assertEqual(self.writes, [])
        self.assertIsNone(self.page.evaluate("sessionStorage.getItem('kunyu.console.agenda')"))
        expect(self.page.locator("[data-v=title]")).to_have_count(0)
        expect(self.page.get_by_role("button", name="重新加载节目单")).to_be_visible()

    def test_http_failure_then_retry_hands_off_the_named_plan_only(self):
        self.open()
        self.assert_blocked()
        self.code, self.record = 200, RECORD
        self.page.get_by_role("button", name="重新加载节目单").click()
        expect(self.page.locator("[data-v=title]")).to_have_text("现场致辞")
        self.page.locator(".kt-flow-next").click()
        box = self.page.get_by_role("dialog")
        box.get_by_role("button", name="取消").click()
        self.assertEqual(self.dialogs + self.writes, [])
        self.assertIsNone(self.page.evaluate("sessionStorage.getItem('kunyu.console.agenda')"))
        self.page.locator(".kt-flow-next").click()
        box.get_by_role("button", name="载入节目单").click()
        self.page.wait_for_url("**/console.html?agenda=loaded#meetingAgenda")
        self.assertEqual(self.reads, ["show09", "show09"])
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.writes[0]["version"], 8)
        self.assertEqual(self.writes[0]["rundown_id"], "show09")
        handoff = json.loads(self.page.evaluate("sessionStorage.getItem('kunyu.console.agenda')"))
        self.assertEqual(self.writes[0]["plan"], handoff)
        self.assertEqual([cue["title"] for cue in handoff["cues"]], ["现场致辞"])

    def test_absent_invalid_and_wrong_rundown_do_not_offer_the_sample(self):
        self.code = 200
        for self.record in (None, {**RECORD, "plan": {}}, {**RECORD, "rundown_id": "other"}):
            with self.subTest(record=self.record):
                self.open()
                self.assert_blocked()

    def test_previous_rundown_cannot_be_handed_off_as_a_different_one(self):
        self.page.add_init_script("sessionStorage.setItem('kunyu.console.agenda',"
                                  + json.dumps(json.dumps(PLAN)) + ");"
                                  + "sessionStorage.setItem('kunyu.meeting-agenda.rundown','older')")
        self.open("?rundown=show09&from=console")
        self.assertEqual(self.reads, ["show09"])
        self.page.locator(".kt-flow-next").click()
        self.assertEqual(self.dialogs + self.writes, [])
        expect(self.page.get_by_role("button", name="重新加载节目单")).to_be_visible()

    def test_missing_client_script_fails_closed(self):
        self.client_missing = True
        self.open()
        self.assert_blocked()

    def test_unnamed_rehearsal_still_has_the_default_and_blank_options(self):
        self.open("")
        expect(self.page.locator("[data-v=title]")).to_have_text("正式开场")
        self.page.locator("[data-a=editor]").click()
        self.page.locator(".ma-editor summary").click()
        self.page.locator("[data-v=preset]").select_option("blank")
        self.page.locator("[data-a=template]").click()
        self.page.locator("[data-a=yes]").click()
        expect(self.page.locator("[data-v=name]")).to_have_value("待命名环节")
        self.assertEqual(self.reads + self.writes, [])

    def test_explicit_local_handoff_survives_a_server_outage(self):
        self.page.add_init_script("sessionStorage.setItem('kunyu.meeting-agenda.incoming',"
                                  + json.dumps(json.dumps(PLAN)) + ");"
                                  + "sessionStorage.setItem('kunyu.meeting-agenda.rundown','show09')")
        self.open("#handoff")
        expect(self.page.locator("[data-v=title]")).to_have_text("现场致辞")
        self.assertEqual(self.reads + self.writes, [])
