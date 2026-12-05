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
"""
import argparse
import base64
import os
import hmac
import http.client
import re
import select
import socket
import ssl
import sys
import time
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


class ProxyConfig:
    def __init__(self, prefix, app, tts, user, password, app_scheme="https", tts_scheme="http"):
        self.prefix = "/" + prefix.strip("/")
        self.app = app
        self.tts = tts
        self.user = user
        self.password = password
        self.app_scheme = app_scheme
        self.tts_scheme = tts_scheme
        # Do not use /tts: the app itself has legacy /tts/index.html pages.
        self.tts_prefix = self.prefix + "/_tts"


def parse_hostport(value):
    host, _, port = value.rpartition(":")
    if not host:
        raise argparse.ArgumentTypeError("expected host:port")
    return host, int(port)


def rewrite_origins(body, public_base):
    origin_b = public_base.encode()
    for origin in (
        b"https://127.0.0.1:8010", b"http://127.0.0.1:8010",
        b"https://192.168.41.150:8010", b"http://192.168.41.150:8010",
        b"https://localhost:8010", b"http://localhost:8010",
        b"https://218.23.116.223:8010", b"http://218.23.116.223:8010",
    ):
        body = body.replace(origin, origin_b)
    return body


def rewrite_text(body, prefix, content_type, public_base):
    prefix_b = prefix.encode()
    body = rewrite_origins(body, public_base)
    if "text/html" in content_type and b'<meta name="kunyu-tts-base"' not in body:
        body = re.sub(
            rb"<head[^>]*>",
            lambda m: m.group(0) + b'\n<meta name="kunyu-base-path" content="' + prefix_b + b'">'
            + b'\n<meta name="kunyu-tts-base" content="' + prefix_b + b'/_tts">',
            body, count=1, flags=re.I,
        )
    replacements = [
        (rb"(?<!kunyu)/api/", prefix_b + b"/api/"),
        (rb"(?<!kunyu)/assets/", prefix_b + b"/assets/"),
        (rb"(?<!kunyu)/vendor/", prefix_b + b"/vendor/"),
        (rb"(?<!kunyu)(?<!api)/event/", prefix_b + b"/event/"),
        (rb"(?<!kunyu)/offer", prefix_b + b"/offer"),
        (rb"(?<!kunyu)/human", prefix_b + b"/human"),
        (rb"(?<!kunyu)/humanaudio", prefix_b + b"/humanaudio"),
        (rb"(?<!kunyu)/interrupt_talk", prefix_b + b"/interrupt_talk"),
        (rb"(?<!kunyu)/is_speaking", prefix_b + b"/is_speaking"),
        (rb"(?<!kunyu)/record", prefix_b + b"/record"),
        (rb"(?<!kunyu)/set_audiotype", prefix_b + b"/set_audiotype"),
        (rb"(?<!kunyu)/v1/audio/transcriptions", prefix_b + b"/v1/audio/transcriptions"),
        (rb"(?<!kunyu)/host.html", prefix_b + b"/host.html"),
        (rb"(?<!kunyu)/docs.html", prefix_b + b"/docs.html"),
        (rb"(?<!kunyu)/virtualcam.html", prefix_b + b"/virtualcam.html"),
        (rb"(?<!kunyu)/voice_ab.html", prefix_b + b"/voice_ab.html"),
        (rb"(?<!kunyu)/index-en.html", prefix_b + b"/index-en.html"),
        (rb"(?<!kunyu)/avatar-en.html", prefix_b + b"/avatar-en.html"),
        (rb"(?<!kunyu)/avatars-en.html", prefix_b + b"/avatars-en.html"),
        (rb"(?<!kunyu)/admin-en.html", prefix_b + b"/admin-en.html"),
        (rb"(?<!kunyu)/baseline/", prefix_b + b"/baseline/"),
        (rb"(?<!kunyu)/VERSION", prefix_b + b"/VERSION"),
        (rb"(?<!kunyu)/index.html", prefix_b + b"/index.html"),
        (rb"(?<!kunyu)/manage.html", prefix_b + b"/manage.html"),
        (rb"(?<!kunyu)/avatar.html", prefix_b + b"/avatar.html"),
        (rb"(?<!kunyu)/avatars.html", prefix_b + b"/avatars.html"),
        (rb"(?<!kunyu)/admin.html", prefix_b + b"/admin.html"),
        (rb"(?<!kunyu)/minutes.html", prefix_b + b"/minutes.html"),
        (rb"(?<!kunyu)(?<!api)/tts/", prefix_b + b"/tts/"),
        (rb"(?<!kunyu)/data/", prefix_b + b"/data/"),
        (rb"(?<!kunyu)/favicon", prefix_b + b"/favicon"),
        (rb"(?<!kunyu)/logo.png", prefix_b + b"/logo.png"),
        (rb"href=\"/\"", b"href=\"" + prefix_b + b"/\""),
        (rb"src=\"/\"", b"src=\"" + prefix_b + b"/\""),
        (rb"action=\"/\"", b"action=\"" + prefix_b + b"/\""),
    ]
    for pattern, replacement in replacements:
        body = re.sub(pattern, replacement, body)
    return body


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "KunyuPathProxy/1.0"
    config = None

    def log_message(self, fmt, *args):
        # Keep a short access log; no Authorization header, query tokens, or credentials.
        path = urlsplit(self.path).path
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
        return hmac.compare_digest(user, cfg.user) and hmac.compare_digest(password, cfg.password)

    def _unauthorized(self):
        body = b"Kunyu: authentication required\n"
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="kunyu"')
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
        host_header = "%s:%d" % (host, port)
        lines = ["GET %s HTTP/1.1" % upstream_path, "Host: %s" % host_header]
        for key, value in self.headers.items():
            lower = key.lower()
            if lower in ("host", "authorization", "connection", "upgrade", "content-length"):
                continue
            lines.append("%s: %s" % (key, value))
        lines.extend(["Upgrade: websocket", "Connection: Upgrade", "", ""])
        request_bytes = "\r\n".join(lines).encode("latin-1", "replace")

        raw = None
        upgraded = False
        try:
            raw = socket.create_connection((host, port), timeout=30)
            if scheme == "https":
                ctx = ssl._create_unverified_context()
                raw = ctx.wrap_socket(raw, server_hostname=host)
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
                    target = raw if source is self.connection else self.connection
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

    def _proxy(self):
        cfg = self.config
        if not self._authorized():
            self._unauthorized()
            return
        split = urlsplit(self.path)
        path = split.path
        if "\x00" in path or ".." in path or "%2e%2e" in path.lower():
            self.send_response(400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", "13")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(b"bad request\n")
            return
        if path == "/":
            self.send_response(302)
            self.send_header("Location", cfg.prefix + "/manage.html?tts=" + cfg.tts_prefix + "#tts")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == cfg.prefix:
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
        body = self._read_body()

        headers = {}
        for key, value in self.headers.items():
            lower = key.lower()
            if lower in ("host", "authorization", "content-length", "connection", "accept-encoding"):
                continue
            headers[key] = value
        headers["Accept-Encoding"] = "identity"
        # Let http.client choose Content-Length for the upstream request.
        headers.pop("Transfer-Encoding", None)

        try:
            scheme = cfg.tts_scheme if is_tts else cfg.app_scheme
            if scheme == "https":
                conn = http.client.HTTPSConnection(
                    host, port, timeout=120,
                    context=ssl._create_unverified_context(),
                )
            else:
                conn = http.client.HTTPConnection(host, port, timeout=120)
            conn.request(self.command, upstream_path, body=body or None, headers=headers)
            resp = conn.getresponse()
            resp_body = resp.read()
            resp_headers = list(resp.getheaders())
            status = resp.status
            reason = resp.reason
            conn.close()
        except Exception as exc:
            self.log_error("upstream error: %s", exc)
            err = ("upstream unavailable: %s\n" % exc).encode()
            self.send_response(502)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(err)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(err)
            return

        ctype = ""
        for key, value in resp_headers:
            if key.lower() == "content-type":
                ctype = value.lower()
                break
        host_header = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").rsplit("@", 1)[-1]
        host_name = host_header.split(":")[0]
        proto = self.headers.get("X-Forwarded-Proto") or (
            "http" if host_name in ("127.0.0.1", "localhost", "::1") else "https"
        )
        public_base = "%s://%s%s" % (proto, host_header, cfg.prefix)
        json_app = (not is_tts) and "application/json" in ctype
        if json_app:
            resp_body = rewrite_origins(resp_body, public_base)
        rewrite = (not is_tts) and any(ctype.startswith(t) for t in TEXT_TYPES)
        no_store = rewrite or json_app
        if rewrite:
            resp_body = rewrite_text(resp_body, cfg.prefix, ctype, public_base)

        self.send_response(status, reason)
        for key, value in resp_headers:
            lower = key.lower()
            if lower in ("content-length", "connection", "transfer-encoding", "content-encoding"):
                continue
            if no_store and lower in ("cache-control", "expires", "etag", "last-modified"):
                continue
            if lower == "location":
                loc = urlsplit(value)
                prefix = cfg.tts_prefix if is_tts else cfg.prefix
                if loc.scheme or loc.netloc:
                    # Absolute redirect: make it relative to the current public origin.
                    # Never include userinfo/credentials in the Location header.
                    path = loc.path or "/"
                    new_path = prefix + path
                    value = urlunsplit(("", "", new_path, loc.query, loc.fragment))
                elif value.startswith("/") and not value.startswith(prefix):
                    value = prefix + value
                elif not value.startswith("/"):
                    value = prefix + "/" + value
            if lower == "set-cookie" and "Path=/" in value and not is_tts:
                value = value.replace("Path=/;", "Path=" + cfg.prefix + "/;").replace("Path=/,", "Path=" + cfg.prefix + "/,")
            self.send_header(key, value)
        if no_store:
            self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Length", str(len(resp_body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(resp_body)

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
    args = parser.parse_args()

    listen_host, listen_port = parse_hostport(args.listen)
    password = args.password or os.environ.get("KUNYU_PROXY_PASSWORD", "")
    config = ProxyConfig(args.prefix, parse_hostport(args.app), parse_hostport(args.tts),
                         args.user, password, args.app_scheme, args.tts_scheme)
    Handler.config = config
    server = ThreadingHTTPServer((listen_host, listen_port), Handler)
    server.daemon_threads = True
    print("kunyu path proxy listening on http://%s:%d%s/ -> app %s, tts %s"
          % (listen_host, listen_port, config.prefix, args.app, args.tts), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
