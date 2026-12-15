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

    def test_tts_dir_redirect_location_keeps_the_public_prefix(self):
        """issue #386：应用对 /tts 回 301 到 /tts/index.html，公网必须带 /kunyu。"""
        rewrite = self.proxy.Handler._rewrite_location
        for value in ("/tts/index.html", "/tts/"):
            with self.subTest(value=value):
                self.assertEqual(rewrite(None, value, "/kunyu"), "/kunyu" + value)
        # 前缀已存在时不重复叠加。
        self.assertEqual(
            rewrite(None, "/kunyu/tts/index.html", "/kunyu"), "/kunyu/tts/index.html"
        )


class KunyuPathProxyWebSocketHeadersTests(unittest.TestCase):
    """#358：WS 握手先剥离客户端转发头，再写中继自己的受信头。"""

    @classmethod
    def setUpClass(cls):
        cls.proxy = load_proxy()

    def headers(self, public_origin="https://kunyu.yanwh.ggff.net", extra=None):
        client = [
            ("Host", "kunyu.yanwh.ggff.net"),
            ("Origin", "https://kunyu.yanwh.ggff.net"),
            ("Sec-WebSocket-Key", "dGhlIHNhbXBsZSBub25jZQ=="),
            ("Sec-WebSocket-Version", "13"),
        ]
        client.extend(extra or [])
        return self.proxy.websocket_handshake_headers(
            "/api/show/ws?role=operator", "127.0.0.1:8010", client, public_origin)

    def test_client_forwarding_headers_are_stripped_and_relay_headers_added(self):
        lines = self.headers(extra=[
            ("X-Forwarded-Host", "evil.example"),
            ("X-Forwarded-Proto", "http"),
            ("X-Forwarded-For", "10.0.0.9"),
        ])
        text = "\r\n".join(lines)
        self.assertIn("Host: 127.0.0.1:8010", lines)
        self.assertIn("Origin: https://kunyu.yanwh.ggff.net", lines)
        self.assertEqual(
            [line for line in lines if line.lower().startswith("x-forwarded-host:")],
            ["X-Forwarded-Host: kunyu.yanwh.ggff.net"])
        self.assertEqual(
            [line for line in lines if line.lower().startswith("x-forwarded-proto:")],
            ["X-Forwarded-Proto: https"])
        self.assertNotIn("evil.example", text)
        self.assertNotIn("10.0.0.9", text)

    def test_public_origin_with_port_keeps_the_port(self):
        lines = self.headers(public_origin="https://meeting.example.org:8443")
        self.assertIn("X-Forwarded-Host: meeting.example.org:8443", lines)
        self.assertIn("X-Forwarded-Proto: https", lines)

    def test_no_configured_public_origin_adds_no_trusted_headers(self):
        # 未配置时不上受信头：应用侧保持原判据，公网舞台 WS 仍然 4403（fail closed）。
        lines = self.headers(public_origin="", extra=[("X-Forwarded-Host", "evil.example")])
        self.assertFalse([line for line in lines
                          if line.lower().startswith("x-forwarded-")])

    def test_invalid_public_origin_adds_no_trusted_headers(self):
        for origin in ("https://user:pass@host.example", "https://host.example/",
                       "https://host.example/kunyu", "ftp://host.example"):
            with self.subTest(origin=origin):
                lines = self.headers(public_origin=origin)
                self.assertFalse([line for line in lines
                                  if line.lower().startswith("x-forwarded-")])

    def test_handshake_still_ends_with_upgrade_and_blank_line(self):
        lines = self.headers()
        self.assertEqual(lines[-4:], ["Upgrade: websocket", "Connection: Upgrade", "", ""])
        self.assertEqual("\r\n".join(lines).count("Upgrade: websocket"), 1)


if __name__ == "__main__":
    unittest.main()
