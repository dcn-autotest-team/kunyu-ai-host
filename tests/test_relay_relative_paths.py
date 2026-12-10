"""A prefixed response must leave document-relative URL tokens relative."""
import unittest

from deploy.relay.kunyu_path_proxy import rewrite_text


class RelayRelativePaths(unittest.TestCase):
    @staticmethod
    def rewrite(body):
        return rewrite_text(body, "/kunyu", "application/javascript", "https://example.test/kunyu")

    def test_relative_entries_unchanged(self):
        for path in (b"./assets/js/stage-cover-url.js?v=1", b"./api/host/end-with-stage",
                     b"./api/stage/covers/file/image.webp", b"./index.html",
                     b"../console.html", b"./tts/index", b"./event/console.html"):
            with self.subTest(path=path):
                self.assertEqual(self.rewrite(path), path)

    def test_root_entries_still_prefixed_exactly_once(self):
        for path in (b"/assets/js/file.js", b"/api/host/status", b"/index.html",
                     b"/console.html", b"/event/console.html", b"/tts/"):
            with self.subTest(path=path):
                result = self.rewrite(path)
                self.assertEqual(result, b"/kunyu" + path)
                self.assertEqual(self.rewrite(result), result)

    def test_mixed_html_css_and_script(self):
        raw = b'<script src="./assets/helper.js"></script> url(../assets/tile.png) fetch("/api/host/status") link.href="/"'
        expected = raw.replace(b'"/api/', b'"/kunyu/api/').replace(b'href="/"', b'href="/kunyu/"')
        self.assertEqual(self.rewrite(raw), expected)
