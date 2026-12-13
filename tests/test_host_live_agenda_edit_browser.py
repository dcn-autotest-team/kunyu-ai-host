"""Real agenda editor DOM interactions and host state. No remote or media services."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from host.brain import MeetingHost


class LiveAgendaEditorBrowserTest(unittest.TestCase):
    def test_reordered_renamed_cue_is_still_active_with_its_own_script(self):
        web = Path(__file__).resolve().parents[1] / "web"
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
        posted, writes, errors = [], [], []
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"))
            try:
                page = browser.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))

                # Load the actual page and let the status poll expose the editor.
                # Do not slice inline JS (it depends on rundown and permission state).
                def route(req):
                    url = urlsplit(req.request.url)
                    if url.hostname != "agenda.test":
                        return req.abort()
                    if req.request.method == "POST":
                        writes.append(url.path)
                        if url.path != "/api/host/agenda":
                            return req.abort()
                        posted.append(req.request.post_data_json["items"])
                        host.update_agenda(posted[-1])
                        return req.fulfill(json={"code": 0, "data": {}})
                    if url.path == "/api/host/status":
                        return req.fulfill(json={"code": 0, "data": {
                            "running": True, "capture": "none", "agenda_editable": True,
                            "brain": host.status(),
                        }})
                    if url.path.startswith("/api/"):
                        return req.fulfill(json={"code": 0, "data": {}})
                    path = (web / url.path.lstrip("/")).resolve()
                    if web in path.parents and path.is_file():
                        return req.fulfill(path=str(path))
                    return req.fulfill(status=404, body="")

                page.route("**/*", route)
                page.goto("http://agenda.test/host.html")
                page.locator("#btnAgendaAdjust").click()
                page.locator(".kt-agenda-title").nth(1).fill("第二位嘉宾")
                page.locator(".kt-agenda-grip").nth(1).press("ArrowUp")
                with page.expect_response("**/api/host/agenda"):
                    page.locator("#btnAgendaApply").click()
                expect(page.locator("#agendaList .kt-agenda-row.is-active .kt-agenda-name")).to_have_text("第二位嘉宾")
                self.assertEqual(writes, ["/api/host/agenda"])
                self.assertEqual(errors, [])
            finally:
                browser.close()
        self.assertEqual([item.get("id") for item in posted[0]], ["b", "a"])
        self.assertEqual((host.current, host.item_started_at), (0, 123))
        self.assertEqual([(item["script"], item["status"]) for item in host.agenda],
                         [("乙的台词","active"), ("甲的台词","done")])
