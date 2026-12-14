"""Speech adapter: pure numeric validation and offline, authorised success paths."""

import io
import unittest
import wave
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import auth_middleware, sensetime_routes


class SpeechNumbersTest(unittest.TestCase):
    def test_contract_boundaries_and_legacy_numeric_strings(self):
        for rate in (16000, 22050, 24000, 44100, 48000):
            with self.subTest(rate=rate):
                parsed = sensetime_routes._speech_numbers({
                    "sample_rate": str(rate), "speed": "0.25", "volume": "0.05", "pitch": "-12",
                })
                self.assertEqual(parsed, {"sample_rate": rate, "speed": 0.25, "volume": 0.05, "pitch": -12})
        self.assertEqual(sensetime_routes._speech_numbers({
            "sample_rate": 48000.0, "speed": 4, "volume": 10, "pitch": 12.0,
        }), {"sample_rate": 48000, "speed": 4.0, "volume": 10.0, "pitch": 12})

    def test_explicit_invalid_values_never_default_or_echo_input(self):
        for field in ("sample_rate", "speed", "volume", "pitch"):
            for value in (True, False, None, [], {}, "", " ", "not a number", "1_0",
                          "NaN", float("inf"), float("-inf"), float("nan"), 10**400):
                with self.subTest(field=field, kind=type(value).__name__):
                    with self.assertRaises(ValueError) as caught:
                        sensetime_routes._speech_numbers({field: value})
                    self.assertTrue(str(caught.exception).startswith(f"{field} must be "))
                    self.assertNotIn("not a number", str(caught.exception))

    def test_ranges_and_integer_fields_do_not_truncate(self):
        for field, values in {
            "sample_rate": (0, -1, 16000.5),
            "speed": (0, 0.24, 4.01),
            "volume": (0, "0", -0.1, 10.01),
            "pitch": (-13, 13, 1.5),
        }.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    with self.assertRaisesRegex(ValueError, f"^{field} must be "):
                        sensetime_routes._speech_numbers({field: value})


class SpeechCompatibilityTest(unittest.IsolatedAsyncioTestCase):
    async def test_authorised_defaults_and_explicit_numbers(self):
        # A synthetic, silent WAV replaces the entire upstream call. No service key.
        sample = io.BytesIO()
        with wave.open(sample, "wb") as wav:
            wav.setparams((1, 2, 24000, 0, "NONE", ""))
            wav.writeframes(b"\x00\x00" * 240)
        app = web.Application(middlewares=[auth_middleware.control_auth_middleware])
        sensetime_routes.setup_sensetime_routes(app)
        with patch.object(auth_middleware, "_env_token", return_value="test-only"), \
                patch.object(sensetime_routes, "tts_bytes", return_value=(sample.getvalue(), "audio/wav")) as synth:
            async with TestClient(TestServer(app)) as client:
                for fields, expected in [
                    ({}, {"sample_rate": 24000, "speed": 1.0, "volume": 1.0, "pitch": 0}),
                    ({"speed": "1.25", "volume": "0.5", "pitch": -2, "sample_rate": 24000},
                     {"sample_rate": 24000, "speed": 1.25, "volume": 0.5, "pitch": -2}),
                ]:
                    with self.subTest(fields=fields):
                        response = await client.post(
                            "/v1/audio/speech", headers={"X-Control-Token": "test-only"},
                            json={"input": "  Welcome.  ", **fields},
                        )
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.content_type, "audio/wav")
                        self.assertEqual(await response.read(), sample.getvalue())
                        synth.assert_called_once_with(
                            text="Welcome.", voice=sensetime_routes.DEFAULT_VOICE, response_format="wav", **expected,
                        )
                        synth.reset_mock()


if __name__ == "__main__":
    unittest.main()
