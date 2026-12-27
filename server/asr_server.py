###############################################################################
#  ASR WebSocket Server — Remote Qwen3-ASR (vLLM on 150, NPU 卡1:8001)
#
#  与 kunyu-ai-host 原 `server/asr_server.py` 的**唯一差别**：
#    进程内 FunASR/SenseVoice 推理（_run_inference）换成 HTTP 调 150 上的
#    Qwen3-ASR vLLM 服务：POST http://127.0.0.1:8001/v1/audio/transcriptions
#
#  WebSocket 协议、二进制分块、返回 JSON 字段（text / mode / is_final /
#  timestamp）**一字未改**，路由注册方式也没变（routes.py 里
#  `is_funasr_available()` 仍然返回 True，因此 /api/asr 照常挂上）。
#
#  注意：Qwen3-ASR 输出**自带标点**（原 SenseVoice 无标点），前端如果有
#  「按标点切句再送 TTS」的逻辑，会自然受益；若前端断言文本无标点，需要适配。
#
#  Licensed under the Apache License, Version 2.0
###############################################################################

import io
import json
import os
import time
import asyncio
import unicodedata
import wave

import numpy as np
from aiohttp import web

from host.vocab import MAX_TERM_CHARS, MAX_TERMS, current_hotwords, hotwords_mode, is_hotword_echo
from utils.logger import logger


# ─── 远端 ASR（Qwen3-ASR vLLM）配置 ──────────────────────────────────────
ASR_URL = os.getenv("KUNTAI_ASR_URL", "http://127.0.0.1:8001").rstrip("/")
ASR_MODEL = os.getenv("KUNTAI_ASR_MODEL", "qwen3-asr")
ASR_LANGUAGE = os.getenv("KUNTAI_ASR_LANGUAGE", "zh")
ASR_TIMEOUT = float(os.getenv("KUNTAI_ASR_TIMEOUT", "20") or 20)
ASR_RETRY = int(os.getenv("KUNTAI_ASR_RETRY", "1") or 1)
# 总预算：本地 ASR 客户端（host/local_asr.py）recv 只等 30s。单次 20s 再重试
# 一次最坏 42s，客户端会先超时并把连接丢掉；这里把整次转写压到 25s 内。
ASR_TOTAL_TIMEOUT = float(os.getenv("KUNTAI_ASR_TOTAL_TIMEOUT", "25") or 25)


def _pcm_to_wav_bytes(audio_float32: np.ndarray, sample_rate: int) -> bytes:
    """float32 [-1,1] -> 16-bit PCM WAV bytes（不依赖 soundfile）。"""
    # NaN/Inf 会让 int16 转换出现未定义值（并刷 numpy warning）；先收敛到有限值。
    pcm = np.nan_to_num(audio_float32, nan=0.0, posinf=1.0, neginf=-1.0)
    pcm = np.clip(pcm, -1.0, 1.0)
    pcm16 = (pcm * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate))
        w.writeframes(pcm16.tobytes())
    return buf.getvalue()


def _split_hotwords(value) -> list:
    """ASR WebSocket 配置 -> 热词列表（逗号串或数组）。

    客户端值不可信：沿用术语表同一组不变量（逗号分隔、无控制字符、
    单词 ≤ MAX_TERM_CHARS、总数 ≤ MAX_TERMS）。空/缺省表示“客户端没带
    词表”，由 handler 回落到本进程术语表（全局 + 正在开的会）。
    """
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        items = []
    out, seen = [], set()
    for item in items:
        word = unicodedata.normalize("NFKC", str(item)).strip()
        if not word or len(word) > MAX_TERM_CHARS:
            continue
        if "," in word or any(unicodedata.category(ch) in ("Cc", "Cf") for ch in word):
            continue
        key = word.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(word)
        if len(out) >= MAX_TERMS:
            break
    return out


def _run_inference(audio_float32: np.ndarray, sample_rate: int, use_itn: bool,
                   hotwords: str = "", *, private: bool = False):
    """
    调远端 Qwen3-ASR 转写。**阻塞式**——必须从 run_in_executor 调用。

    签名与返回值和原 SenseVoice 实现完全一致：
        (transcribed_text, inference_ms, audio_duration_s)
    """
    import requests  # 项目已有依赖

    wav_bytes = _pcm_to_wav_bytes(audio_float32, sample_rate)
    audio_duration_s = len(audio_float32) / float(sample_rate)

    last_err = None
    deadline = time.perf_counter() + ASR_TOTAL_TIMEOUT
    for attempt in range(ASR_RETRY + 1):
        remaining = deadline - time.perf_counter()
        if attempt > 0 and remaining <= 0.2:
            logger.warning(
                f"[ASR] 转写总预算 {ASR_TOTAL_TIMEOUT:.1f}s 已用完，停止重试"
            )
            break
        # 把剩余预算分给连接与读取，保证整个请求不超出总预算。
        connect_timeout = min(2.0, max(0.2, remaining / 2))
        read_timeout = max(0.5, min(ASR_TIMEOUT, remaining - connect_timeout))
        t0 = time.perf_counter()
        try:
            # #417：field 走既有 hotwords 字段；prompt 改走 OpenAI 转写
            # prompt（8001 映射为 request_prompt）；off 什么都不带。
            # 空词表时不加字段，请求体与改动前一致。
            form = {"model": ASR_MODEL, "language": ASR_LANGUAGE}
            mode = hotwords_mode()
            if hotwords and mode == "field":
                form["hotwords"] = hotwords
            elif hotwords and mode == "prompt":
                form["prompt"] = hotwords
            resp = requests.post(
                f"{ASR_URL}/v1/audio/transcriptions",
                files={"file": ("speech.wav", wav_bytes, "audio/wav")},
                data=form,
                timeout=(connect_timeout, read_timeout),
            )
            inference_ms = (time.perf_counter() - t0) * 1000
            if resp.status_code != 200:
                if private:
                    raise RuntimeError(f"ASR HTTP {resp.status_code}")
                raise RuntimeError(f"ASR HTTP {resp.status_code}: {resp.text[:200]}")
            payload = resp.json()
            text = (payload.get("text") or "").strip()
            # 2026-12-27: prompt 模式在静音/底噪上会把词表原样吐回来（鲲语，
            # 昆语，神州鲲泰，严文会。）。只丢“整句只由词条组成且至少两次”的
            # 回显，保留真实提到词条的正常句子与单个唤醒词。
            if mode == "prompt" and hotwords and is_hotword_echo(text, hotwords.split(",")):
                logger.warning("[ASR] dropped prompt-hotword echo (chars=%d)", len(text))
                text = ""
            # use_itn：Qwen3-ASR 默认已做数字/标点归一化，这里保持兼容不做额外处理
            # A home-chat probe can be rejected as speaker leakage. Never log
            # its transcript, raw provider error or playback correlation fields.
            sample = "[private]" if private else text[:100] + ("…" if len(text) > 100 else "")
            logger.info(
                f"[ASR] ✅ Qwen3-ASR inference complete (远端 {ASR_URL})\n"
                f"       ├─ Latency     : {inference_ms:>8.0f} ms\n"
                f"       ├─ Audio length: {audio_duration_s:>8.1f} s\n"
                f"       ├─ RTF         : {inference_ms / 1000 / max(audio_duration_s, 0.001):>8.3f}\n"
                f"       └─ Text        : \"{sample}\""
            )
            return text, inference_ms, audio_duration_s
        except Exception as e:  # noqa: BLE001
            last_err = type(e).__name__ if private else e
            inference_ms = (time.perf_counter() - t0) * 1000
            logger.warning(f"[ASR] Qwen3-ASR 调用失败(第 {attempt + 1} 次, {inference_ms:.0f}ms): {last_err}")
            if attempt < ASR_RETRY:
                remaining = deadline - time.perf_counter()
                if remaining > 0.3:
                    time.sleep(min(0.3, remaining))
    raise RuntimeError(f"Qwen3-ASR 调用失败: {last_err}")


# ─── WebSocket Handler（与原实现一致，未改动协议） ─────────────────────────

SAMPLE_RATE = 16000  # 浏览器客户端以 16 kHz 单声道 PCM16 推流
MAX_AUDIO_BYTES = 120 * SAMPLE_RATE * 2


async def asr_websocket_handler(request):
    """
    FunASR 兼容的 WebSocket 端点。

    协议流程
    --------
    1. 客户端连上
    2. 发 JSON 配置::
           {"chunk_size":[5,10,5], "wav_name":"h5",
            "is_speaking":true, "mode":"2pass", "itn":false, ...}
    3. 发二进制 PCM16（960 字节 = 60 ms @ 16 kHz）
    4. 发停说信号::
           {"is_speaking":false, ...}
    5. 服务端回::
           {"text":"...", "mode":"2pass-offline", "is_final":true, "timestamp":null}
    """
    # Home replies can run for minutes without microphone traffic. Keep the
    # idle tunnel alive with protocol pings, never synthetic microphone data.
    home_socket = request.query.get("home_chat") == "1"
    ws = web.WebSocketResponse(heartbeat=25 if home_socket else None)
    await ws.prepare(request)

    client_ip = request.remote
    logger.info(f"[ASR] 🔌 WebSocket connected from {client_ip}")

    audio_buffer = None
    config: dict = {}
    hotwords: list = []
    session_start = time.perf_counter()
    chunks_received = 0
    # 首页语音对话的每段话带 wav_name="home-chat"；会议主持侧（"live"）
    # 不读这个门控。门控对象由 server/home_voice_chat.py 注册（#395）。
    gate = request.app.get("home_chat_gate")
    gate_key = str(client_ip or "")
    home_chat = False
    candidate_fields = {}
    # 首页对话的「说完了吗」判定（env 没配时 enabled=False，零开销、行为不变）。
    home_turn_judge = None
    home_turn_checks = 0

    try:
        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    logger.warning("[ASR] Received invalid JSON, ignoring")
                    continue
                if not isinstance(data, dict):
                    continue

                if data.get("is_speaking") is True:
                    config = data
                    home_chat = data.get("wav_name") == "home-chat"
                    candidate_fields = (gate.candidate_fields(gate_key, config)
                                        if home_chat and gate is not None and
                                        config.get("barge_candidate") is True else {})
                    # 首页私人对话不注入会议术语表（prompt 模式会在静音/底噪
                    # 上回显整张词表）；会议侧仍按客户端词表或进程术语表。
                    if home_chat:
                        hotwords = []
                    else:
                        hotwords = _split_hotwords(data.get("hotwords")) or current_hotwords()
                    audio_buffer = bytearray()
                    chunks_received = 0
                    session_start = time.perf_counter()
                    home_turn_checks = 0
                    logger.info(
                        f"[ASR] 🎙️  Recording started | "
                        f"mode={config.get('mode', 'offline')} | "
                        f"itn={config.get('itn', False)} | "
                        f"hotwords={len(hotwords)}"
                    )

                elif data.get("is_speaking") is False:
                    pcm = audio_buffer
                    if pcm is None:
                        continue
                    buf_bytes = len(pcm)
                    audio_seconds = buf_bytes / (SAMPLE_RATE * 2)
                    session_elapsed = time.perf_counter() - session_start

                    logger.info(
                        f"[ASR] 🛑 Recording stopped | "
                        f"{chunks_received} chunks | "
                        f"{buf_bytes:,} bytes | "
                        f"{audio_seconds:.1f}s audio | "
                        f"session wall time {session_elapsed:.1f}s"
                    )

                    if buf_bytes < 640:  # < 20 ms — skip
                        audio_buffer = None
                        logger.warning("[ASR] Audio too short (< 20ms), returning empty")
                        await ws.send_str(json.dumps({
                            **candidate_fields,
                            "text": "",
                            "mode": config.get("mode", "offline"),
                            "is_final": True,
                            "timestamp": None,
                        }))
                        continue

                    # 首页语音对话：静音阈值到了不等于说完了。先问一次 Jev
                    # 「这一轮说完了吗」；说没完就先回 action=continue，让浏览器
                    # 重置静音计数继续收音（audio_buffer 保留、继续累积）。
                    # 最多 home_turn_judge.max_continues 次，之后按原流程出 final。
                    if home_chat and config.get("barge_candidate") is not True:
                        if home_turn_judge is None:
                            from server.home_turn_endpoint import HomeTurnEndpoint
                            home_turn_judge = HomeTurnEndpoint()
                        if home_turn_judge.enabled and home_turn_checks < home_turn_judge.max_continues:
                            prob = await home_turn_judge.prob(pcm)
                            if prob is not None:
                                logger.info(
                                    f"[ASR] 🧭 home turn endpoint prob={prob:.3f} "
                                    f"threshold={home_turn_judge.threshold:.2f} "
                                    f"check={home_turn_checks + 1}"
                                )
                            if prob is not None and prob < home_turn_judge.threshold:
                                home_turn_checks += 1
                                await ws.send_json({
                                    "is_final": False,
                                    "action": "continue",
                                    "wait_ms": 1200,
                                })
                                continue
                    audio_buffer = None
                    home_turn_checks = 0

                    if buf_bytes % 2 != 0:
                        logger.warning(f"[ASR] Odd number of bytes received ({buf_bytes}), dropping incomplete sample")
                        del pcm[-1:]

                    audio_int16 = np.frombuffer(pcm, dtype="<i2")
                    audio_float32 = audio_int16.astype(np.float32) / 32768.0
                    use_itn = config.get("itn", False)

                    error = None
                    try:
                        text, _, _ = await asyncio.to_thread(
                            _run_inference,
                            audio_float32,
                            SAMPLE_RATE,
                            use_itn,
                            ",".join(hotwords),
                            **({"private": True} if home_chat else {}),
                        )
                    except Exception as e:
                        if home_chat:
                            logger.warning("[ASR] Home inference unavailable")
                        else:
                            logger.exception(f"[ASR] ❌ Inference failed: {e}")
                        text = ""
                        error = "ASR inference failed"

                    action = None
                    if gate is not None and home_chat and not error:
                        if "playback_id" in config or config.get("barge_candidate") is True:
                            action, text = gate.decide_home(gate_key, text, config)
                        else:
                            action, text = gate.decide(gate_key, text)

                    mode = config.get("mode", "offline")
                    response_mode = "2pass-offline" if mode == "2pass" else mode

                    response = {
                        **candidate_fields,
                        "text": text,
                        "mode": response_mode,
                        "is_final": True,
                        "timestamp": None,
                    }
                    if error:
                        response["error"] = error
                    if action == "barge_in" and candidate_fields:
                        response["action"] = action
                    if action == "self_playback":
                        response["suppressed"] = "self_playback"
                        logger.info("[ASR] 🔊 dropped self playback transcript (self_playback)")
                    await ws.send_json(response)
                    logger.info(f"[ASR] 📤 Result sent to client (mode={response_mode})")

            elif msg.type == web.WSMsgType.BINARY:
                if audio_buffer is not None:
                    if len(audio_buffer) + len(msg.data) > MAX_AUDIO_BYTES:
                        await ws.close(code=1009, message=b"audio segment too large")
                        break
                    audio_buffer.extend(msg.data)
                    chunks_received += 1

            elif msg.type in (web.WSMsgType.ERROR, web.WSMsgType.CLOSE):
                break

    except asyncio.CancelledError:
        logger.info("[ASR] WebSocket handler cancelled")
        raise
    except Exception as e:
        logger.exception(f"[ASR] ❌ WebSocket handler error: {e}")

    if gate is not None and home_chat:
        if "playback_id" not in config:
            gate.clear(gate_key)
        elif not home_socket:
            # A reconnectable home reply outlives its microphone socket.
            # Its random, peer-scoped ID already has a bounded expiry timer.
            scoped = gate.resolve_reply(gate_key, config.get("playback_id"))
            if scoped is not None:
                gate.clear(scoped)

    logger.info(f"[ASR] 🔌 WebSocket disconnected ({client_ip})")
    return ws


# ─── 可用性检查（routes.py 用它决定是否挂载 /api/asr） ─────────────────────

def is_funasr_available() -> bool:
    """名字保持兼容（routes.py 调用它就是决定挂不挂 /api/asr）。

    现在后端是远端 Qwen3-ASR vLLM，不再需要 funasr 包；这里只检查
    requests 是否可用，并把远端可达性留给运行时（不可达时本会话转写为空，
    与原 SenseVoice 失败路径行为一致，不会打挂整个网关）。
    """
    try:
        import requests  # noqa: F401
        return True
    except ImportError:
        logger.error("[ASR] requests 未安装，无法调用远端 Qwen3-ASR")
        return False


def remote_health() -> dict:
    """给运维用的自检：远端 Qwen3-ASR 是否健康（不影响 WebSocket 协议）。"""
    import requests
    try:
        r = requests.get(f"{ASR_URL}/health", timeout=2)
        return {"ok": r.status_code == 200, "code": r.status_code, "url": ASR_URL}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": 0, "url": ASR_URL, "error": str(e)[:120]}
