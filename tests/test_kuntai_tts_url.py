"""KUNTAI_TTS_URL deployment errors must never be mistaken for an outage."""
import time
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import requests

from registry import create
from tts import kuntai


class KuntaiURLTest(unittest.TestCase):
    def setUp(self):
        # The plugin and the normal meeting worker share the last-error slot.
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(kuntai.tts_status, "_lasterror", None))
        stack.enter_context(patch.object(kuntai, "TTS_URL", "http://127.0.0.1:18802"))
        self.network = stack.enter_context(patch.object(
            requests.adapters.HTTPAdapter, "send", side_effect=AssertionError("offline test")))
        self.addCleanup(self.network.assert_not_called)

    def _plugin(self):
        return create("tts", "kuntai", opt=SimpleNamespace(fps=25), parent=Mock())

    def test_bad_address_rejected_at_construction_without_disclosing_it(self):
        for address in (
            "tts-host:18802", "127.0.0.1:18802", "http:/tts-host:18802", "",
            "ftp://tts-host", "https://", "https://:443", "http://[bad",
            "http://tts:65536", "http://tts:notaport", "http://bad host",
            "https://user:secret@host:bad", "https://host?token=secret",
        ):
            with self.subTest(address=address), patch.object(kuntai, "TTS_URL", address):
                with self.assertLogs(kuntai.logger, level="ERROR") as logs:
                    with self.assertRaisesRegex(ValueError, "KUNTAI_TTS_URL") as error:
                        self._plugin()
                self.assertIn("http://", str(error.exception))
                self.assertIn("https://", str(error.exception))
                self.assertNotIn("secret", str(error.exception) + str(logs.output))

    def test_http_https_ipv6_auth_and_reverse_proxy_prefix(self):
        for base in ("http://127.0.0.1:18802", "HTTPS://[::1]:443/v1",
                     "https://user:pass@tts-host:8443/gateway/tts"):
            with self.subTest(base=base), patch.object(kuntai, "TTS_URL", base):
                client = self._plugin()
                with patch.object(requests, "get") as get, patch.object(requests, "post") as post:
                    get.return_value.status_code = 200
                    get.return_value.json.return_value = {"loaded": True}
                    self.assertTrue(client._primary_ready())
                    self.assertTrue(client._primary_ready())
                    get.assert_called_once_with(base + "/healthz", timeout=2)
                    post.return_value.status_code = 503
                    self.assertEqual(client._synth("你好", 1.0, 0), (None, None))
                    post.assert_called_once_with(base + "/tts/wav",
                                                 json={"text": "你好", "speed": 1.0, "sid": 0},
                                                 timeout=(2, 12))
                    self.assertGreater(client._fallback_until, time.time())
                    self.assertFalse(client._primary_ready())

    def test_request_address_errors_skip_breaker_and_voice_switch(self):
        for method in ("get", "post"):
            for exc in (requests.exceptions.InvalidSchema, requests.exceptions.MissingSchema,
                        requests.exceptions.InvalidURL):
                with self.subTest(method=method, exc=exc):
                    client = self._plugin()
                    if method == "post":
                        client._primary_ok_until = time.time() + 60
                    with patch.object(requests, method, side_effect=exc("secret")) as request, \
                         patch.object(client, "_speak_fallback") as fallback, \
                         self.assertLogs(kuntai.logger, level="ERROR") as logs:
                        with self.assertRaisesRegex(ValueError, "KUNTAI_TTS_URL") as error:
                            client.txt_to_audio(("你好", {}))
                    request.assert_called_once()
                    fallback.assert_not_called()
                    self.assertEqual(client._fallback_until, 0.0)
                    self.assertIsNone(client._last_primary_error)
                    self.assertNotIn("secret", str(error.exception) + str(logs.output))
                    self.assertIn("KUNTAI_TTS_URL", kuntai.last_error())

    def test_bad_runtime_override_is_rejected_even_on_cached_health(self):
        client = self._plugin()
        client._primary_ok_until = time.time() + 60
        with patch.object(kuntai, "TTS_URL", "tts-host:18802"), \
             patch.object(requests, "get") as get, patch.object(requests, "post") as post:
            with self.assertRaisesRegex(ValueError, "KUNTAI_TTS_URL"):
                client._primary_ready()
            with self.assertRaisesRegex(ValueError, "KUNTAI_TTS_URL"):
                client._synth("你好", 1.0, 0)
            get.assert_not_called()
            post.assert_not_called()
            self.assertEqual(client._fallback_until, 0.0)

    def test_parallel_synthesis_does_not_swallow_address_error_or_repeat_text(self):
        def post(url, *, json, timeout):
            if json["text"] == "乙":
                raise requests.exceptions.InvalidURL("bad address")
            return SimpleNamespace(status_code=200, content=b"")

        for fast, head in ((True, 1), (True, 2), (False, 1)):
            client = self._plugin()
            client._primary_ok_until = time.time() + 60
            with self.subTest(fast=fast, head=head), \
                 patch.object(kuntai, "FIRST_PIECE_FAST", fast), \
                 patch.object(kuntai, "FIRST_PIECE_HEAD", head), \
                 patch.object(client, "_split", return_value=["甲", "乙"]), \
                 patch.object(client, "_speak_fallback") as fallback, \
                 patch.object(requests, "post", side_effect=post), \
                 patch.object(kuntai.sf, "read", return_value=(np.ones(320), 16000)):
                with self.assertRaisesRegex(ValueError, "KUNTAI_TTS_URL"):
                    client.txt_to_audio(("甲乙", {}))
                fallback.assert_not_called()
                self.assertEqual(client._fallback_until, 0.0)
                frames = client.parent.put_audio_frame.call_args_list
                # Only the HEAD=1 path fed its successful first piece; close it once.
                self.assertEqual([call.args[1].get("status") for call in frames],
                                 ["start", "end"] if fast and head == 1 else [])

    def test_bad_health_response_or_network_failure_still_trips_breaker(self):
        for error in (ValueError("invalid health JSON"), requests.ConnectionError("down")):
            with self.subTest(error=error):
                client = self._plugin()
                with patch.object(requests, "get") as get:
                    if isinstance(error, ValueError):
                        get.return_value.json.side_effect = error
                    else:
                        get.side_effect = error
                    self.assertFalse(client._primary_ready())
                    self.assertFalse(client._primary_ready())
                    get.assert_called_once()
                    self.assertGreater(client._fallback_until, time.time())


if __name__ == "__main__":
    unittest.main()
