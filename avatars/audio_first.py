"""Audio-first flags and pure timing helpers for RemoteMuseAvatar.

Kept separate from ``remote_m150_avatar.py`` so the env parsing / video
catch-up policy can be unit-tested without importing torch or the app.

Production defaults are the old path: ``REMOTE_RENDER_AUDIO_FIRST=0``.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

AUDIO_STEP = 0.020          # 20 ms @16k, one BaseAvatar chunk
VIDEO_STEP = 0.040          # 25 fps


def env_on(env, name: str, default: str = "0") -> bool:
    return str(env.get(name, default)).strip().lower() not in (
        "", "0", "false", "off", "no",
    )


def env_float(env, name: str, default: float) -> float:
    raw = env.get(name, default)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float(default)


@dataclass(frozen=True)
class AudioFirstSettings:
    enabled: bool = False
    lookahead_sec: float = 0.25
    video: str = "drop"          # drop | delay
    max_chunk_sec: float = 2.4
    # 首句起点保留：pacer 把首句音频时钟推迟该时长，让首片 render 先到，
    # 避免“音频先出、视频帧追不上”的首帧抖动。0 = 旧行为。
    startup_reserve_sec: float = 0.0

    @classmethod
    def from_env(cls, env=None) -> "AudioFirstSettings":
        env = os.environ if env is None else env
        policy = str(env.get("REMOTE_RENDER_AUDIO_FIRST_VIDEO", "drop")).strip().lower()
        if policy not in ("drop", "delay"):
            policy = "drop"
        return cls(
            enabled=env_on(env, "REMOTE_RENDER_AUDIO_FIRST", "0"),
            lookahead_sec=max(0.0, env_float(env, "REMOTE_RENDER_AUDIO_FIRST_LOOKAHEAD", 0.25)),
            video=policy,
            max_chunk_sec=max(0.0, env_float(env, "REMOTE_RENDER_AUDIO_FIRST_MAX_CHUNK", 2.4)),
            # 上限 1.0s：再长就变成首声明显延迟，收益不足以抵消。
            startup_reserve_sec=min(1.0, max(0.0, env_float(
                env, "REMOTE_RENDER_AUDIO_FIRST_STARTUP_RESERVE", 0.0))),
        )


def should_drop_due(due_at: float, now: float, policy: str,
                    tolerance_sec: float = VIDEO_STEP) -> bool:
    """Queue catch-up: a frame whose audio time already passed is skipped.

    ``delay`` never drops (A/B mode: keep frame 0, accept constant video lag).
    Frames less than one video step late are still shown to avoid stutter.
    """
    if policy != "drop":
        return False
    return due_at < now - tolerance_sec


def should_resync_due(due_at: float, now: float, started: bool,
                      max_lag_sec: float) -> bool:
    """``delay`` 策略的有界追帧：播放开始后，落后音频时钟太多的帧直接丢弃。

    纯 ``delay`` 永不丢帧，视频内容会一直落后音频，听与看的时间差越拉越大；
    纯 ``drop`` 又会在首片渲染超出音频起点时把整句丢光。这里只在“已经出过
    画面”之后、且落后超过 ``max_lag_sec`` 时丢过期帧，让画面重新锚定到音频
    时钟：代价是一次跳帧，而不是持续的声画不同步。
    """
    if not started or max_lag_sec <= 0:
        return False
    return due_at < now - max_lag_sec


def startup_reserve_sec(base_reserve: float, decode_lead: float,
                       long_lead: float, meta=None,
                       long_kinds=(), long_min_chars: int = 60) -> float:
    """First-audio delay before the pacer starts.

    Long scripted/chat lines need an extra render lead: the first chunk is
    rendered before audio starts, but chunk 2/3 render (~1.0s each) would
    otherwise finish after their audio slots, so their leading frames are
    already late.  Short answers keep the small lead so final->audio stays
    inside the release target.
    """
    meta = meta or {}
    kind = str(meta.get("kind") or "")
    text = str(meta.get("text") or "")
    reserve = max(0.0, float(base_reserve or 0.0),
                  float(decode_lead or 0.0))
    if kind in tuple(long_kinds) or len(text) >= max(1, int(long_min_chars)):
        reserve = max(reserve, float(long_lead or 0.0))
    return reserve


def frame_due_at(t0: float | None, start_step: int, frame_index: int,
                 now: float, fps: int = 25) -> float:
    """Wall-clock time at which video frame ``frame_index`` should be shown.

    25 fps => 2 audio steps per frame (historical); 30 fps => 33.3 ms.
    """
    if t0 is None:
        return now
    return t0 + start_step * AUDIO_STEP + frame_index / float(fps or 25)
