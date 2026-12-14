"""Local OpenAI-compatible adapter: SenseTime seed-tts-2.0 / seed-asr-2.0.

The TTS management page (`/tts/index.html`) expects a vLLM-Omni-style
`/v1/audio/voices` + `/v1/audio/speech` service. This adapter exposes those
paths on the LiveTalking server, backed by the SenseTime token plan.
"""
import asyncio
import math

from aiohttp import web

from utils.logger import logger
from utils.sensetime import (
    DEFAULT_VOICE,
    MODEL_ASR,
    VOICES,
    SenseTimeError,
    asr_bytes,
    tts_bytes,
)


def _error(e: SenseTimeError):
    code = "invalid" if e.status == 400 else "internal"
    return web.json_response({"code": code, "message": e.message}, status=e.status)


async def list_voices(request):
    return web.json_response({"voices": VOICES, "uploaded_voices": []})


# The three local synthesis forms accept speed 0.25..4.0. Keep that contract;
# utils.sensetime still applies the narrower engine limits before synthesis.
_SPEECH_NUMBERS = (
    ("sample_rate", int, 24000, lambda n: n > 0, "a positive integer"),
    ("speed", float, 1.0, lambda n: 0.25 <= n <= 4.0, "a number in [0.25, 4]"),
    ("volume", float, 1.0, lambda n: 0 < n <= 10, "a number in (0, 10]"),
    ("pitch", int, 0, lambda n: -12 <= n <= 12, "an integer in [-12, 12]"),
)


def _speech_numbers(params):
    """Default only missing fields; preserve legacy numeric form strings."""
    numbers = {}
    for field, cast, default, valid, expected in _SPEECH_NUMBERS:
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


async def speech(request):
    try:
        params = await request.json()
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    if not isinstance(params, dict):
        return web.json_response({"code": "invalid", "message": "expected a JSON object"}, status=400)
    text = (params.get("input") or params.get("text") or "").strip()
    if not text:
        return web.json_response({"code": "invalid", "message": "input is required"}, status=400)
    voice = params.get("voice") or DEFAULT_VOICE
    fmt = (params.get("response_format") or "wav").lower()
    if fmt not in {"mp3", "wav", "pcm", "flac", "aac", "opus"}:
        fmt = "wav"
    try:
        numbers = _speech_numbers(params)
    except ValueError as e:
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    logger.info("[TTS] SenseTime synthesis voice=%s format=%s chars=%d", voice, fmt, len(text))
    try:
        body, ctype = await asyncio.to_thread(
            tts_bytes,
            text=text,
            voice=voice,
            response_format=fmt,
            **numbers,
        )
    except SenseTimeError as e:
        logger.warning("[TTS] SenseTime synthesis failed: HTTP %s", e.status)
        return _error(e)
    except Exception as e:
        logger.exception("[TTS] SenseTime synthesis error:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)
    return web.Response(body=body, content_type=ctype.split(";")[0].strip() or "audio/wav")


async def transcriptions(request):
    try:
        form = await request.post()
    except Exception as e:
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    file_field = form.get("file")
    if not file_field or not hasattr(file_field, "file"):
        return web.json_response({"code": "invalid", "message": "file is required"}, status=400)
    file_bytes = file_field.file.read()
    model = form.get("model") or MODEL_ASR
    response_format = form.get("response_format") or "json"
    try:
        body, ctype = await asyncio.to_thread(
            asr_bytes,
            file_bytes=file_bytes,
            filename=getattr(file_field, "filename", None) or "audio.wav",
            model=model,
            response_format=response_format,
        )
    except SenseTimeError as e:
        return _error(e)
    except Exception as e:
        logger.exception("[ASR] SenseTime transcription error:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)
    return web.Response(body=body, content_type=ctype)


async def unsupported_voice(request):
    return web.json_response(
        {"code": "invalid", "message": "SenseTime seed-tts-2.0 does not support voice clone/upload"},
        status=501,
    )


def setup_sensetime_routes(app):
    app.router.add_get("/v1/audio/voices", list_voices)
    app.router.add_post("/v1/audio/speech", speech)
    app.router.add_post("/v1/audio/transcriptions", transcriptions)
    app.router.add_post("/v1/audio/voices", unsupported_voice)
    app.router.add_post("/v1/audio/voices/{name}", unsupported_voice)
    app.router.add_delete("/v1/audio/voices/{name}", unsupported_voice)
