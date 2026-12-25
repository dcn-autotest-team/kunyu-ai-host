"""#253：公网 relay 只放行分享页 GET/HEAD 与它实际引用的静态只读资产。

真实中继 + 假上游（只 import 标准库）验证：分享页/资产/minutes 是否无凭据
200 且原样转发（含 t= 查询串、不带 Authorization/X-Kunyu-User）、未命中或
非 GET/HEAD 是否 401、归一化变体能否借用放行、日志是否漏出 token，以及
白名单是否与 web/after-meeting.html 的实际 /assets 引用一致（防漂移）。
"""
import base64
import io
import socket
import threading
import unittest
from contextlib import redirect_stderr
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from deploy.relay.kunyu_path_proxy import Handler, ProxyConfig
from deploy.relay.kunyu_path_proxy import ThreadingHTTPServer as RelayHTTPServer
from deploy.relay.kunyu_path_proxy import _SHARE_ASSET_PATHS, is_public_share_path
from deploy.relay.kunyu_path_proxy import rewrite_text

USER = "kunyu"
PASSWORD = "relay-pass"
SHARE_TOKEN = "v1.c2VjcmV0LXRva2Vu.abcdefghijklmnopqrstuv"
DENIED = b"Kunyu: authentication required\n"

ROOT = Path(__file__).resolve().parents[1]


class _AssetRefParser(HTMLParser):
    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.refs = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if value and value.startswith(self.base):
                self.refs.append(value)


def asset_refs(body, base="/assets/"):
    parser = _AssetRefParser(base)
    parser.feed(body.decode("utf-8", "replace") if isinstance(body, bytes) else body)
    return parser.refs


class FakeUpstream(BaseHTTPRequestHandler):
    """回显请求行和两个可能被伪造的身份头，供断言“原样转发”。"""

    protocol_version = "HTTP/1.1"
    seen = []

    def _reply(self):
        type(self).seen.append((self.command, self.path,
                                self.headers.get("Authorization"),
                                self.headers.get("X-Kunyu-User")))
        if self.path == "/after-meeting.html":
            body = (ROOT / "web" / "after-meeting.html").read_bytes()
            content_type = "text/html; charset=utf-8"
        else:
            body = ("upstream %s %s\nauthorization: %s\nx-kunyu-user: %s\n" % (
                self.command, self.path,
                self.headers.get("Authorization") or "<none>",
                self.headers.get("X-Kunyu-User") or "<none>")).encode("utf-8")
            content_type = "text/plain; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_POST = _reply

    def log_message(self, fmt, *args):
        pass


class RelayShareWhitelistTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
        cls.upstream.daemon_threads = True
        threading.Thread(target=cls.upstream.serve_forever, daemon=True).start()
        config = ProxyConfig("/kunyu", ("127.0.0.1", cls.upstream.server_port),
                             ("127.0.0.1", 1), USER, PASSWORD, app_scheme="http")

        class Relay(Handler):
            pass
        Relay.config = config
        cls.relay = RelayHTTPServer(("127.0.0.1", 0), Relay)
        cls.relay.daemon_threads = True
        threading.Thread(target=cls.relay.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.relay.shutdown()
        cls.relay.server_close()
        cls.upstream.shutdown()
        cls.upstream.server_close()

    def setUp(self):
        FakeUpstream.seen.clear()

    def fetch(self, path, method="GET", auth=None, extra_headers=None):
        request = Request("http://127.0.0.1:%d%s" % (self.relay.server_port, path),
                          method=method)
        if auth is not None:
            request.add_header("Authorization", "Basic " + auth)
        for name, value in (extra_headers or {}).items():
            request.add_header(name, value)
        try:
            response = urlopen(request, timeout=10)
            try:
                return response.status, response.read(), response.headers
            finally:
                response.close()
        except HTTPError as exc:
            try:
                return exc.code, exc.read(), exc.headers
            finally:
                exc.close()

    def assert_denied(self, path, method="GET", extra_headers=None):
        before = len(FakeUpstream.seen)
        status, body, headers = self.fetch(path, method, extra_headers=extra_headers)
        self.assertEqual(status, 401, path)
        self.assertEqual(body, DENIED, path)
        self.assertEqual(headers.get("WWW-Authenticate"),
                         'Basic realm="kunyu-20261206"', path)
        self.assertEqual(len(FakeUpstream.seen), before, "%s 不应到达上游" % path)

    def raw_fetch(self, target):
        """Send the exact request line; urllib would collapse a leading //."""
        with socket.create_connection(("127.0.0.1", self.relay.server_port),
                                      timeout=10) as sock:
            sock.sendall(("GET %s HTTP/1.1\r\nHost: relay.test\r\n"
                          "Connection: close\r\n\r\n" % target).encode("latin-1"))
            data = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    return data
                data += chunk

    def test_after_meeting_page_is_anonymous_and_forwards_token(self):
        status, body, _ = self.fetch("/kunyu/after-meeting.html?t=" + SHARE_TOKEN)
        self.assertEqual(status, 200)
        self.assertIn(b"upstream GET /after-meeting.html?t=" + SHARE_TOKEN.encode(), body)
        self.assertIn(b"authorization: <none>", body)
        self.assertIn(b"x-kunyu-user: <none>", body)

    def test_public_minutes_paths_are_anonymous(self):
        for suffix in ("", "/recording", "/deck/1.jpg"):
            path = "/kunyu/api/public/minutes/" + SHARE_TOKEN + suffix
            with self.subTest(path=path):
                status, body, _ = self.fetch(path)
                self.assertEqual(status, 200)
                self.assertIn(b"upstream GET /api/public/minutes/" + SHARE_TOKEN.encode()
                              + suffix.encode(), body)

    def test_share_page_assets_are_anonymous(self):
        for ref in asset_refs((ROOT / "web" / "after-meeting.html").read_bytes()):
            path = "/kunyu" + ref
            with self.subTest(path=path):
                status, body, _ = self.fetch(path)
                self.assertEqual(status, 200)
                self.assertIn(b"upstream GET " + ref.encode(), body)

    def test_whole_share_page_and_all_its_assets_load(self):
        status, body, _ = self.fetch("/kunyu/after-meeting.html")
        self.assertEqual(status, 200)
        refs = asset_refs(body, base="/kunyu/assets/")
        self.assertTrue(refs)
        for ref in refs:
            with self.subTest(path=ref):
                status, asset_body, _ = self.fetch(ref)
                self.assertEqual(status, 200)
                self.assertIn(b"upstream GET /assets/", asset_body)
        self.assertEqual(set(refs), {"/kunyu" + ref for ref in asset_refs(
            (ROOT / "web" / "after-meeting.html").read_bytes())})

    def test_unlisted_assets_and_asset_apis_are_denied(self):
        for path in ("/kunyu/assets/host.html",
                     "/kunyu/assets/js/console-next.js",
                     "/kunyu/assets/api/host/status",
                     "/kunyu/assets/js/after-meeting.js/../host.html"):
            with self.subTest(path=path):
                self.assert_denied(path)

    def test_head_is_anonymous(self):
        for path in ("/kunyu/after-meeting.html?t=" + SHARE_TOKEN,
                     "/kunyu/api/public/minutes/" + SHARE_TOKEN):
            with self.subTest(path=path):
                status, body, _ = self.fetch(path, method="HEAD")
                self.assertEqual(status, 200)
                self.assertEqual(body, b"")
        self.assertEqual([entry[0] for entry in FakeUpstream.seen], ["HEAD", "HEAD"])

    def test_other_paths_still_require_basic_auth(self):
        for path in ("/kunyu/index.html", "/kunyu/manage.html",
                     "/kunyu/api/host/status"):
            with self.subTest(path=path):
                self.assert_denied(path)

    def test_post_to_whitelisted_path_is_denied(self):
        self.assert_denied("/kunyu/after-meeting.html", method="POST")

    def test_normalization_variants_are_denied(self):
        for path in ("/kunyu/after-meeting.html/../index.html",
                     "/kunyu/api/public/minutes/../../api/host/status",
                     "/kunyu//after-meeting.html",
                     "/kunyu/After-Meeting.html",
                     "/kunyu/api/public/minutes//" + SHARE_TOKEN,
                     "/kunyu/api/public/minutes/%2e%2e/%2e%2e/api/host/status",
                     "/kunyu//assets/theme.css",
                     "/kunyu/Assets/theme.css",
                     "/kunyu/assets/../host.html",
                     "/kunyu/assets/%2e%2e/host.html"):
            with self.subTest(path=path):
                self.assert_denied(path)

    def test_leading_double_slash_is_canonicalized_before_the_handler(self):
        # CPython's parse_request collapses a leading // (gh-87389, open
        # redirect guard) before the relay sees the path. The result is the
        # canonical share page, not a second resource: same 200 as above.
        # Double slashes after the prefix stay and are rejected (see the case
        # list); tokens cannot contain '/'.
        response = self.raw_fetch("//kunyu/after-meeting.html")
        self.assertTrue(response.startswith(b"HTTP/1.1 200"), response)
        self.assertEqual(FakeUpstream.seen[-1][:2], ("GET", "/after-meeting.html"))

    def test_websocket_upgrade_does_not_borrow_exemption(self):
        self.assert_denied("/kunyu/after-meeting.html",
                           extra_headers={"Upgrade": "websocket"})

    def test_authenticated_paths_still_work(self):
        auth = base64.b64encode(("%s:%s" % (USER, PASSWORD)).encode()).decode()
        status, body, _ = self.fetch("/kunyu/index.html", auth=auth)
        self.assertEqual(status, 200)
        self.assertIn(b"upstream GET /index.html", body)

    def test_meetings_page_requires_auth_and_is_forwarded(self):
        self.assert_denied("/kunyu/meetings.html")
        auth = base64.b64encode(("%s:%s" % (USER, PASSWORD)).encode()).decode()
        status, body, _ = self.fetch("/kunyu/meetings.html", auth=auth)
        self.assertEqual(status, 200)
        self.assertIn(b"upstream GET /meetings.html", body)

    def test_manage_page_still_authorized(self):
        auth = base64.b64encode(("%s:%s" % (USER, PASSWORD)).encode()).decode()
        status, body, _ = self.fetch("/kunyu/manage.html", auth=auth)
        self.assertEqual(status, 200)
        self.assertIn(b"upstream GET /manage.html", body)

    def test_access_log_does_not_contain_the_token(self):
        log = io.StringIO()
        with redirect_stderr(log):
            status, _, _ = self.fetch("/kunyu/after-meeting.html?t=" + SHARE_TOKEN)
            self.assertEqual(status, 200)
            status, _, _ = self.fetch("/kunyu/api/public/minutes/" + SHARE_TOKEN
                                      + "/recording")
            self.assertEqual(status, 200)
        text = log.getvalue()
        self.assertNotIn(SHARE_TOKEN, text)
        self.assertNotIn("t=", text)
        self.assertIn("/kunyu/after-meeting.html", text)
        self.assertIn("/kunyu/api/public/minutes/<token>/recording", text)


class ShareAssetManifestTests(unittest.TestCase):
    """白名单必须与 web/after-meeting.html 的实际 /assets 引用一致（防漂移）。"""

    def test_whitelist_matches_the_page_references(self):
        # 页面资源可带 ?v= 版本串（relay 按 urlsplit().path 匹配白名单）；
        # 这里比对路径本身，避免版本号变化把白名单校验误报成红。
        refs = {ref.split("?", 1)[0] for ref in
                asset_refs((ROOT / "web" / "after-meeting.html").read_bytes())}
        self.assertEqual(refs, set(_SHARE_ASSET_PATHS))
        for ref in refs:
            with self.subTest(ref=ref):
                self.assertTrue(is_public_share_path("/kunyu" + ref, "/kunyu"))

    def test_unlisted_assets_never_match(self):
        for path in ("/kunyu/assets/host.html",
                     "/kunyu/assets/js/console-next.js",
                     "/kunyu/assets/api/host/status",
                     "/kunyu/assets/../host.html",
                     "/kunyu/assets/%2e%2e/host.html",
                     "/kunyu//assets/theme.css",
                     "/kunyu/Assets/theme.css"):
            with self.subTest(path=path):
                self.assertFalse(is_public_share_path(path, "/kunyu"))


class PublicSharePathTests(unittest.TestCase):
    def test_matches_only_the_whitelisted_families(self):
        allowed = (
            "/kunyu/after-meeting.html",
            "/kunyu/assets/theme.css",
            "/kunyu/assets/js/after-meeting.js",
            "/kunyu/api/public/minutes/" + SHARE_TOKEN,
            "/kunyu/api/public/minutes/%s/recording" % SHARE_TOKEN,
            "/kunyu/api/public/minutes/%s/deck/1.jpg" % SHARE_TOKEN,
        )
        denied = (
            "",
            "/kunyu",
            "/kunyu/",
            "/kunyu/index.html",
            "/kunyu/manage.html",
            "/kunyu/api/host/status",
            "/kunyu/api/public/bgm",
            "/kunyu/api/public/minutes",
            "/kunyu/api/public/minutes/",
            "/kunyu//after-meeting.html",
            "/kunyu/after-meeting.html/",
            "/kunyu/after-meeting.html/x",
            "/kunyu/after-meeting.html/../index.html",
            "/kunyu/after-meeting.html\\x",
            "/kunyu/After-Meeting.html",
            "/kunyu/assets/host.html",
            "/kunyu/assets/js/console-next.js",
            "/kunyu/assets/api/host/status",
            "/kunyu/assets/../host.html",
            "/kunyu/assets/%2e%2e/host.html",
            "/kunyu//assets/theme.css",
            "/kunyu/Assets/theme.css",
            "/kunyu/api/public/minutes//" + SHARE_TOKEN,
            "/kunyu/api/public/minutes/../host/status",
            "/kunyu/api/public/minutes/../../api/host/status",
            "/kunyu/api/public/minutes/%s/../../api/host/status" % SHARE_TOKEN,
            "/kunyu/api/public/minutes/%s%%2Fdeck" % SHARE_TOKEN,
            "//kunyu/after-meeting.html",
            "/after-meeting.html",
        )
        for path in allowed:
            with self.subTest(path=path):
                self.assertTrue(is_public_share_path(path, "/kunyu"))
        for path in denied:
            with self.subTest(path=path):
                self.assertFalse(is_public_share_path(path, "/kunyu"))


class MeetingsPageRewriteTests(unittest.TestCase):
    """#406 relay 侧：meetings.html 补进改写表，根绝对链接不再漏前缀。"""

    def rewrite(self, body):
        return rewrite_text(body, "/kunyu", "text/html",
                            "https://relay.test/kunyu")

    def test_root_absolute_link_gets_one_prefix(self):
        self.assertEqual(self.rewrite(b'<a href="/meetings.html">'),
                         b'<a href="/kunyu/meetings.html">')

    def test_already_prefixed_link_is_not_doubled(self):
        page = b'<a href="/kunyu/meetings.html">'
        self.assertEqual(self.rewrite(page), page)

    def test_manage_page_has_no_unprefixed_meetings_link(self):
        out = self.rewrite((ROOT / "web" / "manage.html").read_bytes())
        self.assertNotIn(b'href="/meetings.html"', out)
        self.assertNotIn(b"/kunyu/kunyu/meetings.html", out)


if __name__ == "__main__":
    unittest.main()
