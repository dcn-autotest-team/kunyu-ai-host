"""#310: the speech-parameter parser is stdlib-only, so the static gate can run it."""

import unittest

from server.tts_params import speech_numbers

FIELDS = {
    "sample_rate": "a positive integer",
    "speed": "a number in [0.25, 4]",
    "volume": "a number in (0, 10]",
    "pitch": "an integer in [-12, 12]",
}

# Payloads an OpenAI-compatible client can realistically send by mistake.
NOT_A_NUMBER = ("abc", " ", None, {})


class SpeechNumberRejectionTest(unittest.TestCase):
    def assert_rejected(self, params, field):
        with self.assertRaises(ValueError) as caught:
            speech_numbers(params)
        message = str(caught.exception)
        self.assertTrue(message.startswith(f"{field} must be "), message)
        self.assertIn(FIELDS[field], message)

    def test_each_field_rejects_non_numeric_payloads(self):
        for field in FIELDS:
            for value in NOT_A_NUMBER:
                with self.subTest(field=field, value=value):
                    self.assert_rejected({field: value}, field)

    def test_booleans_are_not_numbers(self):
        # float(True) == 1.0 would otherwise slip through as a valid volume.
        for field in FIELDS:
            with self.subTest(field=field):
                self.assert_rejected({field: True}, field)

    def test_underscored_numeric_strings_are_rejected(self):
        for field in FIELDS:
            with self.subTest(field=field):
                self.assert_rejected({field: "1_0"}, field)

    def test_int_fields_never_truncate_floats(self):
        self.assert_rejected({"sample_rate": 24000.5}, "sample_rate")
        self.assert_rejected({"pitch": 1.5}, "pitch")

    def test_out_of_range_values_are_rejected(self):
        for field, values in (
            ("sample_rate", (0, -1)),
            ("speed", (0.24, 4.01)),
            ("volume", (0, 10.01)),
            ("pitch", (-13, 13)),
        ):
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assert_rejected({field: value}, field)


class SpeechNumberAcceptanceTest(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(speech_numbers({}),
                         {"sample_rate": 24000, "speed": 1.0, "volume": 1.0, "pitch": 0})

    def test_boundaries_pass_with_their_declared_types(self):
        for params, expected in (
            ({"speed": 0.5}, 0.5),
            ({"speed": 2.0}, 2.0),
            ({"sample_rate": 24000}, 24000),
            ({"volume": 1.0}, 1.0),
            ({"pitch": 0}, 0),
            ({"pitch": -12}, -12),
            ({"pitch": 12}, 12),
        ):
            field, value = next(iter(params.items()))
            with self.subTest(params=params):
                parsed = speech_numbers(params)[field]
                self.assertIs(type(parsed), type(expected))
                self.assertEqual(parsed, value)

    def test_legacy_numeric_strings_still_parse(self):
        self.assertEqual(
            speech_numbers({"sample_rate": "24000", "speed": "1.25", "volume": "0.5", "pitch": "-2"}),
            {"sample_rate": 24000, "speed": 1.25, "volume": 0.5, "pitch": -2},
        )

    def test_integral_floats_cast_for_int_fields(self):
        parsed = speech_numbers({"sample_rate": 24000.0, "pitch": 12.0})
        self.assertEqual(parsed["sample_rate"], 24000)
        self.assertEqual(parsed["pitch"], 12)


if __name__ == "__main__":
    unittest.main()
