"""
vLLM Omni TTS via OpenAI-compatible speech API.

POST /v1/audio/speech  with JSON body, returns raw PCM audio.

Supported models (vLLM Omni):
  - Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice  (24 kHz)
  - Qwen/Qwen3-TTS-12Hz-1.7B-Base          (24 kHz)
  - Qwen/Qwen3-TTS-12Hz-0.6B-Base   (24 kHz)
  - fishaudio/s2-pro                        (44.1 kHz)
  - FunAudioLLM/Fun-CosyVoice3-0.5B-2512   (24 kHz)
  - mistralai/Voxtral-4B-TTS-2603           (16 kHz)
  - openbmb/VoxCPM2                         (16 kHz)
  - OpenMOSS-Team/MOSS-TTS-Nano             (24 kHz)

Usage:
    python app.py --tts omnitts --TTS_SERVER http://127.0.0.1:8091 \
                  --REF_FILE vivian "
"""

import os
import time
import io
import math
import struct
import numpy as np
import resampy
import requests
from typing import Iterator

from tts import voice_switch
from tts import voice_guard
from utils.logger import logger
from utils import trace
from . import status as tts_status
from .base_tts import BaseTTS, State, caption_text, has_pronounceable_text
from registry import register

# Default source sample rate for the TTS model output.
# Qwen3-TTS / CosyVoice3 / MOSS-TTS-Nano: 24000
# Fish Speech S2 Pro:                      44100
# Voxtral / VoxCPM2:                       16000
DEFAULT_SRC_SR = 24000
# 非 16k 源的重采样块：正常块（150 约 3840 帧/块）照旧整块 resample，
# 只有网络碎块小于该值时先攒再重采样。逐碎块独立 resample 会因块边界
# 丢样本/改变时长（2 样本块只出 1 样本，0.5s 音频会变 0.37s）。
RESAMPLE_BLOCK = max(64, int(os.getenv("OMNI_TTS_RESAMPLE_BLOCK", "512") or 512))

# 流式 WAV 头最多攒这么多字节；超过还没有 fmt/data 块就按裸 PCM 处理。
WAV_HEADER_MAX = 4096

# 首包/块间读取上限。旧实现 timeout=120：远端接受连接却不发字节时，TTS 线程
# 会静默卡 2 分钟才走兜底，用户侧表现为“第一句迟迟不出声”。
CONNECT_TIMEOUT = float(os.getenv("OMNI_TTS_CONNECT_TIMEOUT", "3") or 3)
READ_TIMEOUT = float(os.getenv("OMNI_TTS_READ_TIMEOUT", "15") or 15)
FAILOVER_COOLDOWN = float(os.getenv("OMNI_TTS_COOLDOWN_SEC", "60") or 60)

# ── 有限语句缓冲（句内连续）──────────────────────────────────────────
# 现场实测（2026-12-04 8010 + 150:8002 Qwen3-TTS，单次真实流式合成）：首音频 0.626s，
# 但 5.512s 只累计到 1.920s 音频、7.108s 才到 5.840s；供应速率低于 20ms/帧 的播放
# 速率，旧“边收边喂”会出现句内静音。改为按 omni_tts_prebuffer_sec 预缓冲后再
# 连续入队（默认 config.yaml 设 1.5s）：消除常规网络抖动空档，且首声只推迟约 1s；
# 服务持续慢于实时（曾测得 24.77s 才生成 10.8s）时仍可能欠载，属已知限制。
# OMNI_TTS_BUFFERED=0 或 prebuffer<=0 恢复旧的边收边喂模式。
BUFFERED_MODE = os.getenv("OMNI_TTS_BUFFERED", "1").strip().lower() not in (
    "", "0", "false", "off", "no",
)
# 缓冲上限（秒音频）：超过后立即转回边收边喂，保证内存有界（30s≈30*16000*4B≈1.9MB）。
BUFFER_MAX_SEC = float(os.getenv("OMNI_TTS_BUFFER_MAX_SEC", "30") or 30)
# 整句缓冲等待上限（秒）：超时后转为边收边喂，避免长句/慢服务无限不出声。
BUFFER_MAX_WAIT = float(os.getenv("OMNI_TTS_BUFFER_MAX_WAIT", "20") or 20)
# 预缓冲下限（秒，仅对 >0 的配置生效）：20ms 帧下缓冲太小会被网络抖动吃光，
# 句内出现空档。值 <=0 关闭下限保护；生产推荐 1.28s，仍高于下限。
try:
    PREBUFFER_FLOOR_SEC = max(
        0.0, float(os.getenv("OMNI_TTS_PREBUFFER_FLOOR_SEC", "1.0")))
except (TypeError, ValueError):
    PREBUFFER_FLOOR_SEC = 1.0
# 实测供给低于实时的音色（150/8002，2026-12-06）：yanwh 0.71-0.79x、lele 0.92x。
# 这些音色在 1.28s 预缓冲下长句会欠载；仍可用，但缓冲抬到 2.5s（首声更慢、无空档）。
SLOW_VOICES = {"yanwh", "lele"}
try:
    SLOW_VOICE_PREBUFFER_SEC = max(
        0.0, float(os.getenv("OMNI_TTS_SLOW_VOICE_PREBUFFER_SEC", "2.5")))
except (TypeError, ValueError):
    SLOW_VOICE_PREBUFFER_SEC = 2.5
# 文本上限（字符）：超过则不做整句缓冲（内存/首声等待都不可控），退回流式。
# 300-500 字固定台词也要走缓冲+自适应供给保护（2026-12-23，长句边播边生成）。
MAX_INPUT_CHARS = max(1, int(os.getenv("OMNI_TTS_MAX_CHARS", "800") or 800))
# 长句基础预缓冲额外余量：留出 1.5-3.3s 的块间抖动（实测长句最大 1.5s，
# 并发负载下 3.3s），首声只多等约 0.5s，换取整段 0 空档；>40 字与
# line_policy.use_live_stream 同边界。
LONG_STREAM_MIN_CHARS = max(1, int(os.getenv("OMNI_TTS_LONG_MIN_CHARS", "41") or 41))
LONG_STREAM_PREBUFFER_EXTRA_SEC = max(0.0, float(
    os.getenv("OMNI_TTS_LONG_PREBUFFER_EXTRA_SEC", "0.8") or 0.8))

# ── 自适应预缓冲（负载/TTS 变慢时不欠载）────────────────────────
# 固定预缓冲只能覆盖固定长度的空档：线上实测供给率会掉到 0.55–0.98x
#（拷贝大文件、转码、共享 8002 时更明显），长句尾部必欠载。这里在首块之后
# 用“首块之后的实测供给率 + 剩余文本量”估算所需 lead：快供给仍按配置的
# 1.92s 出声（首声不变），慢供给最多多等 6s，换整句不空档。
ADAPTIVE_PREBUFFER_MAX_SEC = max(0.0, float(
    os.getenv("OMNI_TTS_ADAPTIVE_PREBUFFER_MAX_SEC", "16") or 16))
ADAPTIVE_EXPECT_SEC_PER_CHAR = max(0.05, float(
    os.getenv("OMNI_TTS_EXPECT_SEC_PER_CHAR", "0.30") or 0.30))
ADAPTIVE_RATE_MIN_SEC = max(0.2, float(
    os.getenv("OMNI_TTS_ADAPTIVE_RATE_MIN_SEC", "0.6") or 0.6))
ADAPTIVE_MARGIN_SEC = max(0.0, float(
    os.getenv("OMNI_TTS_ADAPTIVE_MARGIN_SEC", "0.35") or 0.35))
# 首块后的供给率会被首包 TTFB/负载低谷高估：0.59x 实测后来掉到 0.45x，
# 4.11s 的目标仍然欠载。低于 0.9x 时按“实测率 - 0.15”保守估算缺口。
ADAPTIVE_RATE_SAFETY = max(0.0, float(
    os.getenv("OMNI_TTS_ADAPTIVE_RATE_SAFETY", "0.15") or 0.15))
ADAPTIVE_SLOW_RATE = max(0.0, float(
    os.getenv("OMNI_TTS_ADAPTIVE_SLOW_RATE", "0.9") or 0.9))
# 渲染前瞻：远端 /render 每片要 ~0.75 倍音频时长，视频帧必须比音频早一片
# 渲染完，否则口型会稳定落后音频（2026-12-08 实测 content lag ~600ms）。
# 在基础预缓冲之上再加这段 lead；0 = 关（旧行为）。
RENDER_LEAD_SEC = max(0.0, float(
    os.getenv("OMNI_TTS_RENDER_LEAD_SEC", "0") or 0))
# 渲染前瞻自适应（2026-12-24）：lead 只在渲染真的吃紧时才需要。远端 /render
# 实测 ≈ 0.36s + 0.47×音频秒（1.2s 片 0.92s、2.4s 片 1.48s，两个实例同速），
# 即 live 链路常见的 1.2s 小片供给率 ~0.73x、2.4s 大片 ~0.62x：片越小越吃紧。
# ratio = 渲染墙钟秒 / 音频秒（1.0 = 刚好实时），由 avatar 的近期分片实测给：
#   ratio <= FREE(0.62) → 不加 lead（首声不再白等 0.8s）
#   ratio >= FULL(0.75) → 完整 lead（2026-12-08 现场实测值）
#   两者之间线性；没有样本（None）时保守给完整 lead，等价旧行为。
# OMNI_TTS_RENDER_LEAD_ADAPTIVE=0 可关掉自适应、回到恒定 lead。
RENDER_LEAD_ADAPTIVE = os.getenv(
    "OMNI_TTS_RENDER_LEAD_ADAPTIVE", "1").strip().lower() not in (
        "", "0", "false", "off", "no")
RENDER_LEAD_FREE_RATIO = max(0.0, float(
    os.getenv("OMNI_TTS_RENDER_LEAD_FREE_RATIO", "0.62") or 0.62))
RENDER_LEAD_FULL_RATIO = max(RENDER_LEAD_FREE_RATIO, float(
    os.getenv("OMNI_TTS_RENDER_LEAD_FULL_RATIO", "0.75") or 0.75))


def effective_render_lead(lead_sec: float, ratio: float | None) -> float:
    """按实测渲染供给比缩放渲染前瞻（秒）。

    ratio 为 None / 非正 = 还没有分片样本，保守返回完整 lead。
    """
    lead = max(0.0, float(lead_sec or 0.0))
    if lead <= 0.0:
        return 0.0
    if ratio is None:
        return lead
    ratio = float(ratio)
    if ratio <= 0.0:
        return lead
    if ratio <= RENDER_LEAD_FREE_RATIO:
        return 0.0
    if ratio >= RENDER_LEAD_FULL_RATIO:
        return lead
    span = RENDER_LEAD_FULL_RATIO - RENDER_LEAD_FREE_RATIO
    return lead * ((ratio - RENDER_LEAD_FREE_RATIO) / span)
# 慢供给降级：首声前实测供给低于实时且预计会欠载时，不继续硬播，转既有
# 兜底链（Kuntai/SenseTime/Edge，换音色仍受 voice_switch gate 约束）。
SLOW_FALLBACK_ENABLED = os.getenv(
    "OMNI_TTS_SLOW_FALLBACK", "1").strip().lower() not in ("", "0", "false", "off", "no")
SLOW_FALLBACK_RATE = max(0.0, float(
    os.getenv("OMNI_TTS_SLOW_FALLBACK_RATE", "1.0") or 1.0))
SLOW_FALLBACK_MARGIN = max(0.0, float(
    os.getenv("OMNI_TTS_SLOW_FALLBACK_MARGIN", "1.0") or 1.0))


class SlowSupplyFallback(RuntimeError):
    """8002 首声前供给低于实时且预计欠载，交由外层降级。"""


def projected_underrun(rate, produced_sec: float, expected_sec: float,
                       buffer_sec: float, margin: float = 1.0) -> bool:
    """供给侧预测：慢于实时且剩余音频缺口超过当前预缓冲。"""
    try:
        rate = float(rate) if rate is not None else None
    except (TypeError, ValueError):
        return False
    if rate is None or rate >= SLOW_FALLBACK_RATE:
        return False
    remaining = max(0.0, float(expected_sec or 0.0) - float(produced_sec or 0.0))
    need = remaining * max(0.0, 1.0 - rate) / max(rate, 1e-6)
    return need > max(0.0, float(buffer_sec or 0.0)) * max(0.0, float(margin))


def long_stream_prebuffer_extra(text: str) -> float:
    """Extra base pre-buffer (seconds) for long fixed lines."""
    return (LONG_STREAM_PREBUFFER_EXTRA_SEC
            if len(text or "") >= LONG_STREAM_MIN_CHARS else 0.0)

# ── 单句失控生成保护 ─────────────────────────────────────────────
# Qwen3-TTS 偶发退化：一句十几字的文本会连续生成数分钟音频。2026-12-08 现场
# 实测「也有人说他生在四川江油。」(12 字) 返回 321.2s 音频（26.8s/字），
# 正常句子 p99 只有 1.28s/字，听感就是持续杂音。这里按文本长度给一个宽松
# 上限，超过就截断并结束本句。只截断，不置 _omni_failed（否则会触发 60s
# 冷却 / 换音色兜底，导致整句重播或后续静音）。
RUNAWAY_FACTOR = float(os.getenv("OMNI_TTS_RUNAWAY_FACTOR", "3") or 3)
RUNAWAY_FLOOR_SEC = float(os.getenv("OMNI_TTS_RUNAWAY_FLOOR_SEC", "18") or 18)
RUNAWAY_HARD_SEC = float(os.getenv("OMNI_TTS_RUNAWAY_HARD_SEC", "120") or 120)

# ── 服务端限长（根治失控生成，而不是等它生成完再截断）────────────
# Qwen3-TTS 是 12Hz codec：12 token ≈ 1s 音频（2026-12-08 实测
# max_new_tokens=12 → 0.88s、1.21s 返回）。按文本长度下发 max_new_tokens，
# 让服务端在 token 层直接停；客户端 runaway guard 只作兜底。
# 0 = 自动；负数 = 不下发（旧行为，供 A/B 对照）。
TOKENS_PER_AUDIO_SEC = float(os.getenv("OMNI_TTS_TOKENS_PER_SEC", "12") or 12)
CAP_SEC_PER_CHAR = float(os.getenv("OMNI_TTS_CAP_SEC_PER_CHAR", "0.22") or 0.22)
CAP_SEC_FACTOR = float(os.getenv("OMNI_TTS_CAP_SEC_FACTOR", "1.8") or 1.8)
CAP_SEC_MARGIN = float(os.getenv("OMNI_TTS_CAP_SEC_MARGIN", "1.5") or 1.5)
CAP_SEC_MAX = float(os.getenv("OMNI_TTS_CAP_SEC_MAX", "120") or 120)
TOKEN_CAP_OVERRIDE = int(os.getenv("OMNI_TTS_MAX_NEW_TOKENS", "0") or 0)


def server_token_cap(text: str) -> int:
    """按文本长度给服务端的 max_new_tokens；0 表示不下发。"""
    if TOKEN_CAP_OVERRIDE > 0:
        return TOKEN_CAP_OVERRIDE
    if TOKEN_CAP_OVERRIDE < 0:
        return 0
    chars = max(1, len(text or ""))
    cap_sec = min(CAP_SEC_MAX, CAP_SEC_MARGIN + CAP_SEC_FACTOR * CAP_SEC_PER_CHAR * chars)
    return max(24, int(math.ceil(cap_sec * TOKENS_PER_AUDIO_SEC)))


def adaptive_prebuffer_target(base_sec: float, rate: float | None,
                              produced_sec: float, expected_sec: float,
                              max_sec: float | None = None) -> float:
    """本句实际需要的预缓冲（秒）。

    ``rate`` 是首块之后的实测供给率（音频秒/墙秒）：>=1 时不需要额外缓冲；
    低于 1 时按“剩余文本还需多久”补齐缺口，并在 ``max_sec`` 处封顶。
    """
    base = max(0.0, float(base_sec or 0.0))
    if rate is None or not base:
        return base
    remaining = max(0.0, float(expected_sec or 0.0) - float(produced_sec or 0.0))
    effective_rate = rate
    if rate < ADAPTIVE_SLOW_RATE:
        effective_rate = max(0.0, rate - ADAPTIVE_RATE_SAFETY)
    need = remaining * max(0.0, 1.0 - effective_rate) + ADAPTIVE_MARGIN_SEC
    cap = ADAPTIVE_PREBUFFER_MAX_SEC if max_sec is None else max(0.0, max_sec)
    return min(cap, max(base, need))


def max_utterance_sec(text: str) -> float:
    """一句文本允许的最长音频时长（秒）。"""
    expected = 0.4 * max(1, len(text or "")) + 1.5
    return min(RUNAWAY_HARD_SEC, max(RUNAWAY_FLOOR_SEC, RUNAWAY_FACTOR * expected))

# 探测缓存：server_url -> 服务端已注册的音色列表。
# 一个进程只探一次，避免每个新会话都打远端（抖动时会把超时累加到连接时间上）。
_PROBE_CACHE: dict[str, list] = {}


class _FrameWriter:
    """把 16k float32 连续样本切成 20ms 帧推给 avatar。

    维护首帧 start 事件、末尾 end 事件，以及不足一帧尾部的补零送出，
    避免流式解码最后几个样本被丢掉（旧实现尾部残块随句结束一起丢弃）。
    """

    def __init__(self, tts, text: str, textevent: dict, t0: float, mode: str):
        self.tts = tts
        self.text = text
        self.textevent = textevent or {}
        self.t0 = t0
        self.mode = mode
        self.remainder = np.zeros(0, dtype=np.float32)
        self.started = False
        # 是否已经出现过非全零样本。全零前导静音（空响应/坏 WAV）一帧都不送，
        # 避免把“静音”当有效播报；开播后的零块是正常停顿，照常送。
        self.audible = False
        self.finished = False
        self.frames = 0
        self.audio_samples = 0
        self.first_at = None
        self.peak = 0.0

    def write(self, samples: np.ndarray):
        if samples is None or samples.shape[0] == 0:
            return
        peak = float(np.max(np.abs(samples)))
        if not self.audible:
            if peak <= 0.0:
                # 全零音频不是有效帧：不送、不记峰值，让上层按“无音频”降级。
                self.tts._omni_zero_blocks = getattr(
                    self.tts, "_omni_zero_blocks", 0) + 1
                return
            self.audible = True
        self.audio_samples += samples.shape[0]
        self.peak = max(self.peak, peak)
        self.tts._omni_peak = max(getattr(self.tts, "_omni_peak", 0.0), peak)
        if self.remainder.shape[0] > 0:
            samples = np.concatenate([self.remainder, samples])
        chunk = self.tts.chunk
        idx = 0
        total = samples.shape[0]
        # 打断后不再往播放队列里塞帧（flush_talk 已清过队列）。
        while total - idx >= chunk and self.tts.state == State.RUNNING:
            self._put(samples[idx:idx + chunk])
            idx += chunk
        self.remainder = samples[idx:]

    def _put(self, frame: np.ndarray):
        ep = {}
        if not self.started:
            ep = {"status": "start", "text": self.text}
            self.started = True
            self.first_at = time.perf_counter()
            logger.info(
                "OmniTTS first sound: +%.2fs from request (mode=%s)",
                self.first_at - self.t0, self.mode,
            )
            trace.event("tts_first_sound",
                        trace_id=self.textevent.get("_trace_id"),
                        turn_id=self.textevent.get("_turn_id"),
                        kind=self.textevent.get("kind"), text=self.text)
            trace.set_current_line(self.textevent.get("_trace_id"),
                                   self.textevent.get("_turn_id"))
        ep.update(self.textevent)
        self.tts.parent.put_audio_frame(frame, ep)
        self.tts._omni_spoke = True
        self.frames += 1

    def finish(self):
        if self.finished:
            return
        self.finished = True
        # 一帧都没送（全零音频/首声前被插话/首声前失败）：不发只有 end
        # 没有 start 的孤立事件。
        if not self.started:
            return
        # 尾部不足一帧：补零成整帧送出，尾部样本不丢；打断时不补。
        if self.remainder.shape[0] > 0 and self.tts.state == State.RUNNING:
            rest = self.remainder
            self.remainder = np.zeros(0, dtype=np.float32)
            self._put(np.pad(rest, (0, self.tts.chunk - rest.shape[0])))
        ep = {"status": "end", "text": self.text}
        ep.update(self.textevent)
        self.tts.parent.put_audio_frame(
            np.zeros(self.tts.chunk, dtype=np.float32), ep
        )


def _resolve_voice(opt) -> str:
    """从 opt 里取出必填音色；空值/占位值直接抛 RuntimeError（本地早失败）。"""
    raw = getattr(opt, "REF_FILE", "")
    voice = voice_guard.clean_voice(raw)
    if voice:
        return voice
    raise RuntimeError(
        "OmniTTS 音色配置不可用：REF_FILE="
        f"{str(raw or '').strip()!r}。请把它设成一个真实注册的音色（会议默认 zh_meet_m01）；"
        "占位值 default / vivian 会被 150 的 TTS 当成不支持音色并打崩引擎。"
    )


@register("tts", "omnitts")
class OmniTTS(BaseTTS):
    """TTS client that talks to a vLLM Omni server via OpenAI-compatible API."""

    def __init__(self, opt, parent):
        super().__init__(opt, parent)

        # ── required ──────────────────────────────────────────
        self.server_url = opt.TTS_SERVER.rstrip("/")       # e.g. http://127.0.0.1:8091
        # 音色必须是真实注册过的名字。旧实现 `opt.REF_FILE or "default"` 会在配置
        # 缺失时下发占位音色，vllm-omni 对空/占位 voice 会落到默认 vivian，而 Base
        # 模型没有 vivian → 引擎 EngineDead（2026-12-13 线上事故）。这里直接本地拒绝。
        self.voice = _resolve_voice(opt)
        #self.ref_text = opt.REF_TEXT or ""                  # reference transcript (for Base mode)

        # ── optional, configurable via opt ────────────────────
        # self.model = getattr(opt, "omni_tts_model",
        #                      "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice")
        self.language = getattr(opt, "omni_tts_language", "Auto")
        self.speed = float(getattr(opt, "omni_tts_speed", 1.0))
        self.response_format = getattr(opt, "omni_tts_format", "wav")
        self.task_type = getattr(opt, "omni_tts_task_type", "CustomVoice")
        self.instructions = getattr(opt, "omni_tts_instructions", "")
        self.src_sr = int(getattr(opt, "omni_tts_src_sr", DEFAULT_SRC_SR))
        # 预缓冲阈值（秒）：>0 时先攒够该时长音频再开始连续送帧。
        configured_prebuffer = float(getattr(opt, "omni_tts_prebuffer_sec", 0) or 0)
        # 0 仍是“关闭缓冲”的显式开关；只有 0 < prebuffer < floor 才夹紧。
        if 0 < configured_prebuffer < PREBUFFER_FLOOR_SEC:
            logger.warning(
                "OmniTTS prebuffer %.2fs below floor %.2fs; clamped "
                "(set OMNI_TTS_PREBUFFER_FLOOR_SEC=0 to allow smaller)",
                configured_prebuffer, PREBUFFER_FLOOR_SEC)
            configured_prebuffer = PREBUFFER_FLOOR_SEC
        # Keep the configured value as the base: per-sentence voice overrides
        # (tts.ref_file) must not inherit a previous slow voice's clamped value.
        self._configured_prebuffer = configured_prebuffer
        self._slow_prebuffer_warned = False
        self.prebuffer_sec = self._effective_prebuffer(str(self.voice or "").strip())
        # 服务端首个 codec chunk 帧数：>0 时随请求体下发，缩短首包时间。
        self.initial_frames = int(
            getattr(opt, "omni_tts_initial_codec_chunk_frames", 0) or 0
        )
        # omnitts 失败时切到已验证的 kuntai 链（150→商汤→Edge），不留静音单点。
        self.fallback = None
        self._omni_failed = False
        self._omni_spoke = False
        self._omni_peak = 0.0
        self._omni_zero_blocks = 0
        self._omni_down_until = 0.0

        logger.info(
            f"OmniTTS init: server={self.server_url}, "
            f"voice={self.voice}, src_sr={self.src_sr}"
        )
        # 启动预检：服务不可达或音色未注册时大声记日志，避免“画面在动但没声”。
        # 每个新会话都会新建一个 OmniTTS；探测结果按 server_url 缓存，
        # 否则语音服务一抖动，每次连接都要白等 2s(health) + 3s(voices) 超时。
        names = _PROBE_CACHE.get(self.server_url)
        if names is None:
            try:
                health = requests.get(f"{self.server_url}/health", timeout=2)
                logger.info("OmniTTS health: %s", health.status_code)
                if health.status_code != 200:
                    logger.error("OmniTTS 服务健康检查失败: HTTP %s", health.status_code)
                else:
                    voices = requests.get(f"{self.server_url}/v1/audio/voices", timeout=3).json()
                    names = voices.get("voices") or []
                    _PROBE_CACHE[self.server_url] = names
            except Exception as e:  # noqa: BLE001
                logger.error("OmniTTS 服务不可达 %s: %s", self.server_url, e)
        if names is not None:
            if names and self.voice not in names:
                # 音色没注册就不要继续跑：只要把请求打到引擎，服务端就会回落到
                # 默认 vivian 并让 EngineCore 致命退出（整条 TTS 一起挂）。
                raise RuntimeError(
                    f"OmniTTS 音色 {self.voice!r} 未在 {self.server_url} 注册；"
                    f"可用音色示例：{names[:6]}。"
                    "请先跑 scripts/seed_voices_8002.py 补齐音色库，或改 config.yaml 的 REF_FILE。"
                )
            logger.info("OmniTTS 音色可用: %s", self.voice)

    # ── main entry ────────────────────────────────────────────

    def flush_talk(self):
        # 打断必须传到兜底链：omni 挂掉后整句由 KuntaiTTS 播，若它收不到
        # flush_talk，用户打断后仍会把当前句播完。
        super().flush_talk()
        if self.fallback is not None:
            self.fallback.flush_talk()

    def reset_failover(self):
        """操作员显式重试本句时立刻重新尝试主链，不必等满 60s 冷却（#923）。"""
        self._omni_down_until = 0.0
        fb = getattr(self, "fallback", None)
        if fb is not None and callable(getattr(fb, "reset_failover", None)):
            fb.reset_failover()

    def txt_to_audio(self, msg: tuple[str, dict]):
        """Live TTS entry: mark the GPU/stream window for background pre-warmers."""
        from tts import activity
        with activity.live_tts():
            return self._txt_to_audio(msg)

    def _txt_to_audio(self, msg: tuple[str, dict]):
        text, textevent = msg
        text = (text or "").strip()
        if not has_pronounceable_text(text):
            logger.info("OmniTTS skip non-speech text: %r", text[:20])
            return

        # per-message overrides (from datainfo / avatar config)
        tts_cfg = textevent.get("tts", {})
        # 逐句覆盖允许，但空/占位值必须回退到实例音色，绝不下发空 voice。
        voice = voice_guard.clean_voice(tts_cfg.get("ref_file")) or self.voice
        # ref_text = tts_cfg.get("ref_text", self.ref_text)
        language = tts_cfg.get("language", self.language)
        speed = float(tts_cfg.get("speed", self.speed))
        instructions = tts_cfg.get("instructions", self.instructions)
        # model = tts_cfg.get("model", self.model)
        task_type = tts_cfg.get("task_type", self.task_type)

        # 冷却期内直接走兜底，避免每一句都先等一次失败。
        if self._omni_down_until > time.time():
            self._use_fallback(msg)
            return

        self._omni_failed = False
        self._omni_spoke = False
        self._omni_peak = 0.0
        self._omni_zero_blocks = 0
        slow_fallback = None
        try:
            self.stream_tts(
                self._synthesize(
                    text=text,
                    voice=voice,
                    language=language,
                    speed=speed,
                    instructions=instructions,
                    task_type=task_type,
                ),
                msg,
            )
        except SlowSupplyFallback as exc:
            slow_fallback = str(exc)
            self._omni_failed = True
            logger.warning("OmniTTS slow supply (%s); degrading before first sound",
                           slow_fallback)
        except Exception:
            # 解码/下游异常也要进兜底判定，不能把整句静音吞掉。
            # 但网络层异常已经在 _synthesize 里被捕获置 _omni_failed，
            # 生成器会正常收尾：这里不能把“网络失败后 stream_tts 已按
            # 失败路径处理”再当成新异常重放，否则缓冲丢弃逻辑被跳过。
            logger.exception("OmniTTS stream failed")
            self._omni_failed = True

        if (not self._omni_failed and not self._omni_spoke
                and self.state == State.RUNNING):
            # HTTP 200 但解不出可播帧：空 WAV/极短包/全零音频。全零样本一帧都
            # 不播（_FrameWriter 拦截），一律按失败走兜底，不能静默当播报成功。
            if getattr(self, "_omni_zero_blocks", 0) > 0:
                logger.error("OmniTTS produced no playable audio (only silent frames)")
                tts_status.mark_error("语音只输出了静音")
            else:
                logger.error("OmniTTS produced no playable audio")
                tts_status.mark_error("语音未产出可播放音频")
            self._omni_failed = True

        if not self._omni_failed:
            if tts_status.is_audible_peak(self._omni_peak):
                # 主链已吐出可听帧，清空旧错误。
                tts_status.mark_ok()
            elif self._omni_spoke:
                # 送出的帧全部不可听（近静音）：不当成功播报，也不再继续当有效帧。
                logger.warning("OmniTTS produced silent audio (peak=%.4f)",
                               self._omni_peak)
                tts_status.mark_error("语音只输出了静音")
                self._omni_failed = True
            else:
                # 一帧未送且没失败：首声前被插话/换会话打断。不是静音故障，
                # 不报错、不冷却兜底（否则后续句会被错误降级）。
                logger.info("OmniTTS interrupted before first sound; nothing played")
            return
        if slow_fallback is not None:
            if self.state != State.RUNNING:
                return
            if self._omni_spoke:
                return
            # 先试本地 ZipVoice sidecar：同声线克隆、不触发换音色闸门；
            # 只有它首帧前不可用才继续走云端兜底（换音色需门禁）。
            from tts import zipvoice
            if zipvoice.sidecar_url():
                outcome = zipvoice.speak(
                    self.parent, msg,
                    state_ok=lambda: self.state == State.RUNNING,
                    chunk=self.chunk, sample_rate=16000,
                )
                if outcome in ("done", "partial"):
                    self._omni_spoke = True
                    if outcome == "done":
                        tts_status.mark_ok()
                    else:
                        tts_status.mark_error(
                            "8002 供给低于实时（%s），ZipVoice 兜底中途失败"
                            % slow_fallback)
                    logger.warning(
                        "OmniTTS slow supply (%s); served by ZipVoice (%s)",
                        slow_fallback, outcome)
                    return
                if outcome == "interrupted" or self.state != State.RUNNING:
                    return
            tts_status.mark_error("8002 供给低于实时（%s），已触发降级" % slow_fallback)
            self._use_fallback(msg)
            return
        # 服务失败后冷却 60s，期间不再让每句都付一次超时。
        self._omni_down_until = time.time() + FAILOVER_COOLDOWN
        if self.state != State.RUNNING:
            return  # 已被打断，不再补播
        if self._omni_spoke:
            # 已经播了一部分：整句重放会变成“同一句说两遍”，只补 end。
            logger.warning("OmniTTS failed mid-sentence; stop without replaying")
            return
        logger.warning("OmniTTS failed before any audio; switching to fallback")
        self._use_fallback(msg)
        # 兜底成功由 kuntai 内部 mark_ok 清空（last_error=None 即成功）；兜底
        # 也失败时由它自己写具体错误（含“主语音与兜底全部失败”）。旧写法在
        # last_error 为 None（=成功）时还补一条“全部失败”，会把成功兜底误报。

    def _voice_switch_reason(self) -> str:
        from tts import status as tts_status
        return "8002 OmniTTS 不可用：%s" % (tts_status.last_error() or "无音频")

    def _use_fallback(self, msg: tuple[str, dict]):
        # 换音色必须由操作者确认：这一层（omnitts -> kuntai）是真正的降级边界，
        # 一旦放行，主持人的声音就换人了。kuntai 内部那层闸只覆盖它自己的主音色。
        if msg[1].get("tts", {}).get("hold_opening_voice") is True:
            tts_status.mark_error("开场音色不可用，本句未播。请检查音色后再播。")
            return
        req_voice = str(msg[1].get("tts", {}).get("ref_file") or getattr(self.opt, "REF_FILE", "") or "")
        reason = self._voice_switch_reason()
        if not voice_switch.get_gate().allow(reason):
            logger.warning("[TTS] voice switch not allowed; sentence dropped (omni -> fallback blocked)")
            tts_status.mark_error("主音色不可用，按当前策略保持原音色，本句未播")
            tts_status.mark_fallback("tts_voice_switch", reason=reason + "（已阻止换音色，本句未播）",
                                     primary="omnitts", fallback="blocked",
                                     requested_voice=req_voice, status="deny", degraded=True)
            return
        try:
            tts_status.mark_fallback("tts_degrade", reason=reason,
                                     primary="omnitts", fallback="kuntai_chain",
                                     requested_voice=req_voice, status="degraded", degraded=True)
            if self.fallback is None:
                from .kuntai import KuntaiTTS
                self.fallback = KuntaiTTS(self.opt, self.parent)
                logger.warning("OmniTTS 不可用，已切到 kuntai 兜底链（150→商汤→Edge）")
            # 兜底合成沿用当前打断状态：state=PAUSE 时不能再出声。
            self.fallback.state = self.state
            self.fallback.txt_to_audio(msg)
        except Exception:
            logger.exception("OmniTTS 兜底合成失败")

    # ── API call ──────────────────────────────────────────────

    def _synthesize(
        self,
        text: str,
        voice: str,
        language: str,
        speed: float,
        instructions: str,
        task_type: str,
    ) -> Iterator[bytes]:
        """
        Call POST /v1/audio/speech and yield raw PCM chunks.
        """
        url = f"{self.server_url}/v1/audio/speech"
        # 最后一道闸：请求体里的 voice 绝不能为空或占位值（否则打崩 150 引擎）。
        voice = voice_guard.require_voice(voice, source="tts.ref_file")

        body = {
            "input": text,
            "voice": voice,
            "response_format": self.response_format,
            "speed": speed,
            "language": language,
            "task_type": task_type,
            "stream": True,
            "stream_format": "audio",
        }
        if instructions:
            body["instructions"] = instructions
        if self.initial_frames > 0:
            body["initial_codec_chunk_frames"] = self.initial_frames
        # 服务端限长：避免 12Hz codec 退化时生成数分钟音频（曾出现 24 字→321s）。
        token_cap = server_token_cap(text)
        if token_cap > 0:
            body["max_new_tokens"] = token_cap
        # if ref_text:
        #     body["ref_text"] = ref_text

        start = time.perf_counter()
        logger.info(f"OmniTTS POST {url} voice={voice} text={text[:60]}... "
                    f"max_new_tokens={token_cap}")

        res = None
        try:
            res = requests.post(
                url,
                json=body,
                stream=True,
                headers={"Content-Type": "application/json"},
                # 旧值 timeout=120 让首包最多等两分钟；这里把连接和块间读取都限住，
                # 超时立即走兜底而不是静默卡住 TTS 线程。
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
            )

            if res.status_code != 200:
                logger.error("OmniTTS server error: HTTP %s %s",
                             res.status_code, res.text[:200])
                self._omni_failed = True
                return

            first = True
            got_audio = False
            for chunk in res.iter_content(chunk_size=None):
                if not chunk:
                    continue
                got_audio = True
                if first:
                    end = time.perf_counter()
                    logger.info(f"OmniTTS first chunk latency: {end - start:.2f}s")
                    first = False
                if self.state != State.RUNNING:
                    # 被打断：停止继续读远端流，尽快让下一句开始。
                    logger.info("OmniTTS interrupted; stop reading stream")
                    break
                yield chunk
            if not got_audio:
                # HTTP 200 但零字节：不能当作“已经播完”，否则整句静音。
                # 首声前被插话时同样零字节，但那是打断，不是服务故障。
                if getattr(self, "state", State.RUNNING) == State.RUNNING:
                    logger.error("OmniTTS returned no audio bytes")
                    self._omni_failed = True
                else:
                    logger.info("OmniTTS interrupted before first byte; no failure")

        except requests.exceptions.Timeout:
            if getattr(self, "state", State.RUNNING) == State.RUNNING:
                logger.error("OmniTTS request timeout (connect=%ss read=%ss)",
                             CONNECT_TIMEOUT, READ_TIMEOUT)
                self._omni_failed = True
            else:
                logger.info("OmniTTS interrupted; read timeout ignored")
        except Exception as e:  # noqa: BLE001
            if getattr(self, "state", State.RUNNING) == State.RUNNING:
                logger.exception("OmniTTS synthesize error")
                self._omni_failed = True
            else:
                logger.info("OmniTTS interrupted; stream error ignored: %s", e)
        finally:
            # stream=True 的响应必须显式关闭，否则提前返回/超时会漏连接。
            if res is not None:
                try:
                    res.close()
                except Exception:
                    logger.debug("OmniTTS response close failed", exc_info=True)

    # ========================== 流式音频处理 ==========================

    def _effective_prebuffer(self, voice: str) -> float:
        """慢音色（供给 <1.0x）用更大预缓冲；0 仍表示显式关闭缓冲。"""
        prebuffer = getattr(self, "_configured_prebuffer", None)
        if prebuffer is None:
            prebuffer = getattr(self, "prebuffer_sec", 0.0)
        if (0 < prebuffer < SLOW_VOICE_PREBUFFER_SEC
                and str(voice or "").strip() in SLOW_VOICES):
            if not getattr(self, "_slow_prebuffer_warned", False):
                logger.warning(
                    "OmniTTS slow voice %r: prebuffer %.2fs -> %.2fs "
                    "(measured supply below realtime; slower onset, no gaps)",
                    voice, prebuffer, SLOW_VOICE_PREBUFFER_SEC)
                self._slow_prebuffer_warned = True
            return SLOW_VOICE_PREBUFFER_SEC
        return prebuffer

    def _buffering_enabled(self, text: str) -> bool:
        """是否启用句内缓冲。OMNI_TTS_BUFFERED=0 或 prebuffer<=0 时走旧流式路径。"""
        if not BUFFERED_MODE:
            return False
        if self.prebuffer_sec <= 0:
            # 未配置预缓冲：保持旧“边收边喂”，不引入新的首声等待。
            return False
        if len(text) > MAX_INPUT_CHARS:
            logger.warning(
                "OmniTTS text too long (%d chars > %d); streaming instead "
                "of full-sentence buffering", len(text), MAX_INPUT_CHARS,
            )
            return False
        return True

    @staticmethod
    def _wav_header_info(chunk: bytes):
        """解析（可能还在到达中的）WAV 头，返回 (fmt, data_off, data_size)。

        fmt = (encoding, channels, rate, block_align, bits)。按块结构走，
        不用 RIFF/data 声明的长度做截断依据：流式 WAV 的 data 长度常是
        0xFFFFFFFF 或 0，只能按实际到达字节解码。头还定位不到 data 时返回
        None（调用方继续攒）。
        """
        if len(chunk) < 12 or chunk[:4] != b"RIFF" or chunk[8:12] != b"WAVE":
            return None
        fmt = None
        pos = 12
        while pos + 8 <= len(chunk):
            kind = chunk[pos:pos + 4]
            size = int.from_bytes(chunk[pos + 4:pos + 8], "little")
            body = pos + 8
            if kind == b"fmt ":
                if len(chunk) < body + 16:
                    return None
                enc, ch, rate, _avg, align, bits = struct.unpack_from(
                    "<HHIIHH", chunk, body)
                fmt = (enc, ch, rate, align, bits)
            elif kind == b"data":
                if fmt is None:
                    return None
                return fmt, body, size
            if size in (0, 0xFFFFFFFF):
                return None  # 未知/空长度块之后无法继续走，视为头未完整
            pos = body + size + (size % 2)
        return None

    @staticmethod
    def _decode_pcm(raw: bytes, fmt) -> tuple[np.ndarray, int]:
        """按 WAV fmt 把整帧对齐的字节解成 float32 [-1,1]。

        返回（样本, 已消费字节数）。尾部不足一帧的字节留给调用方，下一块补上；
        对不支持/未知布局退化为 int16（记录警告），绝不按声明长度补零。
        """
        enc, channels, bits = int(fmt[0]), max(1, int(fmt[1])), int(fmt[4])
        if enc == 1 and bits in (8, 16, 24, 32):
            width = bits // 8
        elif enc == 3 and bits in (32, 64):
            width = bits // 8
        else:
            width = 2
            logger.warning("OmniTTS: unsupported WAV layout enc=%s bits=%s; "
                           "decoding as int16", enc, bits)
        frame = width * channels
        usable = (len(raw) // frame) * frame
        raw = raw[:usable]
        if usable <= 0:
            return np.zeros(0, dtype=np.float32), 0
        if enc == 3 and bits == 32:
            stream = np.frombuffer(raw, dtype="<f4").astype(np.float32)
        elif enc == 3 and bits == 64:
            stream = np.frombuffer(raw, dtype="<f8").astype(np.float32)
        elif enc == 1 and bits == 8:
            stream = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
                      - 128.0) / 128.0
        elif enc == 1 and bits == 24:
            b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
            v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
            v = np.where(v >= 0x800000, v - 0x1000000, v)
            stream = v.astype(np.float32) / 8388608.0
        elif enc == 1 and bits == 32:
            stream = (np.frombuffer(raw, dtype="<i4").astype(np.float32)
                      / 2147483648.0)
        else:
            stream = (np.frombuffer(raw, dtype="<i2").astype(np.float32)
                      / 32768.0)
        if channels > 1:
            stream = stream.reshape(-1, channels)[:, 0]
        return stream, usable

    def _iter_pcm16k(self, audio_stream) -> Iterator[np.ndarray]:
        """把网络字节流解码成 16k float32 样本块（每句独立状态）。

        自动检测 WAV/PCM：首块若为 WAV 则按头里的 fmt 解 PCM（流式 WAV 的
        data 长度常是 0xFFFFFFFF/0，一律按实际到达字节解到 EOF）；否则按
        int16 裸 PCM 处理。输出采样率与项目标准 16kHz 不同时重采样。
        碎块先攒够 RESAMPLE_BLOCK 再重采样，避免块边界丢样本/改变时长。
        """
        src_pending = np.zeros(0, dtype=np.float32)  # 源采样率下待重采样的残块
        pcm_carry = b""                               # 未对齐到整帧的残块
        bare_fmt = (1, 1, self.src_sr, 2, 16)         # 裸 PCM 按 int16
        wav_fmt = None                                # WAV 头声明的真实格式
        src_rate = self.src_sr
        # 格式判定：HTTP 分包可能让首块不足 4 字节，WAV 头也可能被拆开。
        # 先攒到能判定格式/WAV 头完整（含 data 标记）再解码，避免把半截头当 PCM。
        header_pending = b""
        wav_mode = None
        wav_header_ready = False
        wav_decoded = False

        for chunk in audio_stream:
            if chunk is None or len(chunk) == 0:
                continue

            if wav_mode is None or (wav_mode and not wav_decoded and not wav_header_ready):
                header_pending += chunk
                if wav_mode is None:
                    if len(header_pending) < 4:
                        continue  # 还不足以判断格式
                    wav_mode = header_pending[:4] == b"RIFF"
                    if not wav_mode:
                        wav_header_ready = True
                if wav_mode and not wav_header_ready:
                    if self._wav_header_info(header_pending) is not None:
                        wav_header_ready = True
                    elif len(header_pending) < WAV_HEADER_MAX:
                        continue  # WAV 头还没收全
                    else:
                        # 头里没有可走的 fmt/data 块：当裸 PCM 处理，不丢整条流。
                        logger.warning(
                            "OmniTTS: WAV header unparsable in %d bytes; "
                            "decoding stream as bare PCM", len(header_pending))
                        wav_mode = False
                        wav_header_ready = True
                if not wav_header_ready:
                    continue
                chunk = header_pending
                header_pending = b""

            from_header = False
            if wav_mode and not wav_decoded:
                info = self._wav_header_info(chunk)
                if info is None:
                    logger.warning("OmniTTS: WAV header not walkable; "
                                   "decoding stream as bare PCM")
                    wav_mode = False
                else:
                    wav_fmt, data_off, declared = info
                    # 流式 WAV 的 data 长度常是 0xFFFFFFFF/0：只按实际字节解，
                    # 不用声明长度/文件长度截断，也不用整包 soundfile 猜格式。
                    stream, consumed = self._decode_pcm(chunk[data_off:], wav_fmt)
                    pcm_carry = chunk[data_off + consumed:]
                    src_rate = int(wav_fmt[2]) or self.src_sr
                    wav_decoded = True
                    from_header = True
                    logger.info(
                        "OmniTTS: WAV streamed, sr=%d, enc=%s, channels=%s, "
                        "bits=%s, data_size=%s, first_frames=%d",
                        src_rate, wav_fmt[0], wav_fmt[1], wav_fmt[4],
                        "stream" if declared in (0, 0xFFFFFFFF) else declared,
                        len(stream))

            if (wav_mode and wav_decoded and not from_header) or not wav_mode:
                # 头之后的块 / 非 WAV 裸 PCM：整块按已知 fmt（或 int16）解。
                fmt = wav_fmt if (wav_mode and wav_decoded) else bare_fmt
                raw = pcm_carry + chunk
                stream, consumed = self._decode_pcm(raw, fmt)
                pcm_carry = raw[consumed:]

            if stream.shape[0] == 0:
                continue

            if src_rate != self.sample_rate:
                if src_pending.shape[0] == 0 and stream.shape[0] >= RESAMPLE_BLOCK:
                    # 正常网络块：沿用原行为整块重采样，首包不额外等待。
                    yield resampy.resample(
                        x=stream, sr_orig=src_rate, sr_new=self.sample_rate
                    )
                else:
                    # 碎块先攒够再重采样，避免块边界丢样本/改变时长。
                    src_pending = np.concatenate([src_pending, stream])
                    while src_pending.shape[0] >= RESAMPLE_BLOCK:
                        block = src_pending[:RESAMPLE_BLOCK]
                        src_pending = src_pending[RESAMPLE_BLOCK:]
                        yield resampy.resample(
                            x=block, sr_orig=src_rate, sr_new=self.sample_rate
                        )
                continue

            yield stream

        if src_pending.shape[0] >= 2:
            yield resampy.resample(
                x=src_pending, sr_orig=src_rate, sr_new=self.sample_rate
            )

    def stream_tts(self, audio_stream, msg: tuple[str, dict]):
        """把 TTS 字节流按 20ms 帧推送给父级 avatar。

        配置 omni_tts_prebuffer_sec>0 时先攒够该时长音频再连续送帧，之后
        边收边喂：句内不会因常规网络供应抖动出现静音；服务持续慢于实时时
        仍可能欠载（有限缓冲不是无限保障）。缓冲达到上限
        （OMNI_TTS_BUFFER_MAX_SEC）或等待超时（OMNI_TTS_BUFFER_MAX_WAIT）
        后转为边收边喂，内存与首声等待都有界。
        prebuffer=0 / OMNI_TTS_BUFFERED=0 时保持旧的“每收到一块就喂”模式。
        首声延迟、缓冲时长与总耗时每次都记日志，便于对比代价。
        """
        text, textevent = msg
        t0 = time.perf_counter()
        mode = "buffered" if self._buffering_enabled(text) else "stream"
        # 长自定义句（尤其自定义开场）必须等首块后的真实供给率样本再决定
        # 预缓冲大小；否则首包突发会让基础阈值先触发，随后慢供给导致句内卡顿。
        line_kind = str((textevent or {}).get("kind") or "")
        long_line = mode == "buffered" and (
            len(text) >= 60 or line_kind in ("opening", "closing"))
        writer = _FrameWriter(self, caption_text(text, textevent), textevent, t0, mode)
        buf: list[np.ndarray] | None = [] if mode == "buffered" else None
        buffered_samples = 0
        cap_samples = int(BUFFER_MAX_SEC * self.sample_rate) if BUFFER_MAX_SEC > 0 else 0
        # 预缓冲阈值（16k 样本数）：慢音色用更大的有效值，0 保持关闭缓冲。
        tts_cfg = textevent.get("tts") if isinstance(textevent.get("tts"), dict) else {}
        effective_voice = str(tts_cfg.get("ref_file") or self.voice or "")
        effective_prebuffer = self._effective_prebuffer(effective_voice)
        prebuffer_samples = int(effective_prebuffer * 16000) if effective_prebuffer > 0 else 0
        # 自适应预缓冲：target 先等于配置值（+渲染前瞻）；首块之后按实测供给率
        # + 剩余文本量抬高（上限 ADAPTIVE_PREBUFFER_MAX_SEC），快供给时不变。
        base_prebuffer = effective_prebuffer
        if prebuffer_samples and RENDER_LEAD_SEC > 0:
            supply_ratio = None
            if RENDER_LEAD_ADAPTIVE:
                getter = getattr(self.parent, "render_supply_ratio", None)
                if callable(getter):
                    try:
                        supply_ratio = getter()
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("render_supply_ratio failed: %s", exc)
                        supply_ratio = None
            lead = effective_render_lead(RENDER_LEAD_SEC, supply_ratio)
            if lead > 0:
                base_prebuffer = effective_prebuffer + lead
        if prebuffer_samples:
            base_prebuffer += long_stream_prebuffer_extra(text)
        target_samples = (int(base_prebuffer * 16000)
                          if prebuffer_samples else 0)
        expected_sec = min(120.0, ADAPTIVE_EXPECT_SEC_PER_CHAR * max(1, len(text)) + 0.6)
        produced_sec = 0.0
        produced_total = 0.0
        first_block_at: float | None = None
        first_block_audio = 0.0
        rate_est: float | None = None
        wait_limit = max(BUFFER_MAX_WAIT, 35.0) if long_line else BUFFER_MAX_WAIT
        deadline = t0 + wait_limit if wait_limit > 0 else float("inf")
        prefill_sec = 0.0  # 首帧前已缓冲的音频时长（缓冲代价的可观测值）
        interrupted = False
        runaway = False
        limit_sec = max_utterance_sec(text)
        limit_samples = int(limit_sec * self.sample_rate)
        total_samples = 0
        prerender = getattr(self.parent, "prerender_tts_start", None)

        def flush_buffer(reason: str):
            nonlocal buf, buffered_samples, prefill_sec
            if not buf:
                buf = None
                return
            samples = np.concatenate(buf) if len(buf) > 1 else buf[0]
            buf = None
            prefill_sec = buffered_samples / self.sample_rate
            buffered_samples = 0
            logger.info(
                "OmniTTS buffer flush: audio=%.2fs, waited=%.2fs "
                "(%s, prebuffer=%.2fs, target=%.2fs, supply=%s)",
                prefill_sec, time.perf_counter() - t0, reason, effective_prebuffer,
                target_samples / 16000.0,
                "n/a" if rate_est is None else "%.2fx" % rate_est,
            )
            writer.write(samples)

        def log_done(note: str = ""):
            logger.info(
                "OmniTTS stream done: mode=%s, wall=%.2fs, first_sound=%s, "
                "buffered=%.2fs, audio=%.2fs, frames=%d%s",
                mode, time.perf_counter() - t0,
                "none" if writer.first_at is None else f"{writer.first_at - t0:.2f}s",
                prefill_sec, writer.audio_samples / self.sample_rate, writer.frames,
                note,
            )

        try:
            for block in self._iter_pcm16k(audio_stream):
                if self.state != State.RUNNING:
                    interrupted = True
                    break
                total_samples += int(block.shape[0])
                if total_samples > limit_samples:
                    runaway = True
                    logger.error(
                        "OmniTTS runaway guard: %d chars produced >%.1fs audio "
                        "(limit %.1fs); truncating sentence",
                        len(text), total_samples / self.sample_rate, limit_sec,
                    )
                    break
                if buf is not None:
                    buf.append(block)
                    buffered_samples += block.shape[0]
                    produced_total += block.shape[0] / 16000.0
                    now = time.perf_counter()
                    produced_sec = produced_total
                    if first_block_at is None:
                        first_block_at = now
                        first_block_audio = produced_sec
                    elif (target_samples
                          and now - first_block_at >= ADAPTIVE_RATE_MIN_SEC
                          and produced_sec - first_block_audio >= 0.3):
                        # 用“首块之后”的供给率，避免把首包 TTFB 误算成低速率。
                        rate_est = ((produced_sec - first_block_audio)
                                    / (now - first_block_at))
                        target_sec = adaptive_prebuffer_target(
                            base_prebuffer, rate_est, produced_sec, expected_sec)
                        target_samples = int(target_sec * 16000)
                        if (SLOW_FALLBACK_ENABLED and buf is not None
                                and writer.first_at is None
                                and projected_underrun(
                                    rate_est, produced_sec,
                                    min(expected_sec,
                                        0.22 * max(1, len(text)) + 1.0),
                                    base_prebuffer, SLOW_FALLBACK_MARGIN)):
                            logger.warning(
                                "OmniTTS slow supply %.2fx before first sound "
                                "(produced=%.2fs, buffer=%.2fs); fallback",
                                rate_est, produced_sec, base_prebuffer)
                            raise SlowSupplyFallback("%.2fx" % rate_est)
                    # Start the first picture as soon as the first cut is available,
                    # before the prebuffer flush.  The flush can otherwise win the
                    # race and the preview is never called.
                    if prerender is not None:
                        textevent["_remote_prebuffer_samples"] = target_samples
                        t_prerender = time.perf_counter()
                        try:
                            done = prerender(buf, buffered_samples, textevent)
                        except Exception:
                            logger.exception("OmniTTS first-frame preview failed; normal render")
                            done = True
                        blocked_ms = (time.perf_counter() - t_prerender) * 1000.0
                        if blocked_ms > 100.0:
                            logger.warning(
                                "OmniTTS prerender blocked TTS thread %.0fms; "
                                "check prerender_tts_start is non-blocking", blocked_ms)
                        if done:
                            prerender = None
                    observed_supply = rate_est is not None or (
                        first_block_at is not None and now - first_block_at >= ADAPTIVE_RATE_MIN_SEC)
                    if target_samples and buffered_samples >= target_samples and (not long_line or observed_supply):
                        # 攒够预缓冲时长即连续送帧，后续按流式追加。
                        # 长自定义句首块未观测够 ADAPTIVE_RATE_MIN_SEC 时先不冲，
                        # 避免“首包突发→按基础阈值开播→慢供给欠载卡顿”。
                        flush_buffer("prebuffer")
                    elif cap_samples and buffered_samples >= cap_samples:
                        # 超长句子：先喂已有缓冲，剩余边收边喂（可能再出现空档，
                        # 但内存有界、不会为了一句把整场拖住）。
                        flush_buffer("cap")
                    elif time.perf_counter() >= deadline:
                        flush_buffer("wait")
                    continue
                writer.write(block)
        except SlowSupplyFallback:
            buf = None
            if writer.started:
                writer.finish()
                log_done(" (slow supply)")
                return
            try:
                audio_stream.close()
            except Exception:
                pass
            raise
        except Exception:
            # 解码/生成器异常：已出声就不整句重播，剩下的缓冲先补出去再结束；
            # 首声前失败则丢弃缓冲，交给上层既有兜底（此时没有已说过的音频）。
            if writer.started:
                logger.warning("OmniTTS decode failed mid-sentence; flush then end")
                if buf is not None:
                    flush_buffer("error")
                writer.finish()
                log_done(" (decode error)")
                return
            logger.warning("OmniTTS decode failed before first sound; fallback")
            raise
        if self.state != State.RUNNING:
            interrupted = True
        if interrupted:
            # 打断：未播的缓冲直接丢弃；已出声的只补 end，不再补样本。
            logger.info(
                "OmniTTS interrupted; dropped %.2fs buffered audio",
                buffered_samples / self.sample_rate,
            )
            if writer.started:
                writer.finish()
            return
        if buf is not None:
            if self._omni_failed and not writer.started:
                # 首声前失败：缓冲不完整，丢弃后整句走既有兜底（无重播风险）。
                logger.warning(
                    "OmniTTS failed before first sound; dropped %.2fs buffer",
                    buffered_samples / self.sample_rate,
                )
                buf = None
            else:
                flush_buffer("end")
        writer.finish()
        log_done(" (runaway truncated)" if runaway else "")
