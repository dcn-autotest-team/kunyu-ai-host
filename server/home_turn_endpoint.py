"""首页语音对话的「说完了吗」判定（Jev-Tiny 句尾服务，可选、失败放行）。

浏览器在静音阈值（约 512ms）后发 ``is_speaking:false``。正常流程随即转写并
出 final；这里在转写前先问一次本机的 Jev-Tiny 端点服务：

    prob = 「到这段音频结尾，说话人这一轮已经说完了」的概率

``prob < 阈值`` → ``server/asr_server.py`` 回 ``{"is_final": false,
"action": "continue"}``，浏览器重置静音计数继续收音（同一段 audio_buffer
继续累积），最多 ``max_continues`` 次后按原流程出 final。

失败即放行：没配地址、服务不可达、超时、返回不是合法概率 —— 一律返回
``None``，调用方按原流程出 final。判定不可用不应拖慢或阻断对话。
"""
from __future__ import annotations

import base64
import os
import time

import aiohttp

ENDPOINT_ENV = "KUNYU_HOME_TURN_ENDPOINT_URL"
THRESHOLD_ENV = "KUNYU_HOME_TURN_ENDPOINT_THRESHOLD"
TIMEOUT_ENV = "KUNYU_HOME_TURN_ENDPOINT_TIMEOUT"
MAX_CONTINUES_ENV = "KUNYU_HOME_TURN_ENDPOINT_MAX_CONTINUES"

DEFAULT_THRESHOLD = 0.5
DEFAULT_TIMEOUT = 0.8
DEFAULT_MAX_CONTINUES = 2
# Jev 的实际用法是「尾部 8 秒」（DuplexVoice 的 waveform[-128000:]），旧的多余
# 音频对判定没有帮助，还可能拖慢；这里只送最后 8 秒。
ENDPOINT_WINDOW_BYTES = 8 * 16000 * 2
# 判定服务失败后静默 30 秒，别每句话都白等一次超时。
DOWN_BACKOFF_SECONDS = 30.0


def _env_number(name, default, cast):
    raw = os.getenv(name, "")
    if raw is None or not str(raw).strip():
        return default
    try:
        return cast(str(raw).strip())
    except (TypeError, ValueError):
        return default


class HomeTurnEndpoint:
    """一次「说完了吗」判定。对象很轻；真正发请求时才建连接。"""

    def __init__(self, url=None, threshold=None, timeout=None):
        if url is None:
            url = os.getenv(ENDPOINT_ENV, "")
        self.url = str(url or "").strip()
        self.threshold = (
            _env_number(THRESHOLD_ENV, DEFAULT_THRESHOLD, float)
            if threshold is None else float(threshold)
        )
        self.timeout = (
            _env_number(TIMEOUT_ENV, DEFAULT_TIMEOUT, float)
            if timeout is None else float(timeout)
        )
        self.max_continues = _env_number(MAX_CONTINUES_ENV, DEFAULT_MAX_CONTINUES, int)
        self._down_until = 0.0

    @property
    def enabled(self):
        return bool(self.url)

    @property
    def available(self):
        return self.enabled and time.monotonic() >= self._down_until

    def _fail(self):
        self._down_until = time.monotonic() + DOWN_BACKOFF_SECONDS
        return None

    async def prob(self, pcm: bytes):
        """0–1 的「说完了」概率；不可用/失败返回 None（调用方按原流程放行）。"""
        if not self.available or not pcm:
            return None
        window = bytes(pcm[-ENDPOINT_WINDOW_BYTES:])
        payload = {"pcm": base64.b64encode(window).decode("ascii"), "rate": 16000}
        try:
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self.url, json=payload) as resp:
                    if resp.status != 200:
                        return self._fail()
                    body = await resp.json()
            prob = float(body["prob"])
        except Exception:
            return self._fail()
        if prob != prob or not 0.0 <= prob <= 1.0:  # NaN / 越界都当不可用
            return self._fail()
        return prob
