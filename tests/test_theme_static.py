"""Static wiring checks for the unified theme layer."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
THEME_JS = ROOT / "web" / "assets" / "theme.js"
THEME_CSS = ROOT / "web" / "assets" / "theme.css"

PAGES = [
    "web/admin.html",
    "web/admin-en.html",
    "web/avatar.html",
    "web/avatar-en.html",
    "web/avatars.html",
    "web/avatars-en.html",
    "web/docs.html",
    "web/minutes.html",
    "web/tts/index.html",
    "web/tts/index-en.html",
    "web/tts/voice.html",
    "web/virtualcam.html",
    "web/voice_ab.html",
    "web/index-en.html",
    "web/manage.html",
    "web/templates.html",
    "web/host.html",
    "web/meeting-agenda.html",
]


class ThemeStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = THEME_JS.read_text(encoding="utf-8")
        cls.css = THEME_CSS.read_text(encoding="utf-8")

    def test_theme_assets_exist_and_are_self_hosted(self):
        self.assertTrue(THEME_JS.is_file(), THEME_JS)
        self.assertTrue(THEME_CSS.is_file(), THEME_CSS)
        self.assertIn("kunyu_theme", self.js)
        self.assertIn("data-theme", self.css)
        self.assertNotIn("cdn.jsdelivr.net", self.js)
        self.assertNotIn("unpkg.com", self.js)

    def test_pages_wire_theme_and_tokens(self):
        for rel in PAGES:
            path = ROOT / rel
            self.assertTrue(path.is_file(), path)
            html = path.read_text(encoding="utf-8")
            self.assertIn("/assets/theme.js", html, rel)
            self.assertIn("data-theme", html, rel)
            # host.html keeps its stage palette inline; all other pages
            # consume the shared token stylesheet.
            if rel != "web/host.html":
                self.assertIn("/assets/theme.css", html, rel)

    def test_theme_key_is_shared_not_page_local(self):
        # manage.html migrates the old page-local key; no new page may write it.
        self.assertNotIn("kunyu_manage_theme", self.js)
        for rel in ("web/index-en.html", "web/manage.html", "web/host.html"):
            html = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("localStorage.setItem('kunyu_manage_theme'", html, rel)


if __name__ == "__main__":
    unittest.main()
