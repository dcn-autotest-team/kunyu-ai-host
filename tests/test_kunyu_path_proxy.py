"""Regression tests for the temporary external path proxy's link rewriting.

The root director console is linked as ``/console.html`` from the stage and
host pages. When those pages are served under ``/kunyu/``, the proxy must
rewrite that link too, while leaving the separate event console at
``/event/console.html`` with a single prefix.
"""
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROXY = ROOT / "deploy" / "relay" / "kunyu_path_proxy.py"
PUBLIC_BASE = "https://example.test/kunyu"


def load_proxy():
    spec = importlib.util.spec_from_file_location("kunyu_path_proxy_test", PROXY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class KunyuPathProxyRewriteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proxy = load_proxy()

    def rewrite(self, body):
        return self.proxy.rewrite_text(body, "/kunyu", "text/html", PUBLIC_BASE)

    def test_root_console_link_gets_public_prefix(self):
        self.assertEqual(
            self.rewrite(b'<a href="/console.html">'),
            b'<a href="/kunyu/console.html">',
        )

    def test_event_console_link_is_not_double_prefixed(self):
        self.assertEqual(
            self.rewrite(b'<a href="/event/console.html">'),
            b'<a href="/kunyu/event/console.html">',
        )
        self.assertEqual(
            self.rewrite(b'<a href="/kunyu/event/console.html">'),
            b'<a href="/kunyu/event/console.html">',
        )

    def test_stage_and_host_links_all_get_the_prefix(self):
        for name in ("index.html", "host.html"):
            raw = (ROOT / "web" / name).read_bytes()
            rewritten = self.rewrite(raw)
            expected = raw.count(b'href="/console.html"')
            self.assertGreater(expected, 0, name)
            self.assertEqual(rewritten.count(b'href="/kunyu/console.html"'), expected, name)
            self.assertNotIn(b'href="/console.html"', rewritten, name)

    def test_stage_brand_assets_keep_single_prefix_for_both_themes(self):
        raw = (ROOT / "web" / "index.html").read_bytes()
        rewritten = self.rewrite(raw)
        for theme, asset in (("light", "kutai-logo.png"), ("dark", "kutai-logo-white.png")):
            with self.subTest(theme=theme):
                tag = f'src="/kunyu/assets/{asset}" data-logo-fixed data-brand-theme="{theme}"'.encode()
                self.assertEqual(rewritten.count(tag), 1)
                self.assertNotIn(tag.replace(b"/kunyu/", b"/kunyu/kunyu/"), rewritten)
                self.assertTrue((ROOT / "web" / "assets" / asset).read_bytes().startswith(
                    b"\x89PNG\r\n\x1a\n"
                ))

    def test_event_console_page_keeps_single_prefix(self):
        raw = (ROOT / "event_host" / "web" / "qa-console.html").read_bytes()
        rewritten = self.rewrite(raw)
        self.assertIn(b"/kunyu/event/console.html", rewritten)
        self.assertNotIn(b"/kunyu/event/kunyu/console.html", rewritten)

    def test_turn_ice_script_is_injected_after_head(self):
        script = self.proxy.build_ice_script(
            '[{"urls":["turn:example.test:3478?transport=tcp"],'
            '"username":"kunyu","credential":"secret"}]'
        )
        raw = (ROOT / "web" / "host.html").read_bytes()
        rewritten = self.proxy.rewrite_text(
            raw, "/kunyu", "text/html", PUBLIC_BASE, script
        )
        self.assertIn(b"window.KUNYU_ICE_SERVERS=", rewritten)
        self.assertIn(b"turn:example.test:3478?transport=tcp", rewritten)
        self.assertIn(b"credential", rewritten)
        # The script must land before the page's own WebRTC code.
        self.assertLess(
            rewritten.index(b"window.KUNYU_ICE_SERVERS="),
            rewritten.index(b"RTCPeerConnection"),
        )

    def test_no_turn_script_keeps_rewrite_output_unchanged(self):
        raw = (ROOT / "web" / "host.html").read_bytes()
        self.assertEqual(
            self.rewrite(raw),
            self.proxy.rewrite_text(raw, "/kunyu", "text/html", PUBLIC_BASE, b""),
        )

    def test_turn_ice_json_is_validated(self):
        for raw in ("not json", "{}", "[]", '[{"urls":[]}]', '[{"urls":[1]}]'):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    self.proxy.build_ice_script(raw)

    def test_turn_ice_script_escapes_script_close(self):
        script = self.proxy.build_ice_script(
            '[{"urls":["turn:example.test:3478"],"credential":"</script>"}]'
        )
        # The credential must not close the wrapper script early.
        self.assertEqual(script.count(b"</script>"), 1)
        self.assertIn(b"<\\/script>", script)

    def test_paths_in_opaque_ice_values_are_not_application_links(self):
        script = self.proxy.build_ice_script(json.dumps([{
            "urls": "turn:relay.example:3478?transport=tcp",
            "username": "room/tts/1",
            "credential": "demo/api/test/assets/logo/host.html</script>",
        }]))
        for page in ("host.html", "index.html"):
            with self.subTest(page=page):
                body = (ROOT / "web" / page).read_bytes()
                out = self.proxy.rewrite_text(body, "/kunyu", "text/html", PUBLIC_BASE, script)
                self.assertEqual(out.count(script), 1)
                self.assertIn(b'href="/kunyu/console.html"', out)
                self.assertNotIn(b"demo/kunyu/api/", out)


if __name__ == "__main__":
    unittest.main()
