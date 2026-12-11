"""Test the actual rehearsal page and runner without sending anything to a venue."""
import json
import os
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
KEY = "kunyu.meeting-flow.rehearsed.v1"


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class RehearsalHandoffProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=WEB))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.origin = f"http://127.0.0.1:{server.server_port}/"
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.getenv("KUNYU_TEST_CHROMIUM")
        cls.browser = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        p = self.p = self.browser.new_page()
        self.addCleanup(p.close)
        writes = []
        def backend(route):
            if route.request.method not in ("GET", "HEAD"):
                writes.append(route.request.url)
            route.fulfill(json={"code": 0, "data": {}})
        p.route("**/api/**", backend)
        self.addCleanup(lambda: self.assertEqual(writes, []))
        cues = [dict(id=i, title="同名环节", minutes=m, kind="human", content="", owner="", backup="")
                for i, m in (("first", 1), ("unused", 0), ("last", 2))]
        plan = json.dumps({"schema": "kunyu-kickoff-plan/1", "cues": cues})
        p.add_init_script("sessionStorage.setItem('kunyu.meeting-agenda.incoming'," + json.dumps(plan) + ")")
        p.clock.install(time="2026-12-10T12:00:00")
        p.clock.pause_at("2026-12-10T12:00:01")
        p.goto(self.origin + "meeting-agenda.html#handoff")
        self.plan = p.evaluate("KunyuMeetingFlow.planText()")
        self.assertTrue(self.plan, p.locator("#meetingAgendaDesk").inner_text())
        self.assertEqual(json.loads(self.plan)["cues"][0]["id"], "first")

    def action(self, name):
        self.p.locator(f'[data-a="{name}"]').evaluate("b=>{if(b.hidden||b.disabled)throw Error('unavailable '+b.textContent);b.click()}")

    def marker(self):
        return self.p.evaluate("key=>sessionStorage.getItem(key)", KEY)

    def complete(self):
        for name in ("start", "continue", "continue"):
            self.action(name)
        self.assertIn("已结束", self.p.locator('[data-v="mode"]').inner_text())

    def test_marked_before_immediate_handoff(self):
        self.complete()
        self.p.route("**/console.html?**", lambda route:route.fulfill(content_type="text/html",body="handoff"))
        self.p.once("dialog", lambda dialog: dialog.accept())
        self.p.locator("nav[data-meeting-flow] .kt-flow-next").evaluate("b=>b.click()")
        self.p.wait_for_url("**/console.html?agenda=loaded#meetingAgenda")
        handed = self.p.evaluate("sessionStorage.getItem('kunyu.console.agenda')")
        self.assertEqual(handed, self.plan)
        self.assertEqual(self.marker(), handed)

    def test_operator_ends_early_is_not_a_complete_rehearsal(self):
        for name in ("start", "takeover", "finish"):
            self.action(name)
        self.p.clock.run_for(2300)
        self.assertIsNone(self.marker())

    def test_badge_is_removed_when_a_rehearsed_cue_is_edited(self):
        self.complete()
        self.p.clock.run_for(2300)
        chip = self.p.locator('[data-step-key="agenda"] .kt-flow-chip')
        self.assertEqual(chip.inner_text(), "已彩排")
        self.action("editor")
        self.p.locator('[data-v="name"]').fill("改过的环节")
        self.action("save")
        self.assertEqual(chip.inner_text(), "待彩排")

    def test_post_run_edit_does_not_certify_the_new_script(self):
        self.complete()
        self.action("editor")
        self.p.locator('[data-v="content"]').fill("临时新增的串词，从未彩排")
        self.action("save")
        modified = self.p.evaluate("KunyuMeetingFlow.planText()")
        self.assertNotEqual(modified, self.plan)
        self.p.clock.run_for(2300)
        self.assertEqual(self.marker(), self.plan)


if __name__ == "__main__":
    unittest.main()
