"""Private, opt-in WAV trial surface. The ordinary /api/host/feed stays unchanged."""
import asyncio
import hmac
import importlib.util
import io
import os
from pathlib import Path

from aiohttp import BodyPartReader, web

from host.minutes.wav_rehearsal import WavModels, run_wav_trial
from server.auth_middleware import _env_token, _request_token
from server.home_chat_entry import http_origin

MODE = "offline-speakers"
CONSENT_HEADER = "X-Kunyu-Wav-Trial"
CONSENT_VALUE = "consent-v1"
MAX_BYTES = 10_000_000
LOCK = web.AppKey("offline-wav-trial-lock", asyncio.Lock)


def _response(code, message, status=200, data=None):
    payload = {"code": code, "message": message}
    if data is not None:
        payload["data"] = data
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


def _access_ok(request):
    # Do not enable this upload in the deliberately open internal demo mode.
    token = _env_token()
    return bool(token and hmac.compare_digest(_request_token(request), token))


def _same_origin(request):
    origin = http_origin(request.headers.get("Origin"))
    if request.headers.get("Origin") is not None and origin is None:
        return False
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None:
        # Proxy may rewrite its upstream Host; browser metadata remains valid.
        return site == "same-origin"
    known = {
        http_origin(f"{request.scheme}://{request.host}"),
        http_origin(os.getenv("KUNYU_PUBLIC_BASE_URL")),
    }
    return bool(origin and origin in known and
                origin == http_origin(request.headers.get("Referer")))


def _configured_models():
    if os.getenv("KUNYU_WAV_TRIAL_ENABLE") != "1":
        return None
    paths = [Path(os.getenv(key, "")) for key in (
        "KUNYU_WAV_TRIAL_ASR_ONNX", "KUNYU_WAV_TRIAL_ASR_TOKENS",
        "KUNYU_WAV_TRIAL_CAMPPLUS_ONNX",
    )]
    try:
        if not all(path.is_absolute() and path.is_file() for path in paths):
            return None
        if importlib.util.find_spec("sherpa_onnx") is None:
            return None
    except (OSError, ValueError, ImportError):
        return None
    return WavModels(*paths)


def setup(app):
    app[LOCK] = asyncio.Lock()


async def availability(request):
    if request.query.get("mode") != MODE:
        return _response("not_found", "没有这个试跑入口。", 404)
    if not _access_ok(request):
        return _response("restricted", "本机分节仅对已授权的主持端开放；普通试跑不受影响。", 403)
    available = _configured_models() is not None
    message = (
        "请选择有权处理的 WAV，再点「授权并试跑」。" if available else
        "本机分节未启用或缺少离线模型，录音不会上传。仍可用普通试跑。"
    )
    return _response(0, message, data={"available": available, "max_bytes": MAX_BYTES})


async def _read_wav(request):
    if request.content_type != "multipart/form-data":
        raise ValueError("请选择 WAV 文件。")
    if request.content_length is not None and request.content_length > MAX_BYTES + 4096:
        raise web.HTTPRequestEntityTooLarge(max_size=MAX_BYTES, actual_size=request.content_length)
    reader = await request.multipart()
    part = await reader.next()
    if not isinstance(part, BodyPartReader) or part.name != "file" or not part.filename:
        raise ValueError("请选择 WAV 文件。")
    audio = io.BytesIO()
    used = 0
    try:
        while piece := await part.read_chunk(65536):
            used += len(piece)
            if used > MAX_BYTES:
                raise web.HTTPRequestEntityTooLarge(max_size=MAX_BYTES, actual_size=used)
            audio.write(piece)
        if not used or await reader.next() is not None:
            raise ValueError("请一次选择一份非空的 WAV。")
        audio.seek(0)
        return audio
    except BaseException:
        audio.close()
        raise


async def upload(request, *, meeting_live):
    if not _access_ok(request) or not _same_origin(request):
        return _response("restricted", "请在已授权的本网站主持页使用本机试跑。", 403)
    if request.headers.get(CONSENT_HEADER) != CONSENT_VALUE:
        return _response("consent_required", "须确认有权处理本次录音，录音未读取。", 400)
    if meeting_live():
        return _response("meeting_live", "会议进行中，结束后才能试跑，不会影响这场会议。", 409)
    models = _configured_models()
    if models is None:
        return _response("local_unavailable", "缺少本机模型，录音未读取；仍可用普通试跑。", 503)

    lock = request.app[LOCK]
    if lock.locked():
        return _response("busy", "本机正有一份试跑在处理，请稍后再试。", 409)
    async with lock:
        try:
            audio = await asyncio.wait_for(_read_wav(request), timeout=90)
        except web.HTTPRequestEntityTooLarge:
            return _response("too_large", "请选择不超过 10 MB 的 WAV。", 413)
        except asyncio.TimeoutError:
            return _response("upload_timeout", "文件上传超时，试跑未开始。", 408)
        except (ValueError, RuntimeError, EOFError):
            return _response("invalid_file", "请选择一份可读取的 WAV 文件。", 400)
        with audio:
            if meeting_live():
                return _response("meeting_live", "会议已开始，本机试跑没有运行。", 409)
            task = asyncio.create_task(asyncio.to_thread(
                run_wav_trial, audio, authorized=True, models=models,
            ))
            try:
                report = await asyncio.shield(task)
            except asyncio.CancelledError:
                # Hold the stream and single-job lock until the worker returns.
                await task
                raise
    markdown = report.markdown()
    if markdown is None:
        if report.status == "invalid_wav":
            return _response("invalid_wav", "请选 16 kHz、单声道、16 位 PCM 的 WAV。", 400)
        if report.status == "no_speech":
            return _response("no_speech", "没找到可转写的发言。请检查录音后再试。", 422)
        return _response("local_failed", "本机识别未完成，未改动纪要；仍可用普通试跑。", 503)
    if report.status == "grouped":
        labeled = sum(turn.speaker is not None for turn in report.turns)
        message = f"{len(report.turns)} 段转写，{labeled} 段已匿名分组。"
    else:
        message = "本机未能区分发言人，仍可查看或下载试跑文字记录。"
    return _response(0, message, data={"markdown": markdown, "status": report.status})
