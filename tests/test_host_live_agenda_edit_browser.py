"""Real agenda editor DOM interactions and host state. No remote or media services."""
import json
import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright
from host.brain import MeetingHost


class LiveAgendaEditorBrowserTest(unittest.TestCase):
    def test_reordered_renamed_cue_is_still_active_with_its_own_script(self):
        html = (Path(__file__).resolve().parents[1] / "web/host.html").read_text()
        # Keep the actual markup, controls and callbacks, without starting RTC,
        # microphone, or unrelated boot-time providers.
        markup = re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.I | re.S)
        script = html[html.index("const AGENDA_DEFAULTS ="):html.index("function renderAgendaLive(")]
        with patch("host.brain.get_provider", None), patch("host.brain.MinutesEngine", None):
            host = MeetingHost("fixture", agenda=[
                {"id": "a", "title": "嘉宾分享", "script": "甲的台词", "minutes": 5},
                {"id": "b", "title": "嘉宾分享", "script": "乙的台词", "minutes": 5},
            ])
        self.addCleanup(host.release_speech_worker)
        host.state = "discussing"
        host.current = 1
        host.item_started_at = 123
        host.agenda[0]["status"] = "done"
        host.agenda[1]["status"] = "active"
        posted = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"))
            try:
                page = browser.new_page()
                def route(req):
                    if req.request.url == "http://agenda.test/host.html":
                        return req.fulfill(body=markup, content_type="text/html")
                    if req.request.url == "http://agenda.test/api/host/agenda":
                        posted.append(req.request.post_data_json["items"])
                        host.update_agenda(posted[-1])
                        return req.fulfill(json={"code": 0, "data": {}})
                    return req.abort()
                page.route("**/*", route)
                page.goto("http://agenda.test/host.html")
                page.add_script_tag(content="const LS_AGENDA='fixture'; let agendaEditLive=false;"
                                    "function refreshStatus(){} function showError(t){throw Error(t)};"
                                    "let lastBrain={agenda:" + json.dumps(host.agenda) + "};" + script)
                # Panels unrelated to the editor are not booted in this fixture.
                page.locator("#btnAgendaAdjust").dispatch_event("click")
                page.locator(".kt-agenda-title").nth(1).fill("第二位嘉宾", force=True)
                page.locator(".kt-agenda-grip").nth(1).press("ArrowUp")
                with page.expect_response("**/api/host/agenda"):
                    page.locator("#btnAgendaApply").dispatch_event("click")
            finally:
                browser.close()
        self.assertEqual([item.get("id") for item in posted[0]], ["b", "a"])
        self.assertEqual((host.current, host.item_started_at), (0, 123))
        self.assertEqual([(item["script"], item["status"]) for item in host.agenda],
                         [("乙的台词","active"), ("甲的台词","done")])
