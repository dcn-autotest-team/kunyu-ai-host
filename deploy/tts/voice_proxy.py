"""8002 音色守卫代理：给 150 的 TTS 前面加一层“不带合法音色就别进引擎”的闸。

为什么需要（2026-12-13 事故）
------------------------------
vllm-omni 的 OpenAI 接口在请求缺 ``voice`` 时会回落到默认 speaker ``vivian``，
而本机部署的是 Qwen3-TTS-Base，没有该音色 → 引擎内 ``_build_prompt_embeds``
抛 ``ValueError`` → EngineCore fatal → **整个 API server 退出**。

应用侧（`tts/voice_guard.py`）已经保证自家调用不再发空音色，但只要还有别的客户端
（页面、脚本、外部集成）直连 8002，这条命门就还在。所以这一层代理是补上“对任何
客户端都成立”的防线：

* 缺 ``voice`` / 占位音色（default、vivian…）→ 改写成配置的默认音色并记日志；
* 不支持的 ``response_format``（例如 pcm）→ 改写成 wav（这类参数据实测会把
  Qwen3-TTS 的 code2wav 打挂）；
* 其余路径与请求体原样透传，并保持流式（``stream=True`` 时逐块回传）。

只用 aiohttp（仓库已有依赖），单进程跑在 127.0.0.1:8004，不上公网。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

from aiohttp import web, ClientSession, ClientTimeout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from tts import voice_guard  # noqa: E402

UPSTREAM = os.getenv("KUNYU_TTS_UPSTREAM", "http://127.0.0.1:8002").rstrip("/")
DEFAULT_VOICE = os.getenv("KUNYU_TTS_DEFAULT_VOICE", "zh_meet_m01").strip()
LISTEN_HOST = os.getenv("KUNYU_TTS_PROXY_HOST", "127.0.0.1")
LISTEN_PORT = int(os.getenv("KUNYU_TTS_PROXY_PORT", "8004") or 8004)
MAX_BODY = 1024 * 1024  # 1MB 足够；TTS 请求就是一段文本

#: Qwen3-TTS / 150 实测可用的返回格式；pcm 会把 code2wav 打挂（实测 2026-12-13）。
ALLOWED_FORMATS = ("wav", "mp3", "flac", "opus", "aac")


def sanitize_speech_request(payload: dict, default_voice: str) -> tuple[dict, list[str]]:
    """返回（改写后的请求体，改动说明列表）。纯函数，便于单测。"""
    notes: list[str] = []
    if not isinstance(payload, dict):
        return {}, ["请求体不是 JSON 对象，已清空"]

    body = dict(payload)

    voice_raw = body.get("voice")
    voice = voice_guard.clean_voice(voice_raw)
    fixed_default = voice_guard.clean_voice(default_voice)
    if not voice:
        if not fixed_default:
            raise ValueError(
                f"代理默认音色不可用：{default_voice!r}；请把 KUNYU_TTS_DEFAULT_VOICE 配成真实音色"
            )
        notes.append(f"voice {str(voice_raw or '').strip()!r} 不合法，已改写为 {fixed_default!r}")
        body["voice"] = fixed_default
    else:
        body["voice"] = voice

    fmt = str(body.get("response_format") or "").strip().lower()
    if fmt and fmt not in ALLOWED_FORMATS:
        notes.append(f"response_format {fmt!r} 不受支持，已改写为 'wav'")
        body["response_format"] = "wav"

    return body, notes


def _log(msg: str) -> None:
    print(msg, flush=True)


async def _proxy(request: web.Request) -> web.StreamResponse:
    is_speech = request.path == "/v1/audio/speech" and request.method == "POST"

    body_bytes = None
    streaming_speech = False
    if is_speech:
        try:
            raw = await request.read()
            if len(raw) > MAX_BODY:
                return web.json_response({"error": {"message": "请求体过大"}}, status=413)
            payload = json.loads(raw.decode("utf-8") or "{}")
            fixed, notes = sanitize_speech_request(payload, DEFAULT_VOICE)
            streaming_speech = fixed.get("stream") is True
            body_bytes = json.dumps(fixed, ensure_ascii=False).encode("utf-8")
            for note in notes:
                _log(f"[voice-proxy] {request.remote} {note}")
        except ValueError as e:
            _log(f"[voice-proxy] 拒绝请求: {e}")
            return web.json_response({"error": {"message": str(e)}}, status=400)
        except json.JSONDecodeError:
            return web.json_response({"error": {"message": "请求体不是合法 JSON"}}, status=400)
    elif request.method in ("POST", "PUT", "PATCH"):
        body_bytes = await request.read()

    if not streaming_speech:
        return await _forward(request, body_bytes)

    # web.run_app does not cancel handlers on disconnect by default. While
    # awaiting a first byte (or a stalled stream), no write notices that the
    # next turn has superseded this one. Close only this speech connection;
    # leave all unrelated requests, including non-idempotent routes, alone.
    job = asyncio.create_task(_forward(request, body_bytes))
    try:
        while not job.done():
            transport = request.transport
            if not transport or transport.is_closing():
                job.cancel()
                break
            await asyncio.wait({job}, timeout=.1)
        return await job
    finally:
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)


async def _forward(request: web.Request, body_bytes: bytes | None) -> web.StreamResponse:
    headers = {k: v for k, v in request.headers.items()
               if k.lower() not in ("host", "content-length")}
    downstream = f"{UPSTREAM}{request.path_qs}"
    timeout = ClientTimeout(total=None, sock_connect=10, sock_read=300)

    async with ClientSession(timeout=timeout) as session:
        async with session.request(request.method, downstream,
                                   headers=headers, data=body_bytes) as up:
            resp = web.StreamResponse(status=up.status, reason=up.reason)
            for k, v in up.headers.items():
                if k.lower() in ("transfer-encoding", "connection", "content-length"):
                    continue
                resp.headers[k] = v
            await resp.prepare(request)
            async for chunk in up.content.iter_chunked(16 * 1024):
                await resp.write(chunk)
            await resp.write_eof()
            return resp


async def _health(request: web.Request) -> web.Response:
    """代理自身健康 + 上游健康合并上报。"""
    try:
        async with ClientSession(timeout=ClientTimeout(total=5)) as session:
            async with session.get(f"{UPSTREAM}/health") as up:
                data = {"proxy": "ok", "upstream_status": up.status}
                return web.json_response(data, status=200 if up.status == 200 else 503)
    except Exception as e:  # noqa: BLE001
        return web.json_response({"proxy": "ok", "upstream_status": None,
                                  "error": f"{type(e).__name__}: {e}"}, status=503)


def build_app() -> web.Application:
    app = web.Application(client_max_size=MAX_BODY)
    app.router.add_route("*", "/health", _health)
    app.router.add_route("*", "/{tail:.*}", _proxy)
    return app


def main() -> None:
    if not voice_guard.clean_voice(DEFAULT_VOICE):
        raise SystemExit(f"KUNYU_TTS_DEFAULT_VOICE 不可用: {DEFAULT_VOICE!r}")
    _log(f"[voice-proxy] {LISTEN_HOST}:{LISTEN_PORT} -> {UPSTREAM} (default voice {DEFAULT_VOICE})")
    web.run_app(build_app(), host=LISTEN_HOST, port=LISTEN_PORT, print=None)


if __name__ == "__main__":
    main()
