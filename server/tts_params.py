"""Speech parameter contract for the local OpenAI-compatible TTS adapter.

Standard library only, so the GitHub static job (which installs nothing, not
even aiohttp) can gate the parser: `server/sensetime_routes.py` imports
aiohttp and only runs under the venv gates (#310). Synthesis stays in
`utils.sensetime`; this module owns nothing but parsing and range checks.
"""
import math

# The three local synthesis forms accept speed 0.25..4.0. Keep that contract;
# utils.sensetime still applies the narrower engine limits before synthesis.
SPEECH_NUMBERS = (
    ("sample_rate", int, 24000, lambda n: n > 0, "a positive integer"),
    ("speed", float, 1.0, lambda n: 0.25 <= n <= 4.0, "a number in [0.25, 4]"),
    ("volume", float, 1.0, lambda n: 0 < n <= 10, "a number in (0, 10]"),
    ("pitch", int, 0, lambda n: -12 <= n <= 12, "an integer in [-12, 12]"),
)


def speech_numbers(params):
    """Default only missing fields; preserve legacy numeric form strings.

    Rejects bools (not numbers), strings with underscores, non-integral floats
    for int fields, and non-finite values. The message text is the wire format:
    the route turns it into a 400 body, so do not reword it.
    """
    numbers = {}
    for field, cast, default, valid, expected in SPEECH_NUMBERS:
        raw = params.get(field, default)
        try:
            if isinstance(raw, bool) or (isinstance(raw, str) and "_" in raw):
                raise ValueError
            if cast is int and isinstance(raw, float) and not raw.is_integer():
                raise ValueError
            value = cast(raw)
            if not math.isfinite(value) or not valid(value):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{field} must be {expected}") from None
        numbers[field] = value
    return numbers
