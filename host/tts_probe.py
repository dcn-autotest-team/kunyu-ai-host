"""TTS 探针：真合成一小段音频，确认 150 的 TTS 服务是“活着且能出声”。

为什么需要它
------------
端口通、``/health`` 200 都不代表能出声。2026-12-13 的事故里，8002 进程在、
``docker-proxy`` 仍占端口，但引擎已经死掉——只看端口会误判为“可用”，等到开会
第一句才发现没声。这个探针走真实合成路径（``POST /v1/audio/speech``，非流式），
校验 200 + 音频字节数 + 内容类型，给出可以直接展示给人看的失败原因。

只依赖 ``requests``，不依赖项目运行时，便于单测 mock。
"""

from __future__ import annotations

import os

import requests

from tts import voice_guard

#: 探针文本：短、全是可发音字符，避免 TTS 端把它当纯符号跳过。
PROBE_TEXT = "鲲语探针"

#: 低于这个字节数就认为“没真的出声”（24kHz/16bit/mono ≈ 0.02s 起算，取 2000 保守）。
MIN_AUDIO_BYTES = 2000


def probe_tts(
    server_url: str,
    voice: str,
    *,
    text: str = PROBE_TEXT,
    timeout: float | None = None,
    session=None,
) -> dict:
    """合成一小段并校验结果。

    返回 dict：``ok``（bool）、``status``、``bytes``、``voice``、``error``（人话）。
    失败原因覆盖：音色非法 / 服务不可达 / 非 200 / 返回 JSON 错误 / 音频过短。
    """
    # 8s：探针在 /api/meeting/start 的同步路径上跑。超时只说明“忙/不确定”，
    # 由调用方按 soft 放行，绝不把演示挡在“开不了会”上。
    timeout = float(timeout if timeout is not None
                    else (os.getenv("HOST_TTS_PROBE_TIMEOUT", "8") or 8))
    base = str(server_url or "").rstrip("/")
    result = {
        "ok": False,
        "status": None,
        "bytes": 0,
        "voice": "",
        # soft=True 表示“不确定/环境问题”（连不上、超时、代理层 5xx），调用方应记
        # warning 后放行；soft=False 才是确定毒化（音色非法、引擎明确报错、返回非音频）。
        "soft": False,
        "url": f"{base}/v1/audio/speech",
        "error": "",
    }
    try:
        clean = voice_guard.require_voice(voice, source="REF_FILE")
    except ValueError as e:
        result["error"] = str(e)
        return result
    result["voice"] = clean

    payload = {
        "input": text,
        "voice": clean,
        "response_format": "wav",
        "stream": False,
    }
    http = session or requests
    try:
        res = http.post(
            f"{base}/v1/audio/speech",
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=(min(5.0, timeout), timeout),
        )
    except Exception as e:  # noqa: BLE001 - 网络层异常含超时，属于“不确定”
        result["soft"] = True
        result["error"] = f"TTS 服务连不上（{type(e).__name__}: {e}）"
        return result

    status = getattr(res, "status_code", None)
    result["status"] = status
    body = getattr(res, "content", b"") or b""
    ctype = str(res.headers.get("Content-Type", "")) if hasattr(res, "headers") else ""
    result["bytes"] = len(body)

    if status != 200:
        detail = ""
        try:
            detail = body[:300].decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001
            detail = ""
        body_is_json = "json" in ctype.lower()
        if status in (502, 503, 504) and not body_is_json:
            # 代理/网关层的 5xx 且没有引擎错误体：引擎正在重启或链路抖动，
            # 和超时同类，按“不确定”放行，交给实际开会时的 TTS 兜底。
            result["soft"] = True
        result["error"] = (f"TTS 合成失败 HTTP {status}"
                           + (f"：{detail}" if detail else "")
                           + "。检查 150 的 8002 是否真的在跑（可能是引擎已死、只剩端口）。")
        return result
    if "audio" not in ctype.lower():
        detail = body[:200].decode("utf-8", "ignore") if body else ""
        result["error"] = (f"TTS 返回的不是音频（Content-Type={ctype or '空'}）"
                           + (f"：{detail}" if detail else ""))
        return result
    if len(body) < MIN_AUDIO_BYTES:
        result["error"] = (f"TTS 返回音频过短（{len(body)} 字节 < {MIN_AUDIO_BYTES}），"
                           "大概率没真的出声。")
        return result

    result["ok"] = True
    return result
