#!/usr/bin/env python3
"""Auxiliary path-isolating reverse proxy for temporary external access.

Not part of the product runtime. Use only with explicit authorization and
Basic Auth; stop it and remove the relay route after the test.

Example:
  KUNYU_PROXY_PASSWORD='...' python3 deploy/relay/kunyu_path_proxy.py \
    --listen 127.0.0.1:18081 --prefix /kunyu \
    --app 127.0.0.1:8010 --tts 127.0.0.1:8002 \
    --user kunyu

The password is read from KUNYU_PROXY_PASSWORD when --password is omitted,
so it does not appear in the process list. Prefer HTTPS at the relay.

Routes:
  /kunyu/...        -> app 127.0.0.1:8010 (prefix stripped, text paths rewritten)
  /kunyu/_tts/...   -> tts 127.0.0.1:8002 (prefix stripped)

It also injects <meta name="kunyu-tts-base"> and <meta name="kunyu-base-path">
so web/manage.html can use a same-origin TTS entry and the correct capture base
without hardcoding the deployment prefix in the app.

Performance notes (2026-12-06, external access was ~250ms slower per page):
  - Rewriting is two single-pass regex substitutions (origins, then path
    tokens) instead of one full-body scan per token. manage.html rewrite went
    from ~254ms to ~15ms with byte-for-byte equivalent output.
  - Rewritten text is gzipped here, before the SSH/frp tunnel, instead of only
    at the Apache hop: ~5x fewer bytes on the 150 -> relay link.
  - Rewritten text responses are cached (keyed by upstream validator + client
    encoding) and served with a weak ETag. Conditional requests are answered
    here, never by the app: text validators belong to the rewritten body.
  - Large/binary and TTS audio responses stream through instead of being
    buffered; upstream HTTP(S) connections are reused per thread.
"""
import argparse
import base64
import datetime
import email.utils
import gzip
import hashlib
import json
import os
import hmac
import http.client
import re
import select
import socket
import ssl
import sys
import threading
import time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, urlunsplit

# Absolute URL prefixes used by web/manage.html and the rest of the static app.
TEXT_TYPES = (
    "text/html",
    "text/css",
    "application/javascript",
    "text/javascript",
    "application/x-javascript",
    "image/svg+xml",
)

# Static binary trees that may get a short browser cache. They are served by
# the app with ETag/Last-Modified, so revalidation still works after expiry.
STATIC_CACHE_PREFIXES = ("/assets/", "/vendor/")
STATIC_CACHE_MAX_AGE = 300

# Conditional requests (#733): text bodies are rewritten and their validators
# replaced here, so a browser's validator must never reach the app -- the app
# would answer 304 for a representation the browser never received, and a
# cacheable, bodyless "not modified" would be handed back. The relay answers
# If-None-Match/If-Modified-Since itself, against validators it issued.
CONDITIONAL_REQUEST_HEADERS = frozenset({"if-none-match", "if-modified-since"})
CACHE_REVALIDATE = "no-cache, must-revalidate"
CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
# ``?v=`` marks the asset version, so that exact URL never changes again.
_VERSION_PARAMS = frozenset({"v", "ver", "version"})

TEXT_CACHE_LIMIT = 64
TEXT_CACHE_MAX_BYTES = 64 * 1024 * 1024
GZIP_MIN_BYTES = 1024
GZIP_LEVEL = 6

ORIGIN_RE = re.compile(
    rb"https?://(?:127\.0\.0\.1|localhost|192\.168\.41\.150|218\.23\.116\.223):8010"
)

# Paths that web/*.html and web/*.js use root-relative. One alternation is
# enough; "already prefixed" is guarded by the lookbehinds. Order inside the
# group does not change the output because every token gets the same prefix
# and overlapping tokens (e.g. /human vs /humanaudio) merely split the literal.
_PATH_TOKENS = (
    b"/humanaudio",
    b"/human",
    b"/interrupt_talk",
    b"/is_speaking",
    b"/set_audiotype",
    b"/v1/audio/transcriptions",
    b"/assets/",
    b"/vendor/",
    b"/api/",
    b"/host.html",
    b"/docs.html",
    b"/virtualcam.html",
    b"/voice_ab.html",
    b"/index-en.html",
    b"/avatar-en.html",
    b"/avatars-en.html",
    b"/admin-en.html",
    b"/baseline/",
    b"/VERSION",
    b"/index.html",
    b"/manage.html",
    b"/avatar.html",
    b"/avatars.html",
    b"/admin.html",
    b"/minutes.html",
    b"/meetings.html",
    b"/data/",
    b"/favicon",
    b"/logo.png",
    b"/offer",
    b"/record",
)

# Every insertion is immediately before a slash. A literal first byte allows
# the regex engine to skip ordinary page text instead of testing each byte.
_PATH_RE = re.compile(
    rb"/(?:(?<!\./)(?<!kunyu/)(?:"
    + b"|".join(re.escape(token[1:]) for token in _PATH_TOKENS)
    # Bare console.html intentionally keeps its historical unescaped dot.
    + rb"|(?<!event/)console.html|(?<!api/)(?:event/|tts/))"
    # Only complete quoted new page names, as in the existing navigation rules.
    + rb"""|(?<=["'`]/)(?:console-next|console-legacy|meeting-agenda|kickoff|history)\.html(?=[?#"'`])"""
    # href="/", src="/" and action="/" insert before this slash as well.
    + rb'|(?=")(?:(?<=href="/)|(?<=src="/)|(?<=action="/)))'
)

_HEAD_RE = re.compile(rb"<head[^>]*>", re.I)
_META_MARKER = b'<meta name="kunyu-tts-base"'
_TURN_MARKER = b'window.KUNYU_ICE_SERVERS='


def build_ice_script(raw):
    """Turn a JSON ICE-server list into a safe inline script for the pages.

    The external entry only proxies HTTP/WS.  WebRTC media needs a relay that
    the browser can reach and that can reach 150; the TURN server on 141.87
    fulfils both.  The script is injected only into pages served under
    ``/kunyu/``, so direct LAN access keeps its host-candidate-only path.
    """
    if not raw:
        return b""
    try:
        servers = json.loads(raw)
    except ValueError as exc:
        raise ValueError("KUNYU_TURN_ICE_JSON is not valid JSON: %s" % exc)
    if not isinstance(servers, list) or not servers:
        raise ValueError("KUNYU_TURN_ICE_JSON must be a non-empty JSON array")
    for item in servers:
        if not isinstance(item, dict):
            raise ValueError("each ICE server must be a JSON object")
        urls = item.get("urls")
        if isinstance(urls, str):
            valid_urls = bool(urls.strip())
        elif isinstance(urls, list):
            valid_urls = bool(urls) and all(
                isinstance(url, str) and url.strip() for url in urls
            )
        else:
            valid_urls = False
        if not valid_urls:
            raise ValueError("each ICE server needs a non-empty urls string or list")
        for key in ("username", "credential"):
            value = item.get(key)
            if value is not None and not isinstance(value, str):
                raise ValueError("ICE server %s must be a string" % key)
    # JSON already escapes quotes; replacing "</" prevents a value from
    # closing the inline <script> element.
    text = json.dumps(servers, ensure_ascii=False, separators=(",", ":"))
    text = text.replace("</", "<\\/")
    return (b'<script>window.KUNYU_ICE_SERVERS=' + text.encode("utf-8")
            + b';</script>')

_TLS_CONTEXT = ssl._create_unverified_context()
_THREAD_STATE = threading.local()

# (upstream_path, public_base, gzip) -> entry dict
_TEXT_CACHE = OrderedDict()
_TEXT_CACHE_BYTES = 0
_TEXT_CACHE_LOCK = threading.Lock()


def _cache_get(key):
    with _TEXT_CACHE_LOCK:
        entry = _TEXT_CACHE.get(key)
        if entry is not None:
            _TEXT_CACHE.move_to_end(key)
        return entry


def _cache_put(key, entry):
    global _TEXT_CACHE_BYTES
    with _TEXT_CACHE_LOCK:
        old = _TEXT_CACHE.pop(key, None)
        if old is not None:
            _TEXT_CACHE_BYTES -= len(old["body"])
        _TEXT_CACHE[key] = entry
        _TEXT_CACHE_BYTES += len(entry["body"])
        while len(_TEXT_CACHE) > TEXT_CACHE_LIMIT or _TEXT_CACHE_BYTES > TEXT_CACHE_MAX_BYTES:
            _, evicted = _TEXT_CACHE.popitem(last=False)
            _TEXT_CACHE_BYTES -= len(evicted["body"])


def _upstream_connection(scheme, host, port):
    """Thread-local keep-alive upstream connection (one per host/port/scheme)."""
    conns = getattr(_THREAD_STATE, "conns", None)
    if conns is None:
        conns = {}
        _THREAD_STATE.conns = conns
    key = (scheme, host, port)
    conn = conns.get(key)
    if conn is not None and conn.sock is not None:
        return conn
    if scheme == "https":
        conn = http.client.HTTPSConnection(host, port, timeout=120, context=_TLS_CONTEXT)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=120)
    conns[key] = conn
    return conn


def _drop_upstream_connection(scheme, host, port):
    conns = getattr(_THREAD_STATE, "conns", None) or {}
    conn = conns.pop((scheme, host, port), None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def _header_lookup(headers, name):
    for key, value in headers:
        if key.lower() == name:
            return value
    return ""


def _http_date(value):
    """HTTP-date -> epoch seconds; None when absent or unparseable."""
    if not value:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.timestamp()


def _opaque_etag(tag):
    tag = tag.strip()
    return tag[2:].strip() if tag.startswith("W/") else tag


def is_not_modified(if_none_match, if_modified_since, etag, last_modified):
    """RFC 7232 GET/HEAD result for one representation.

    If-None-Match wins over If-Modified-Since; tags compare *weakly* because
    rewritten text only carries weak validators. Last-Modified has one-second
    resolution, so a copy at or after it counts as current.
    """
    if if_none_match:
        if not etag:
            return False
        for candidate in if_none_match.split(","):
            candidate = candidate.strip()
            if candidate and (candidate == "*"
                              or _opaque_etag(candidate) == _opaque_etag(etag)):
                return True
        return False
    since = _http_date(if_modified_since)
    modified = _http_date(last_modified)
    return since is not None and modified is not None and since >= modified


def is_versioned_query(query):
    for part in query.split("&"):
        name, sep, value = part.partition("=")
        if sep and value and name.strip().lower() in _VERSION_PARAMS:
            return True
    return False


def text_cache_control(content_type, query, status=200):
    """Versioned JS/CSS may stay in the browser cache; the rest revalidates.

    Only successful representations are cacheable. A transient 404/500 for a
    versioned asset must never become an immutable response held for a year.
    """
    if int(status or 0) >= 400:
        return "no-store"
    if "javascript" in content_type or "text/css" in content_type:
        return CACHE_IMMUTABLE if is_versioned_query(query) else CACHE_REVALIDATE
    return CACHE_REVALIDATE


def stream_cache_control(resp_headers, is_tts, upstream_path, status=200):
    """Pass-through cache policy: the app's own, or a short static one."""
    if int(status or 0) >= 400:
        return "no-store"
    value = _header_lookup(resp_headers, "cache-control")
    if not value and not is_tts and upstream_path.startswith(STATIC_CACHE_PREFIXES):
        return "public, max-age=%d" % STATIC_CACHE_MAX_AGE
    return value


# WS 握手转发给上游时丢弃的逐跳/客户端头。X-Forwarded-* 必须由中继自己写：
# 客户端自带的值既不能透传，也不能拿来推导公网 origin（#358）。
_WS_DROPPED_REQUEST_HEADERS = frozenset({
    "host", "authorization", "connection", "upgrade", "content-length",
    "x-kunyu-voice-proof", "sec-websocket-extensions",
    "x-forwarded-host", "x-forwarded-proto", "x-forwarded-for",
})


def public_forward_headers(public_origin):
    """中继写给上游的受信转发头；来源只能是 ProxyConfig 的公网 origin。

    未配置或格式不合法时返回空：应用侧保持原判据（公网舞台 WS 仍被 4403
    拒绝），不会因为中继配置缺失而放宽。
    """
    if not public_origin:
        return []
    parsed = urlsplit(public_origin)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.path or parsed.query or parsed.fragment
            or public_origin != "%s://%s" % (parsed.scheme, parsed.netloc)):
        return []
    return [("X-Forwarded-Host", parsed.netloc),
            ("X-Forwarded-Proto", parsed.scheme)]


def websocket_handshake_headers(upstream_path, upstream_host_header, client_headers,
                                public_origin):
    """上游 WS 握手头：剥离客户端 Host/X-Forwarded-*，再写中继自己的。"""
    lines = ["GET %s HTTP/1.1" % upstream_path, "Host: %s" % upstream_host_header]
    for key, value in client_headers:
        if key.lower() in _WS_DROPPED_REQUEST_HEADERS:
            continue
        lines.append("%s: %s" % (key, value))
    for name, value in public_forward_headers(public_origin):
        lines.append("%s: %s" % (name, value))
    lines.extend(["Upgrade: websocket", "Connection: Upgrade", "", ""])
    return lines


# 公网分享只读路径：中继唯一允许跳过 Basic Auth 的 GET/HEAD 请求（#253）。
# token 仍由应用验签；静态资产表由 tests/test_relay_share_whitelist.py 解析
# web/after-meeting.html 的实际 /assets 引用逐条比对，页面新增资源而这里没
# 跟上时用例直接红。
_SHARE_API_SEGMENTS = ("api", "public", "minutes")
_SHARE_ASSET_PATHS = frozenset({
    "/assets/favicon.svg",
    "/assets/favicon-32.png",
    "/assets/favicon-16.png",
    "/assets/apple-touch-icon.png",
    "/assets/theme.js",
    "/assets/theme.css",
    "/assets/minutes-doc.css",
    "/assets/after-meeting.css",
    "/assets/minutes-doc.js",
    "/assets/js/after-meeting.js",
})


def is_public_share_path(path, prefix):
    """仅匹配 ``<prefix>/after-meeting.html``、其实际引用的静态资产，以及
    ``<prefix>/api/public/minutes/<token>[/...]``。

    调用方负责限定 GET/HEAD。点段、空段（``//``）、百分号编码和反斜杠一律
    不命中，避免 ``..``/``%2e``/大小写变体借用放行；其余路径仍走 Basic Auth。
    """
    if not path or "%" in path or "\\" in path:
        return False
    if not path.startswith(prefix + "/"):
        return False
    rest = path[len(prefix) + 1:]
    segments = rest.split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        return False
    if rest == "after-meeting.html":
        return True
    if "/" + rest in _SHARE_ASSET_PATHS:
        return True
    return len(segments) >= 4 and tuple(segments[:3]) == _SHARE_API_SEGMENTS


def rewrite_origins(body, public_base):
    return ORIGIN_RE.sub(public_base.encode(), body)


def rewrite_text(body, prefix, content_type, public_base, ice_script=b""):
    prefix_b = prefix.encode()
    body = rewrite_origins(body, public_base)
    if "text/html" in content_type and _META_MARKER not in body:
        body = _HEAD_RE.sub(
            lambda m: m.group(0)
            + b'\n<meta name="kunyu-base-path" content="' + prefix_b + b'">'
            + b'\n<meta name="kunyu-tts-base" content="' + prefix_b + b'/_tts">',
            body, count=1,
        )
    # Rewrite application paths, never opaque ICE credentials: e.g. a valid
    # "/api/" in a TURN password used to become "/kunyu/api/" and fail auth.
    body = _PATH_RE.sub(lambda m: prefix_b + m.group(0), body)
    if "text/html" in content_type and ice_script and _TURN_MARKER not in body:
        body = _HEAD_RE.sub(
            lambda m: m.group(0) + b"\n" + ice_script,
            body, count=1,
        )

    return body


class ProxyConfig:
    def __init__(self, prefix, app, tts, user, password, app_scheme="https", tts_scheme="http",
                 ice_script=b"", deck_public_origin=""):
        self.prefix = "/" + prefix.strip("/")
        self.app = app
        self.tts = tts
        self.user = user
        self.password = password
        self.app_scheme = app_scheme
        self.tts_scheme = tts_scheme
        self.ice_script = ice_script
        # For an outer TLS proxy which replaces Host. Never infer a trusted
        # upload origin from a client-supplied X-Forwarded-* header.
        self.deck_public_origin = deck_public_origin.rstrip("/")
        if self.deck_public_origin:
            parsed = urlsplit(self.deck_public_origin)
            if (parsed.scheme not in ("http", "https") or not parsed.hostname or
                    parsed.username is not None or parsed.password is not None or
                    parsed.path or parsed.query or parsed.fragment or
                    self.deck_public_origin != f"{parsed.scheme}://{parsed.netloc}"):
                raise ValueError("KUNYU_DECK_PUBLIC_ORIGIN must be one http(s) origin")
        # Optional, independent grant for this relay's ONE dedicated operator.
        # Never assign it to a shared viewer login. The signing key stays on the host.
        relay_key = os.environ.get("KUNYU_HOME_CHAT_RELAY_KEY", "")
        operator = os.environ.get("KUNYU_HOME_CHAT_RELAY_OPERATOR", "")
        self.voice_key = None
        if operator:
            if (not re.fullmatch(r"[a-f0-9]{64}", relay_key) or not password or
                    operator != user or app[0] not in ("127.0.0.1", "::1") or
                    not self.deck_public_origin.startswith("https://")):
                # A bad optional voice config must not take the meeting relay down.
                sys.stderr.write("kunyu: voice relay disabled; check operator and deployment settings\n")
            else:
                self.voice_key = bytes.fromhex(relay_key)
        # Do not use /tts: the app itself has legacy /tts/index.html pages.
        self.tts_prefix = self.prefix + "/_tts"


def parse_hostport(value):
    host, _, port = value.rpartition(":")
    if not host:
        raise argparse.ArgumentTypeError("expected host:port")
    return host, int(port)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "KunyuPathProxy/1.1"
    config = None

    def log_message(self, fmt, *args):
        # Keep a short access log: no Authorization header, no query tokens, and
        # no share token even though the bearer credential travels in the path.
        path = urlsplit(self.path).path
        share_api = self.config.prefix + "/api/public/minutes/"
        if path.startswith(share_api):
            token, sep, tail = path[len(share_api):].partition("/")
            path = share_api + ("<token>" + sep + tail if token else "")
        sys.stderr.write("[%s] %s %s\n" % (time.strftime("%H:%M:%S"), self.command, path))

    def _authorized(self):
        cfg = self.config
        if not cfg.user and not cfg.password:
            return True
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            raw = base64.b64decode(header[6:]).decode("utf-8")
        except Exception:
            return False
        user, _, password = raw.partition(":")
        # Tolerate credentials copied verbatim from /tmp/kunyu_proxy_creds
        # ("user=kunyu" / "password=<secret>") and copy-paste whitespace.
        # All accepted forms contain the same secret; no extra credential is
        # introduced. Remove this shim when the temporary tunnel is cleaned up.
        user_norm = user.strip()
        pw_norm = password.strip()
        user_ok = hmac.compare_digest(user_norm, cfg.user) or hmac.compare_digest(
            user_norm, "user=" + cfg.user
        )
        pw_ok = hmac.compare_digest(pw_norm, cfg.password) or hmac.compare_digest(
            pw_norm, "password=" + cfg.password
        )
        ok = user_ok and pw_ok
        if not ok:
            # Diagnose Basic Auth failures without recording the password value.
            sys.stderr.write("[%s] auth-failed user=%r pw_len=%d\n"
                             % (time.strftime("%H:%M:%S"), user, len(password)))
        return ok

    def _voice_proof(self, upstream_path, body):
        cfg = self.config
        # _proxy already authenticated this request. Fail closed on ambiguous
        # origins/headers, and never mint proofs for any other app/TTS route.
        if (not cfg.voice_key or (self.command, upstream_path) not in (
                ("GET", "/api/home-chat/access"), ("POST", "/api/home-chat/turn")) or
                self.headers.get_all("X-Kunyu-Voice-Chat", []) != ["1"] or
                self.headers.get_all("Sec-Fetch-Site", []) != ["same-origin"]):
            return None
        origins = self.headers.get_all("Origin", [])
        if origins != [cfg.deck_public_origin] and not (not origins and self.command == "GET"):
            return None
        stamp = str(time.time_ns())
        nonce = os.urandom(16).hex()
        payload = "\n".join(("kunyu-home-voice-v1", self.command, upstream_path, stamp, nonce,
                              hashlib.sha256(body).hexdigest())).encode("ascii")
        mac = hmac.digest(cfg.voice_key, payload, "sha256").hex()
        return ".".join((stamp, nonce, mac))

    def _unauthorized(self):
        body = b"Kunyu: authentication required\n"
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="kunyu-20261206"')
        # Authentication precedes body consumption. A subsequent authenticated
        # retry must not inherit unread request bytes on this HTTP connection.
        if self.headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in self.headers:
            self.close_connection = True
            self.send_header("Connection", "close")
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if not length:
            return b""
        try:
            return self.rfile.read(int(length))
        except Exception:
            return b""

    def _upstream_for(self, path):
        cfg = self.config
        if path == cfg.prefix or path.startswith(cfg.prefix + "/"):
            rest = path[len(cfg.prefix):] or "/"
            if rest == cfg.tts_prefix[len(cfg.prefix):] or rest.startswith(cfg.tts_prefix[len(cfg.prefix):] + "/"):
                tts_rest = rest[len(cfg.tts_prefix) - len(cfg.prefix):] or "/"
                return cfg.tts, tts_rest, True
            return cfg.app, rest, False
        return None, None, False

    def _proxy_websocket(self, upstream, upstream_path):
        """Raw WebSocket tunnel: Apache terminates TLS; upstream app uses TLS."""
        cfg = self.config
        host, port = upstream
        scheme = cfg.tts_scheme if upstream == cfg.tts else cfg.app_scheme
        lines = websocket_handshake_headers(
            upstream_path, "%s:%d" % (host, port), self.headers.items(),
            cfg.deck_public_origin)
        request_bytes = "\r\n".join(lines).encode("latin-1", "replace")

        raw = None
        upgraded = False
        try:
            raw = socket.create_connection((host, port), timeout=30)
            if scheme == "https":
                raw = _TLS_CONTEXT.wrap_socket(raw, server_hostname=host)
            raw.settimeout(30)
            raw.sendall(request_bytes)
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = raw.recv(4096)
                if not chunk:
                    break
                head += chunk
            if b"\r\n\r\n" not in head:
                raise RuntimeError("upstream closed during websocket handshake")
            header_bytes, extra = head.split(b"\r\n\r\n", 1)
            status_line = header_bytes.split(b"\r\n", 1)[0].decode("latin-1", "replace")
            if " 101 " not in status_line + " ":
                raise RuntimeError("upstream websocket status: %s" % status_line)
            self.connection.sendall(header_bytes + b"\r\n\r\n" + extra)
            upgraded = True
            raw.settimeout(None)
            self.connection.settimeout(None)
            sockets = [self.connection, raw]
            while True:
                readable, _, _ = select.select(sockets, [], [], 300)
                if not readable:
                    break
                for source in readable:
                    data = source.recv(65536)
                    if not data:
                        return
                    target = raw if source == self.connection else self.connection
                    target.sendall(data)
        except Exception as exc:
            self.log_error("websocket upstream error: %s", exc)
            if not upgraded:
                try:
                    body = b"websocket upstream unavailable\n"
                    self.send_response(502)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    if self.command != "HEAD":
                        self.wfile.write(body)
                except Exception:
                    pass
        finally:
            if raw is not None:
                try:
                    raw.close()
                except Exception:
                    pass
            self.close_connection = True

    def _rewrite_location(self, value, prefix):
        loc = urlsplit(value)
        if loc.scheme or loc.netloc:
            # Absolute redirect: make it relative to the current public origin.
            # Never include userinfo/credentials in the Location header.
            new_path = prefix + (loc.path or "/")
            return urlunsplit(("", "", new_path, loc.query, loc.fragment))
        if value.startswith("/") and not value.startswith(prefix):
            return prefix + value
        if not value.startswith("/"):
            return prefix + "/" + value
        return value

    def _send_buffered(self, status, reason, resp_headers, body, is_tts, no_store):
        cfg = self.config
        self.send_response(status, reason)
        for key, value in resp_headers:
            lower = key.lower()
            if lower in ("content-length", "connection", "transfer-encoding", "content-encoding"):
                continue
            if no_store and lower in ("cache-control", "expires", "etag", "last-modified"):
                continue
            if lower == "location":
                prefix = cfg.tts_prefix if is_tts else cfg.prefix
                value = self._rewrite_location(value, prefix)
            if lower == "set-cookie" and "Path=/" in value and not is_tts:
                value = value.replace("Path=/;", "Path=" + cfg.prefix + "/;").replace(
                    "Path=/,", "Path=" + cfg.prefix + "/,"
                )
            self.send_header(key, value)
        if no_store:
            self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_304(self, etag, cache_control, vary="", content_encoding=""):
        # Self-terminating: no body, and no Content-Length invented for one.
        self.send_response(304)
        if etag:
            self.send_header("ETag", etag)
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        if vary:
            self.send_header("Vary", vary)
        if content_encoding:
            self.send_header("Content-Encoding", content_encoding)
        self.end_headers()

    def _send_stream(self, resp, resp_headers, is_tts, upstream_path):
        cfg = self.config
        status, reason = resp.status, resp.reason
        error = int(status or 0) >= 400
        length = _header_lookup(resp_headers, "content-length")
        has_cache_control = (not error
                             and bool(_header_lookup(resp_headers, "cache-control")))
        self.send_response(status, reason)
        for key, value in resp_headers:
            lower = key.lower()
            if lower in ("content-length", "connection", "transfer-encoding", "content-encoding"):
                continue
            if error and lower in ("cache-control", "expires", "etag", "last-modified"):
                continue
            if lower == "location":
                prefix = cfg.tts_prefix if is_tts else cfg.prefix
                value = self._rewrite_location(value, prefix)
            if lower == "set-cookie" and "Path=/" in value and not is_tts:
                value = value.replace("Path=/;", "Path=" + cfg.prefix + "/;").replace(
                    "Path=/,", "Path=" + cfg.prefix + "/,"
                )
            self.send_header(key, value)
        if error:
            self.send_header("Cache-Control", "no-store")
        elif not has_cache_control:
            value = stream_cache_control(resp_headers, is_tts, upstream_path, status)
            if value:
                self.send_header("Cache-Control", value)
        if length:
            self.send_header("Content-Length", length)
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command == "HEAD" or status == 304:
            return
        # http.client.read(n) combines small HTTP chunks until n bytes or EOF.
        # Forward chat text and follow-up audio packets as soon as they arrive.
        streaming_turn = (not is_tts and self.command == "POST" and
                          upstream_path in ("/api/home-chat/turn", "/api/tts/preview") and
                          _header_lookup(resp_headers, "content-type").split(";")[0].strip().lower()
                          == "text/event-stream")
        try:
            while True:
                chunk = resp.read1(65536) if streaming_turn else resp.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                if streaming_turn:
                    self.wfile.flush()
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            _drop_upstream_connection(
                cfg.tts_scheme if is_tts else cfg.app_scheme,
                *(cfg.tts if is_tts else cfg.app)
            )
        except Exception as exc:
            self.close_connection = True
            _drop_upstream_connection(
                cfg.tts_scheme if is_tts else cfg.app_scheme,
                *(cfg.tts if is_tts else cfg.app)
            )
            self.log_error("upstream stream error: %s", exc)

    def _proxy(self):
        cfg = self.config
        split = urlsplit(self.path)
        path = split.path
        upgrade = self.headers.get("Upgrade", "").lower() == "websocket"
        public_read = (self.command in ("GET", "HEAD") and not upgrade
                       and is_public_share_path(path, cfg.prefix))
        if not public_read and not self._authorized():
            self._unauthorized()
            return
        if "\x00" in path or ".." in path or "%2e%2e" in path.lower():
            self.send_response(400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", "13")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(b"bad request\n")
            return
        if path in ("/", cfg.prefix):
            self.send_response(302)
            self.send_header("Location", cfg.prefix + "/manage.html?tts=" + cfg.tts_prefix + "#tts")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if not path.startswith(cfg.prefix + "/"):
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", "13")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(b"not available\n")
            return

        upstream, upstream_path, is_tts = self._upstream_for(path)
        if upstream is None:
            self.send_error(404)
            return
        upstream_path = upstream_path + (("?" + split.query) if split.query else "")
        host, port = upstream
        if self.headers.get("Upgrade", "").lower() == "websocket":
            self._proxy_websocket(upstream, upstream_path)
            return
        # These app routes compare Origin with their own scheme/Host. Translate
        # only an authenticated, verified browser origin, never an entire prefix.
        # Direct app clients, control tokens and all other routes are unchanged.
        app_origin = None
        draft = path in (cfg.prefix + "/api/programme/copy-assist", cfg.prefix + "/api/programme/rundown-draft")
        if not is_tts and self.command == "POST" and (draft or path == cfg.prefix + "/api/show/decks"):
            origins = self.headers.get_all("Origin", [])
            if origins or draft:
                host_header = self.headers.get("Host", "")
                loopback = re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?",
                                        host_header, re.I)
                public_proto = "http" if loopback else "https"
                expected = cfg.deck_public_origin or f"{public_proto}://{host_header}"
                sites = self.headers.get_all("Sec-Fetch-Site", [])
                # Without an operator-pinned origin require the browser's
                # forbidden-to-JS same-origin metadata as well as native Host.
                if (origins != [expected] or len(self.headers.get_all("Host", [])) != 1 or
                        (sites != ["same-origin"] and not (not sites and cfg.deck_public_origin))):
                    self.close_connection = True
                    self.send_error(403, "Draft origin is not allowed" if draft else "Deck upload origin is not allowed")
                    return
                app_origin = f"{cfg.app_scheme}://{host}:{port}"
        if (cfg.voice_key and not is_tts and self.command == "POST"
                and upstream_path == "/api/home-chat/turn"):
            lengths = self.headers.get_all("Content-Length", [])
            if (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,5}", lengths[0]) or
                    int(lengths[0]) > 24000 or self.headers.get_all("Transfer-Encoding")):
                self.close_connection = True
                self.send_error(400, "Invalid voice turn length")
                return
        body = self._read_body()

        headers = {}
        for key, value in self.headers.items():
            lower = key.lower()
            if lower in ("host", "authorization", "content-length", "connection",
                         "accept-encoding", "x-kunyu-voice-proof"):
                continue
            if lower in CONDITIONAL_REQUEST_HEADERS:
                continue
            if app_origin is not None and lower == "origin":
                value = app_origin
            headers[key] = value
        # Always ask upstream for identity bytes: text must be rewritten and we
        # compress once here (before the tunnel) instead of trusting upstream.
        headers["Accept-Encoding"] = "identity"
        # Let http.client choose Content-Length for the upstream request.
        headers.pop("Transfer-Encoding", None)

        scheme = cfg.tts_scheme if is_tts else cfg.app_scheme
        retryable = self.command in ("GET", "HEAD")
        for attempt in (0, 1):
            try:
                # GET may be retried after a consumed response is lost. Each
                # actual upstream attempt must use a fresh one-time proof.
                proof = self._voice_proof(upstream_path, body) if not is_tts else None
                if proof:
                    headers["X-Kunyu-Voice-Proof"] = proof
                conn = _upstream_connection(scheme, host, port)
                conn.request(self.command, upstream_path, body=body or None, headers=headers)
                # A presentation may use up to 70+10+70 seconds across the
                # three bounded converter phases. Only that POST gets a longer
                # response-header wait; restore the pooled socket immediately.
                if (self.command == "POST" and not is_tts and
                        path == cfg.prefix + "/api/show/decks" and conn.sock is not None):
                    # request() has sent the multipart bytes. This POST is never retried.
                    body = None
                    sock = conn.sock
                    previous_timeout = sock.gettimeout()
                    sock.settimeout(180)
                    try:
                        resp = conn.getresponse()
                    finally:
                        if sock.fileno() >= 0:
                            sock.settimeout(previous_timeout)
                else:
                    resp = conn.getresponse()
                resp_headers = list(resp.getheaders())
                status = resp.status
                reason = resp.reason
                if status == 304:
                    # No conditional header is sent upstream, so this answers a
                    # request the relay did not make. Forwarding it would claim
                    # the browser has a body the relay never sent (#733).
                    raise RuntimeError("upstream answered 304 without a conditional request")
                break
            except Exception as exc:
                _drop_upstream_connection(scheme, host, port)
                if attempt == 0 and retryable:
                    continue
                self.log_error("upstream error: %s", exc)
                err = ("upstream unavailable: %s\n" % exc).encode()
                self.send_response(502)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(err)
                return

        ctype = _header_lookup(resp_headers, "content-type").lower()
        host_header = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").rsplit("@", 1)[-1]
        host_name = host_header.split(":")[0]
        proto = self.headers.get("X-Forwarded-Proto") or (
            "http" if host_name in ("127.0.0.1", "localhost", "::1") else "https"
        )
        public_base = "%s://%s%s" % (proto, host_header, cfg.prefix)
        json_app = (not is_tts) and "application/json" in ctype
        rewrite = (not is_tts) and any(ctype.startswith(t) for t in TEXT_TYPES)

        if json_app:
            try:
                resp_body = rewrite_origins(resp.read(), public_base)
            except Exception:
                resp_body = b""
            self._send_buffered(status, reason, resp_headers, resp_body, is_tts, True)
            return

        if not rewrite:
            if status == 200 and is_not_modified(
                    self.headers.get("If-None-Match", ""),
                    self.headers.get("If-Modified-Since", ""),
                    _header_lookup(resp_headers, "etag"),
                    _header_lookup(resp_headers, "last-modified")):
                # The client's copy is this exact, unrewritten representation.
                if self.command != "HEAD":
                    # The body is unread, so the pooled socket cannot be reused.
                    _drop_upstream_connection(scheme, host, port)
                self._send_304(_header_lookup(resp_headers, "etag"),
                               stream_cache_control(resp_headers, is_tts, upstream_path, status),
                               _header_lookup(resp_headers, "vary"))
                return
            self._send_stream(resp, resp_headers, is_tts, upstream_path)
            return

        # Buffered text with rewrite cache + gzip + weak ETag.
        try:
            upstream_body = resp.read()
        except Exception as exc:
            _drop_upstream_connection(scheme, host, port)
            self.log_error("upstream read error: %s", exc)
            err = ("upstream read failed: %s\n" % exc).encode()
            self.send_response(502)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(err)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(err)
            return

        gzip_ok = "gzip" in (self.headers.get("Accept-Encoding", "") or "").lower()
        cacheable = status == 200
        cache_key = (upstream_path, public_base, gzip_ok, ctype)
        validator = hashlib.sha1(upstream_body).hexdigest()
        entry = _cache_get(cache_key) if cacheable else None
        if entry is not None and entry["body"] and entry["validator"] == validator:
            body_out = entry["body"]
            etag = entry["etag"]
            encoded = entry["encoded"]
        else:
            body_out = rewrite_text(upstream_body, cfg.prefix, ctype, public_base,
                                    cfg.ice_script)
            # ETag must cover the rewritten body, not just the upstream bytes:
            # otherwise a browser that cached pages under older rewrite rules
            # revalidates with the same tag and keeps stale rewrite output.
            rewritten_validator = hashlib.sha1(body_out).hexdigest()
            encoded = ""
            if gzip_ok and len(body_out) >= GZIP_MIN_BYTES:
                body_out = gzip.compress(body_out, compresslevel=GZIP_LEVEL)
                encoded = "gzip"
            etag = 'W/"kpp-%s-%s"' % (
                hashlib.sha1(
                    (rewritten_validator + public_base + ("gz" if encoded else "id")).encode()
                ).hexdigest()[:16],
                encoded or "id",
            )
            if cacheable and body_out:
                # An empty body is never a cacheable representation.
                _cache_put(cache_key, {
                    "validator": validator,
                    "body": body_out,
                    "etag": etag,
                    "encoded": encoded,
                })

        cache_control = text_cache_control(ctype, split.query, status)
        if cacheable and is_not_modified(self.headers.get("If-None-Match", ""),
                                         self.headers.get("If-Modified-Since", ""),
                                         etag, _header_lookup(resp_headers, "last-modified")):
            self._send_304(etag, cache_control, "Accept-Encoding", encoded)
            return

        self.send_response(status, reason)
        for key, value in resp_headers:
            lower = key.lower()
            if lower in ("content-length", "connection", "transfer-encoding",
                         "content-encoding", "cache-control", "expires", "etag"):
                continue
            if lower == "location":
                value = self._rewrite_location(value, cfg.prefix)
            if lower == "set-cookie" and "Path=/" in value:
                value = value.replace("Path=/;", "Path=" + cfg.prefix + "/;").replace(
                    "Path=/,", "Path=" + cfg.prefix + "/,"
                )
            self.send_header(key, value)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_control)
        self.send_header("Vary", "Accept-Encoding")
        if encoded:
            self.send_header("Content-Encoding", encoded)
        self.send_header("Content-Length", str(len(body_out)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body_out)

    do_GET = _proxy
    do_POST = _proxy
    do_PUT = _proxy
    do_DELETE = _proxy
    do_PATCH = _proxy
    do_OPTIONS = _proxy
    do_HEAD = _proxy


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen", default="127.0.0.1:18080")
    parser.add_argument("--prefix", default="/kunyu")
    parser.add_argument("--app", default="127.0.0.1:8010")
    parser.add_argument("--tts", default="127.0.0.1:8002")
    parser.add_argument("--app-scheme", default="https", choices=("http", "https"))
    parser.add_argument("--tts-scheme", default="http", choices=("http", "https"))
    parser.add_argument("--user", default="")
    parser.add_argument("--password", default="")
    parser.add_argument("--turn-ice-json", default="",
                        help="JSON array of ICE servers injected into /kunyu/ HTML pages")
    args = parser.parse_args()

    listen_host, listen_port = parse_hostport(args.listen)
    password = args.password or os.environ.get("KUNYU_PROXY_PASSWORD", "")
    turn_raw = args.turn_ice_json or os.environ.get("KUNYU_TURN_ICE_JSON", "")
    try:
        ice_script = build_ice_script(turn_raw)
    except ValueError as exc:
        print("kunyu path proxy: %s" % exc, file=sys.stderr)
        raise SystemExit(2)
    config = ProxyConfig(args.prefix, parse_hostport(args.app), parse_hostport(args.tts),
                         args.user, password, args.app_scheme, args.tts_scheme,
                         ice_script, os.environ.get("KUNYU_DECK_PUBLIC_ORIGIN", ""))
    Handler.config = config
    server = ThreadingHTTPServer((listen_host, listen_port), Handler)
    server.daemon_threads = True
    print("kunyu path proxy listening on http://%s:%d%s/ -> app %s, tts %s"
          % (listen_host, listen_port, config.prefix, args.app, args.tts), flush=True)
    if ice_script:
        urls = [item.get("urls") for item in json.loads(turn_raw)]
        print("kunyu path proxy: injecting TURN ICE servers %s into HTML pages" % urls,
              flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
