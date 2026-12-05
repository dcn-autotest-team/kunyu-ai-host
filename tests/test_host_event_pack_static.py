"""Static guards for the optional ?event_pack= bridge in web/host.html.

The bridge is opt-in: without the query parameter the page must keep using
the local agenda draft exactly as before. These checks pin the entry points so
a later refactor cannot silently drop the pack integration.
"""
import re
import unittest
from pathlib import Path

HOST_HTML = Path(__file__).resolve().parents[1] / "web" / "host.html"


class HostEventPackStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HOST_HTML.read_text(encoding="utf-8")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", cls.html, re.S)
        cls.script = "\n".join(scripts)

    def test_event_pack_is_opt_in(self):
        self.assertIn("new URLSearchParams(location.search).get('event_pack')", self.script)
        self.assertIn("async function loadEventPack(", self.script)
        self.assertIn("function eventPackAgenda(", self.script)

    def test_kb_meeting_id_prefers_pack(self):
        self.assertIn("if (eventPackCache && eventPackCache.meeting_id)", self.script)
        self.assertIn("return String(eventPackCache.meeting_id)", self.script)

    def test_start_paths_send_event_and_start_at(self):
        for fn in ("async function startLoopback(", "async function startPlaybackOnly("):
            start = self.script.index(fn)
            end = self.script.find("\n}\n", start)
            block = self.script[start:end]
            self.assertIn("eventPackAgenda()", block, fn)
            self.assertIn("event: pack || undefined", block, fn)
            self.assertIn("start_at:", block, fn)

    def test_legacy_draft_still_exists(self):
        # Without ?event_pack the page must still be able to collect the local
        # agenda draft and start the meeting.
        self.assertIn("function collectAgenda(", self.script)
        self.assertIn("const LS_AGENDA", self.script)

    def test_pack_load_updates_stage_title_and_kb(self):
        self.assertIn("document.querySelector('.stage-title')", self.script)
        self.assertIn("refreshKb();", self.script)


if __name__ == "__main__":
    unittest.main()
