"""Lock the single default rundown (kickoff annual-180, 12 cues / 180 minutes).

The console-next example, kickoff's template start and meeting-agenda's untouched
default must all derive from ``KunyuKickoffCore.defaultProgramme``; three separate
samples (3/28, 12/180, 12/120) must not come back.
"""
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class StaticContract(unittest.TestCase):
    def test_core_exports_frozen_default_programme(self):
        src = (ROOT / "web/assets/js/kickoff-core.js").read_text(encoding="utf-8")
        self.assertIn("const defaultProgramme = templates[0];", src)
        self.assertRegex(src, r"return Object\.freeze\(\{[^}]*defaultProgramme[^}]*\}\)")

    def test_three_pages_derive_from_default_programme(self):
        console = (ROOT / "web/console-next.html").read_text(encoding="utf-8")
        agenda_desk = (ROOT / "web/assets/js/meeting-agenda-desk.js").read_text(encoding="utf-8")
        self.assertIn("core.defaultProgramme.cues.map", console)
        self.assertIn("id:'demo-'", console)
        self.assertNotIn("rows.agenda", console, "console 示例必须来自默认模板，不能再写死 3 条演示")
        self.assertIn("core.defaultProgramme || presets[0]", agenda_desk)
        self.assertNotIn("p.id === 'annual-120'", agenda_desk, "annual-120 仍是可选模板，不能是默认")

    def test_script_cache_busting_uses_programme_tag(self):
        for rel in ("web/console-next.html", "web/kickoff.html", "web/meeting-agenda.html"):
            html = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("kickoff-core.js?v=20261211-programme", html, rel)
            self.assertNotIn("kickoff-core.js?v=20261210-prepared", html, rel)
            self.assertNotIn("kickoff-core.js?v=20261210-cue-material", html, rel)


class DefaultProgrammePages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise unittest.SkipTest("Playwright is required")
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=ROOT / "web"))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}/"
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(args=["--no-sandbox"])
        cls.addClassCleanup(cls.browser.close)

    def read_page(self, path, summary, rows):
        page = self.browser.new_page(viewport={"width": 1440, "height": 1000})
        self.addCleanup(page.close)
        page.goto(self.url + path, wait_until="load")
        page.wait_for_timeout(500)
        text = page.locator(summary).inner_text().strip()
        count = page.locator(rows).count()
        return text, count

    def test_console_example_is_default_programme(self):
        text, count = self.read_page(
            "console-next.html", "#rundownSummary", "#list [data-rundown-cue]")
        self.assertEqual(text, "示例节目单 · 12 项 / 180 分钟")
        self.assertEqual(count, 12)

    def test_kickoff_default_is_default_programme(self):
        text, count = self.read_page("kickoff.html", "#total-duration", "#cue-list > *")
        self.assertEqual(text, "180 分钟")
        self.assertEqual(count, 12)

    def test_agenda_default_is_default_programme(self):
        text, count = self.read_page(
            "meeting-agenda.html", '[data-v="summary"]', '[data-v="list"] > li')
        self.assertEqual(text, "12 个环节 · 180 分钟")
        self.assertEqual(count, 12)


if __name__ == "__main__":
    unittest.main()
