"""TTS line tiers, build strategy and first-sound estimates (2026-12-23).

Measured on 150 (HEAD 7272e1d, Qwen3-TTS x-vector ``zh_xt_f_doubao``,
stream=true, initial_codec_chunk_frames=12, render 18830/18831):

* 29 chars / 5.8-6.2 s audio: direct whole TTS 4.0 s + single /render 3.0 s
  = 7.0 s; streaming supply 1.33x realtime (< 1.5x).
* 124 chars / 24.5-25.0 s audio: split-parallel TTS 7.0 s, full clip 10.9 s
  (old serial build 27.9 s); streaming supply 1.51-1.52x, max chunk gap 1.51 s.
* 310 chars / 63 s audio: split-parallel TTS 16.9 s, full clip 20.2 s with the
  tail-chunk fix (old serial build 72.5 s; owner baseline 68.9 s); streaming
  supply 1.575x idle, 1.35x with concurrent load (397-char run, 3.3 s gap).

Streaming-playback decision (revised 2026-12-23): the live OmniTTS path
already streams long lines with adaptive pre-buffering + audio-first render.
On 150, 310 chars over the real live path measured first frame 2.74 s and
0 underrun across 3,248 frames (64.96 s audio); with the +0.8 s extra
pre-buffer on >40-char streamed lines (target 1.92 + 0.8 render lead + 0.8
= 3.52 s) it covers the measured 3.3 s concurrent chunk gap.  Short
lines (<=40 chars, supply 1.33x) still synthesize the whole clip before
playback; lines >40 chars stream live on a cache miss instead of blocking on
a 10-20 s fixed-cache build.  Fixed-cache pre-generation remains available
for agenda/batch warming and is played instantly when already cached.
"""
from __future__ import annotations

import math
import os

#: <= this many chars: synthesize the whole line directly (no split pipeline).
SHORT_LINE_MAX_CHARS = int(os.getenv("KUNYU_TTS_SHORT_LINE_CHARS", "40") or 40)
#: <= this many chars: medium tier; above: extra-long.
MEDIUM_LINE_MAX_CHARS = int(os.getenv("KUNYU_TTS_MEDIUM_LINE_CHARS", "150") or 150)
MIN_STREAM_SUPPLY_RATIO = 1.5
#: Lines longer than this stream live (OmniTTS + audio-first render) on a cache
#: miss; short lines keep whole-clip synthesis.  Default 40 = short tier boundary.
LIVE_STREAM_MIN_CHARS = int(
    os.getenv("KUNYU_TTS_LIVE_STREAM_MIN_CHARS", "40") or 40)
#: Conservative click-to-first-sound estimate for the live streaming path
#: (measured 2.74 s first frame + audio-first render lead).
LIVE_STREAM_FIRST_SOUND_SEC = max(0.0, float(
    os.getenv("KUNYU_TTS_LIVE_FIRST_SOUND_SEC", "4.0") or 4.0))
#: Empirical audio duration per Chinese char (x-vector voice, speed 1.0).
AUDIO_SEC_PER_CHAR = 0.205

def text_chars(text: str) -> int:
    return len((text or "").strip())


def text_tier(text: str) -> str:
    chars = text_chars(text)
    if chars <= SHORT_LINE_MAX_CHARS:
        return "short"
    if chars <= MEDIUM_LINE_MAX_CHARS:
        return "medium"
    return "long"


def use_live_stream(text: str) -> bool:
    """True when an uncached line should stream live instead of waiting for a build."""
    return text_chars(text) > LIVE_STREAM_MIN_CHARS


def live_stream_first_sound_seconds() -> float:
    return _ceil_tenth(LIVE_STREAM_FIRST_SOUND_SEC)


def select_build_strategy(text: str, *, audio_only: bool = False,
                          stream_render: bool = True,
                          split_workers: int = 0) -> str:
    """Pick the fixed-cache build strategy for one line.

    * short (<=40 chars): ``direct`` — whole TTS then one render (or store audio
      only); no split requests, no streaming playback.
    * long (>40): ``split_parallel`` when workers>1, else ``pipeline`` when the
      stream-render pipeline is available; audio-only long lines use
      ``split_audio`` so pre-generation is still fast without render.
    * no ffmpeg/stream pipeline: fall back to ``direct``.
    """
    if text_tier(text) == "short":
        return "direct"
    if audio_only:
        return "split_audio" if split_workers > 1 else "direct"
    if not stream_render:
        return "direct"
    return "split_parallel" if split_workers > 1 else "pipeline"


def estimate_audio_seconds(text: str) -> float:
    return round(text_chars(text) * AUDIO_SEC_PER_CHAR, 2)


def estimate_generation_seconds(text: str, *, audio_only: bool = False,
                                stream_render: bool = True,
                                split_workers: int = 0,
                                render_endpoints: int = 1) -> float:
    """Expected wall-clock seconds until the whole clip is ready to play.

    Linear fits from the 150 measurements; UI uses this to show
    "预计生成约 N 秒" instead of an unexplained wait.  Never used for
    authorization or gating — only display/ordering.
    """
    chars = max(1, text_chars(text))
    audio_s = estimate_audio_seconds(text)
    strategy = select_build_strategy(
        text, audio_only=audio_only, stream_render=stream_render,
        split_workers=split_workers)
    if strategy == "direct":
        tts = 0.5 + 0.64 * audio_s
        if audio_only:
            return round(tts, 1)
        # One /render pass on the primary renderer (~0.44x RTF incl. overhead).
        return round(tts + 0.5 + 0.44 * audio_s, 1)
    if strategy == "split_audio":
        # Measured: 124 chars -> 7.0 s, 310 chars -> 16.9 s (6 workers).
        return round(0.4 + 0.053 * chars, 1)
    # Split-parallel + chunked render, fitted on 124 chars (10.9 s) and
    # 310 chars (20.2 s) with two render endpoints.  One endpoint adds the
    # serial render tail (~0.19 s per audio second).
    est = 4.8 + 0.050 * chars
    if max(1, int(render_endpoints or 1)) < 2:
        est += 0.19 * audio_s
    return round(est, 1)


def streaming_playback_safe(*, supply_ratio: float | None,
                            max_chunk_gap_s: float | None,
                            prebuffer_s: float,
                            underruns: int = 0) -> bool:
    """Gate for "play while generating" streaming playback.

    Strict requirement from 2026-12-23: sustained supply > 1.5x realtime AND
    the pre-buffer covers the largest observed chunk gap with zero underruns.
    Any missing measurement fails closed.
    """
    try:
        supply = float(supply_ratio or 0.0)
        gap = float(max_chunk_gap_s or 0.0)
        prebuffer = float(prebuffer_s or 0.0)
    except (TypeError, ValueError):
        return False
    if underruns != 0:
        return False
    if supply <= MIN_STREAM_SUPPLY_RATIO:
        return False
    return prebuffer > 0 and prebuffer >= gap


def _ceil_tenth(value: float) -> float:
    return math.ceil(max(0.0, float(value)) * 10.0 - 1e-9) / 10.0


def estimate_first_sound_seconds(*, cached: bool = False,
                                 remaining_s: float | None = None,
                                 play_latency_s: float = 0.25,
                                 audio_only: bool = False,
                                 text: str = "",
                                 stream_render: bool = True,
                                 split_workers: int = 0,
                                 render_endpoints: int = 1) -> float:
    """Click-to-first-sound estimate, in seconds (rounded up to 0.1s)."""
    if cached:
        return _ceil_tenth(max(0.0, play_latency_s))
    if remaining_s is not None:
        return _ceil_tenth(max(0.1, float(remaining_s)) + play_latency_s)
    return _ceil_tenth(
        estimate_generation_seconds(
            text, audio_only=audio_only, stream_render=stream_render,
            split_workers=split_workers, render_endpoints=render_endpoints)
        + play_latency_s)
