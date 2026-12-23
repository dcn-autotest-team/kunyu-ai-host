"""Regression tests for the temporary external path proxy's link rewriting.

The root director console is linked as ``/console.html`` from the stage and
host pages. When those pages are served under ``/kunyu/``, the proxy must
rewrite that link too, while leaving the separate event console at
``/event/console.html`` with a single prefix.

It also pins the relay's conditional-request semantics (#733): a 304 may only
come from validators the relay itself issued, and it never carries a body.
"""
import hashlib
import http.client
import importlib.util
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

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



LAST_MODIFIED = "Wed, 16 Dec 2026 04:51:09 GMT"
OLDER = "Tue, 15 Dec 2026 04:51:09 GMT"
HTML_PAGES = ("/index.html", "/console-next.html")


def _serve(handler_class):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_class)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _etag_for(body):
    return '"%s"' % hashlib.sha1(body).hexdigest()[:16]


class UpstreamApp(BaseHTTPRequestHandler):
    """Stand-in for aiohttp's static handler (server/routes.py:913).

    A matching If-None-Match/If-Modified-Since gets the 304 aiohttp sends:
    validators only, no Content-Type, no body. Paths in ``force_304`` answer
    304 to every request, which no correct origin does.
    """
    protocol_version = "HTTP/1.1"
    files = {}
    force_304 = set()

    def log_message(self, *args):
        pass

    @staticmethod
    def _validators(etag):
        # server/routes.py:918 gives static files this 5-minute cache.
        return [("ETag", etag), ("Last-Modified", LAST_MODIFIED),
                ("Cache-Control", "public, max-age=300")]

    def do_GET(self):
        path = urlsplit(self.path).path
        entry = self.files.get(path)
        if entry is None:
            self.send_response(404)
            if path == "/assets/js/error-cache.js":
                self.send_header("Cache-Control", "public, max-age=3600")
                self.send_header("ETag", '"err"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body, content_type = entry
        etag = _etag_for(body)
        if (path in self.force_304
                or self.headers.get("If-Modified-Since")
                or etag in [token.strip() for token
                            in self.headers.get("If-None-Match", "").split(",")]):
            self.send_response(304)
            for key, value in self._validators(etag):
                self.send_header(key, value)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        for key, value in self._validators(etag):
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_HEAD = do_GET


class KunyuPathProxyConditionalTests(unittest.TestCase):
    """#733：304 只能来自中继自己发出的校验器，且永远不带 body。"""

    JS = ROOT / "web" / "assets" / "js" / "caption-text.js"

    @classmethod
    def setUpClass(cls):
        cls.proxy = load_proxy()
        cls.js_bytes = cls.JS.read_bytes()
        files = {
            "/assets/js/caption-text.js": (cls.js_bytes, "application/javascript"),
            "/assets/js/forced.js": (b"forced", "application/javascript"),
        }
        for page in HTML_PAGES:
            files[page] = ((ROOT / "web" / page.lstrip("/")).read_bytes(), "text/html")
        UpstreamApp.files = files
        UpstreamApp.force_304 = {"/assets/js/forced.js"}
        cls.upstream, _ = _serve(UpstreamApp)

        class Relay(cls.proxy.Handler):
            def log_message(self, fmt, *args):
                pass

        Relay.config = cls.proxy.ProxyConfig(
            "/kunyu", ("127.0.0.1", cls.upstream.server_port), ("127.0.0.1", 1),
            "", "", "http", "http")
        cls.relay, _ = _serve(Relay)

    @classmethod
    def tearDownClass(cls):
        for server in (cls.relay, cls.upstream):
            server.shutdown()
            server.server_close()

    def setUp(self):
        self.proxy._TEXT_CACHE.clear()
        self.proxy._TEXT_CACHE_BYTES = 0

    def get(self, path, headers=None, method="GET"):
        request_headers = {"Host": "kunyu.yanwh.ggff.net"}
        request_headers.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.relay.server_port, timeout=15)
        try:
            conn.request(method, "/kunyu" + path, headers=request_headers)
            response = conn.getresponse()
            return (response.status,
                    {key.lower(): value for key, value in response.getheaders()},
                    response.read())
        finally:
            conn.close()

    def test_unconditional_js_is_200_with_the_whole_file(self):
        status, headers, body = self.get("/assets/js/caption-text.js")
        self.assertEqual(status, 200)
        self.assertEqual(len(body), os.path.getsize(self.JS))
        self.assertIn("no-cache", headers["cache-control"])
        self.assertTrue(headers["etag"])

    def test_matching_relay_etag_is_a_bodyless_304(self):
        _, etagged, _ = self.get("/assets/js/caption-text.js")
        status, headers, body = self.get(
            "/assets/js/caption-text.js", {"If-None-Match": etagged["etag"]})
        self.assertEqual(status, 304)
        self.assertEqual(body, b"")
        self.assertNotIn("content-length", headers)
        self.assertEqual(headers["etag"], etagged["etag"])
        self.assertIn("no-cache", headers["cache-control"])
        self.assertEqual(headers["vary"], "Accept-Encoding")

    def test_a_foreign_validator_never_becomes_a_304(self):
        # The app's own ETag/Last-Modified must not validate a rewritten body:
        # forwarding them used to return 304 with 0 bytes (#733).
        status, _, body = self.get("/assets/js/caption-text.js", {
            "If-None-Match": _etag_for(self.js_bytes),
            "If-Modified-Since": LAST_MODIFIED,
        })
        self.assertEqual(status, 200)
        self.assertEqual(len(body), os.path.getsize(self.JS))

    def test_if_modified_since_uses_the_files_last_modified(self):
        _, headers, _ = self.get("/assets/js/caption-text.js")
        self.assertEqual(headers["last-modified"], LAST_MODIFIED)
        status, not_modified, body = self.get(
            "/assets/js/caption-text.js", {"If-Modified-Since": LAST_MODIFIED})
        self.assertEqual(status, 304)
        self.assertEqual(body, b"")
        self.assertTrue(not_modified["etag"])
        self.assertIn("no-cache", not_modified["cache-control"])
        status, _, body = self.get(
            "/assets/js/caption-text.js", {"If-Modified-Since": OLDER})
        self.assertEqual(status, 200)
        self.assertEqual(len(body), os.path.getsize(self.JS))

    def test_versioned_js_is_immutable(self):
        path = "/assets/js/caption-text.js?v=20261216-xiaotai-1"
        status, headers, body = self.get(path)
        self.assertEqual(status, 200)
        self.assertEqual(len(body), os.path.getsize(self.JS))
        self.assertEqual(headers["cache-control"], "public, max-age=31536000, immutable")
        status, not_modified, body = self.get(path, {"If-None-Match": headers["etag"]})
        self.assertEqual(status, 304)
        self.assertEqual(body, b"")
        self.assertEqual(not_modified["cache-control"], headers["cache-control"])

    def test_html_pages_are_always_revalidated(self):
        for page in HTML_PAGES:
            with self.subTest(page=page):
                status, headers, body = self.get(page)
                self.assertEqual(status, 200)
                self.assertTrue(body)
                self.assertEqual(headers["cache-control"], "no-cache, must-revalidate")

    def test_an_upstream_304_is_never_forwarded(self):
        status, _, _ = self.get("/assets/js/forced.js")
        self.assertEqual(status, 502)

    def test_a_304_does_not_leave_an_empty_body_behind(self):
        _, headers, _ = self.get("/assets/js/caption-text.js")
        self.get("/assets/js/caption-text.js", {"If-None-Match": headers["etag"]})
        status, _, body = self.get("/assets/js/caption-text.js")
        self.assertEqual(status, 200)
        self.assertEqual(len(body), os.path.getsize(self.JS))

    def test_error_responses_are_not_cached(self):
        status, headers, _ = self.get("/assets/js/missing.js?v=1")
        self.assertEqual(status, 404)
        self.assertEqual(headers.get("cache-control"), "no-store")
        status, headers, _ = self.get("/assets/js/missing.js")
        self.assertEqual(status, 404)
        self.assertEqual(headers.get("cache-control"), "no-store")
        status, headers, _ = self.get("/assets/js/error-cache.js")
        self.assertEqual(status, 404)
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertNotIn("etag", headers)


class KunyuPathProxyConditionalHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proxy = load_proxy()

    def test_etags_compare_weakly_and_in_lists(self):
        check = self.proxy.is_not_modified
        self.assertTrue(check('W/"a"', "", '"a"', ""))
        self.assertTrue(check('"a", W/"b"', "", '"b"', ""))
        self.assertTrue(check("*", "", '"a"', ""))
        self.assertFalse(check('"b"', LAST_MODIFIED, '"a"', LAST_MODIFIED))
        self.assertFalse(check('""', "", "", ""))

    def test_if_none_match_wins_over_if_modified_since(self):
        check = self.proxy.is_not_modified
        self.assertFalse(check('"other"', LAST_MODIFIED, '"a"', LAST_MODIFIED))
        self.assertTrue(check("", LAST_MODIFIED, '"a"', LAST_MODIFIED))
        self.assertFalse(check("", OLDER, '"a"', LAST_MODIFIED))
        self.assertFalse(check("", "not a date", '"a"', LAST_MODIFIED))
        self.assertFalse(check("", LAST_MODIFIED, "", ""))

    def test_versioned_query_and_text_cache_policy(self):
        proxy = self.proxy
        self.assertTrue(proxy.is_versioned_query("v=20261216-xiaotai-1"))
        self.assertTrue(proxy.is_versioned_query("notice_paging=1&v=2026"))
        self.assertFalse(proxy.is_versioned_query(""))
        self.assertFalse(proxy.is_versioned_query("v="))
        self.assertEqual(proxy.text_cache_control("application/javascript", "v=1"),
                         proxy.CACHE_IMMUTABLE)
        self.assertEqual(proxy.text_cache_control("application/javascript", ""),
                         proxy.CACHE_REVALIDATE)
        self.assertEqual(proxy.text_cache_control("text/css", "x=1"), proxy.CACHE_REVALIDATE)
        self.assertEqual(proxy.text_cache_control("text/html", "v=1"), proxy.CACHE_REVALIDATE)
        self.assertEqual(proxy.text_cache_control(
            "application/javascript", "v=1", 404), "no-store")
        self.assertEqual(proxy.text_cache_control(
            "text/html", "", 500), "no-store")
        self.assertEqual(proxy.stream_cache_control(
            [], False, "/assets/js/missing.js?v=1", 404), "no-store")
        self.assertEqual(proxy.stream_cache_control(
            [("Cache-Control", "public, max-age=3600")],
            False, "/assets/js/missing.js", 404), "no-store")
        self.assertEqual(proxy.stream_cache_control(
            [], False, "/assets/js/app.js", 200),
            "public, max-age=%d" % proxy.STATIC_CACHE_MAX_AGE)

if __name__ == "__main__":
    unittest.main()
