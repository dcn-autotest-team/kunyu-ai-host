"""Private, opt-in WAV trial surface. The ordinary /api/host/feed stays unchanged."""
import asyncio
from contextlib import suppress
import hmac
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import sys

from aiohttp import BodyPartReader, web

from host.minutes.wav_rehearsal import WavModels
from server.wav_rehearsal_worker import MAX_BYTES, MAX_CONFIG_BYTES, MAX_REPLY_BYTES
from server.auth_middleware import _env_token, _request_token
from server.home_chat_entry import http_origin

MODE = "offline-speakers"
CONSENT_HEADER = "X-Kunyu-Wav-Trial"
CONSENT_VALUE = "consent-v1"
WORKER_SECONDS = 75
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



class WorkerTimeout(Exception):
    """The dedicated child did not finish in time."""


class WorkerDisconnected(Exception):
    """The browser disconnected or cancelled the only consumer."""


class WorkerMeetingLive(Exception):
    """A meeting started while optional offline work was still in progress."""


def _worker_command():
    return (sys.executable, "-B", "-m", "server.wav_rehearsal_worker")


async def _spawn_worker():
    # Avoid passing deployment secrets/proxy settings into an offline child.
    env = {key: os.environ[key] for key in (
        "PATH", "SystemRoot", "WINDIR", "TMP", "TEMP", "TMPDIR",
    ) if key in os.environ}
    env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1",
               NUMEXPR_NUM_THREADS="1", PYTHONDONTWRITEBYTECODE="1",
               KUNYU_LOG_STDERR_ONLY="1", KUNYU_WAV_TRIAL_PARENT_PID=str(os.getpid()))
    return await asyncio.create_subprocess_exec(
        *_worker_command(), cwd=Path(__file__).resolve().parents[1], env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, start_new_session=os.name == "posix",
    )


async def _send_audio(proc, config, audio):
    try:
        proc.stdin.write(config)
        for offset in range(0, len(audio), 65536):
            proc.stdin.write(audio[offset:offset + 65536])
            await proc.stdin.drain()
    finally:
        proc.stdin.close()


async def _exchange(proc, config, audio):
    sender = asyncio.create_task(_send_audio(proc, config, audio))
    try:
        size = int.from_bytes(await proc.stdout.readexactly(4), "big")
        if not 0 < size <= MAX_REPLY_BYTES:
            raise ValueError("invalid offline reply length")
        reply = json.loads(await proc.stdout.readexactly(size))
        if await proc.stdout.read(1) or await proc.wait():
            raise ValueError("offline worker failed")
        await sender
        if not isinstance(reply, dict) or not {
            "status", "markdown", "total", "labeled",
        } <= reply.keys():
            raise ValueError("invalid offline reply")
        counts = reply["total"], reply["labeled"]
        if (not isinstance(reply["status"], str)
                or (reply["markdown"] is not None and not isinstance(reply["markdown"], str))
                or not all(type(n) is int and n >= 0 for n in counts)
                or counts[1] > counts[0]):
            raise ValueError("invalid offline reply fields")
        return reply
    finally:
        if not sender.done():
            sender.cancel()
        await asyncio.gather(sender, return_exceptions=True)


async def _retire_worker(proc, exchange=None):
    if proc.returncode is None:
        with suppress(ProcessLookupError):
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
    if exchange is not None:
        if not exchange.done():
            exchange.cancel()
        await asyncio.gather(exchange, return_exceptions=True)
    # With a full pipe asyncio's wait can otherwise wait for transport EOF.
    while await proc.stdout.read(65536):
        pass
    await proc.wait()


async def _cleanup(coro):
    # Disconnection, request cancellation and shutdown can each cancel the
    # handler. Keep the slot and audio alive until we actually reap the child.
    cleanup = asyncio.create_task(coro)
    interrupted = False
    while True:
        try:
            await asyncio.shield(cleanup)
            break
        except asyncio.CancelledError:
            if cleanup.cancelled():
                raise
            interrupted = True
    if interrupted:
        raise asyncio.CancelledError


async def _retire_late_spawn(launch):
    proc = await launch
    await _retire_worker(proc)


async def _run_worker(audio, models, *, disconnected, meeting_live):
    config = (json.dumps({
        "asr_model": str(models.asr_model), "asr_tokens": str(models.asr_tokens),
        "campplus_model": str(models.campplus_model),
    }, ensure_ascii=False) + "\n").encode("utf-8")
    if len(config) > MAX_CONFIG_BYTES:
        raise ValueError("invalid offline model configuration")
    if disconnected():
        raise WorkerDisconnected
    if meeting_live():
        raise WorkerMeetingLive
    loop = asyncio.get_running_loop()
    end = loop.time() + WORKER_SECONDS
    launch = asyncio.create_task(_spawn_worker())
    try:
        proc = await asyncio.shield(launch)
    except asyncio.CancelledError:
        await _cleanup(_retire_late_spawn(launch))
        raise

    exchange = None
    try:
        with audio.getbuffer() as samples:
            exchange = asyncio.create_task(_exchange(proc, config, samples))
            try:
                while True:
                    if disconnected():
                        raise WorkerDisconnected
                    if meeting_live():
                        raise WorkerMeetingLive
                    remaining = end - loop.time()
                    if remaining <= 0:
                        raise WorkerTimeout
                    done, _ = await asyncio.wait((exchange,), timeout=min(0.1, remaining))
                    if done:
                        if disconnected():
                            raise WorkerDisconnected
                        if meeting_live():
                            raise WorkerMeetingLive
                        return exchange.result()
            finally:
                await _cleanup(_retire_worker(proc, exchange))
    except BaseException:
        # getbuffer/create_task failure can occur before the exchange exists.
        if exchange is None:
            await _cleanup(_retire_worker(proc))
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
            transport = request.transport
            try:
                report = await _run_worker(
                    audio, models,
                    disconnected=lambda: transport is None or transport.is_closing(),
                    meeting_live=meeting_live,
                )
            except WorkerTimeout:
                return _response("local_timeout", "本机试跑超时，已停止处理；可选更短录音重试。", 504)
            except WorkerDisconnected:
                return _response("cancelled", "已取消本次试跑，原会议没有改动。", 499)
            except WorkerMeetingLive:
                return _response("meeting_live", "正式会议已开始，本机试跑已停止。", 409)
            except (ValueError, OSError, RuntimeError, asyncio.IncompleteReadError):
                return _response("local_failed", "本机识别未完成，未改动纪要；仍可用普通试跑。", 503)
    markdown = report["markdown"]
    status = report["status"]
    if markdown is None:
        if status == "invalid_wav":
            return _response("invalid_wav", "请选 16 kHz、单声道、16 位 PCM 的 WAV。", 400)
        if status == "no_speech":
            return _response("no_speech", "没找到可转写的发言。请检查录音后再试。", 422)
        return _response("local_failed", "本机识别未完成，未改动纪要；仍可用普通试跑。", 503)
    if status == "grouped":
        message = f'{report["total"]} 段转写，{report["labeled"]} 段已匿名分组。'
    else:
        message = "本机未能区分发言人，仍可查看或下载试跑文字记录。"
    return _response(0, message, data={"markdown": markdown, "status": status})
