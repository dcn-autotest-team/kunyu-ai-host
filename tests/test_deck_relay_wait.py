"""The relay must not retain uploaded slides while waiting for conversion."""
import gc
import socket
import unittest
import weakref
from http.client import HTTPResponse
from types import SimpleNamespace
from unittest.mock import patch

from deploy.relay import kunyu_path_proxy as proxy


class DeckRelayWait(unittest.TestCase):
    def relay(self, method, path, fail_first=False):
        # Use an observable buffer instead of assuming the allocator returns RSS.
        class Upload(bytearray):
            pass

        class Relay(proxy.Handler):
            config = proxy.ProxyConfig("/kunyu", ("127.0.0.1", 1), ("127.0.0.1", 2), "", "", "http")

            def _read_body(self):
                return Upload(super()._read_body())

            def log_message(self, *args):
                pass

        sent, waits = [], []
        ref = None

        def request(verb, target, body, headers):
            nonlocal ref
            sent.append((verb, target, bytes(body)))
            ref = weakref.ref(body)

        def getresponse():
            gc.collect()
            waits.append((ref() is not None, upstream.gettimeout()))
            if fail_first and len(waits) == 1:
                raise TimeoutError("fixture timeout")
            response = HTTPResponse(upstream)
            response.begin()
            return response

        client, downstream = socket.socketpair()
        upstream, app = socket.socketpair()
        with client, downstream, upstream, app:
            upstream.settimeout(120)
            client.settimeout(3)
            app.sendall(b"HTTP/1.1 201 Created\r\nContent-Type: application/json\r\n"
                        b"Content-Length: 2\r\n\r\n{}")
            client.sendall(f"{method} /kunyu{path} HTTP/1.1\r\n".encode()
                           + b"Host: localhost\r\nConnection: close\r\nContent-Length: 4\r\n\r\ndeck")
            conn = SimpleNamespace(sock=upstream, request=request, getresponse=getresponse)
            with patch.object(proxy, "_upstream_connection", return_value=conn), \
                    patch.object(proxy, "_drop_upstream_connection") as drop:
                Relay(downstream, ("127.0.0.1", 1), None)
            self.assertEqual(upstream.gettimeout(), 120)
            self.assertEqual(drop.call_count, int(fail_first))
            with HTTPResponse(client) as response:
                response.begin()
                return sent, waits, response.status, response.read()

    def test_deck_released_before_response_headers(self):
        path = "/api/show/decks?fixture=1"
        sent, waits, status, payload = self.relay("POST", path)
        self.assertEqual(sent, [("POST", path, b"deck")])
        self.assertEqual(waits, [(False, 180)])
        self.assertEqual((status, payload), (201, b"{}"))

    def test_timeout_does_not_resend_deck(self):
        path = "/api/show/decks"
        sent, waits, status, payload = self.relay("POST", path, fail_first=True)
        self.assertEqual(sent, [("POST", path, b"deck")])
        self.assertEqual(waits, [(False, 180)])
        self.assertEqual((status, payload), (502, b"upstream unavailable: fixture timeout\n"))

    def test_get_retry_keeps_body_and_normal_timeout(self):
        path = "/api/show/decks"
        sent, waits, status, payload = self.relay("GET", path, fail_first=True)
        self.assertEqual(sent, [("GET", path, b"deck")] * 2)
        self.assertEqual(waits, [(True, 120)] * 2)
        self.assertEqual((status, payload), (201, b"{}"))
