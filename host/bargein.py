"""停顿探针（pause-probe）语音打断：把“麦克风里是回声还是人声”判出来。

背景
----
host/runner.py 在主持人播报时把送 ASR 的 PCM 置零（没有 AEC，防止把主持
人自己的 TTS 再转写回 brain），所以麦克风里的插话无法触发打断，只剩按钮
打断。本模块提供一个可选的“双讲检测”：

1. 只在 ``mode == "mic"`` 且 ``brain.is_speaking()`` 时工作；
2. 在线校准房间回声耦合比 ``ratio = input_rms / playback_rms``；
3. 连续超过阈值 250–350ms 后，请求输出侧 duck（丢弃/静音 180–250ms 的
   音频帧，不动字幕/句子事件，视频照常）；
4. duck 期间人声仍在（且相对 duck 前没有显著下降）→ 判定真打断，调
   ``brain.interrupt()``；否则是回声，duck 结束自然恢复、冷却 2s；
5. 耦合比未稳定、播报能量过低、duck 不可用、已在打断中 → 一律不打断，
   回到 runner 原有的置零门控（宁可不打断，也不误打断）。

本模块不创建线程、不发网络请求；``interrupt`` 回调由调用方决定同步还是
异步执行（runner 放在短命 daemon 线程里，避免阻塞采集线程）。
"""
from __future__ import annotations

import math
import os
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable, Optional, Tuple

import numpy as np

from utils.logger import logger

SAMPLE_RATE = 16000
FRAME_MS = 100  # 采集源统一 100ms 帧

# 打断判定动作（返回值也用于测试/现场日志）
ACTION_DISABLED = "disabled"
ACTION_INACTIVE = "inactive"
ACTION_IDLE = "idle"
ACTION_NO_PLAYBACK = "no_playback"
ACTION_PLAYBACK_STALE = "playback_stale"
ACTION_CALIBRATING = "calibrating"
ACTION_BELOW = "below"
ACTION_OBSERVING = "observing"
ACTION_PROBE = "probe"
ACTION_DUCKING = "ducking"
ACTION_CONFIRMED = "confirmed"
ACTION_ECHO = "echo"
ACTION_DUCK_UNAVAILABLE = "duck_unavailable"
ACTION_TRIGGERED = "triggered"
ACTION_INVALID = "invalid"


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float, lo: Optional[float] = None,
               hi: Optional[float] = None) -> float:
    try:
        value = float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        value = default
    if not math.isfinite(value):
        value = default
    if lo is not None:
        value = max(lo, value)
    if hi is not None:
        value = min(hi, value)
    return value


def _env_int(name: str, default: int, lo: Optional[int] = None,
             hi: Optional[int] = None) -> int:
    try:
        value = int(float(os.getenv(name, "") or default))
    except (TypeError, ValueError):
        value = default
    if lo is not None:
        value = max(lo, value)
    if hi is not None:
        value = min(hi, value)
    return value


def bargein_enabled() -> bool:
    """总开关。默认关闭；兼容任务里出现的 ``BARGERIN_ENABLE`` 拼写。"""
    return _env_flag("BARGEIN_ENABLE") or _env_flag("BARGERIN_ENABLE")


def pcm16_rms(pcm: bytes) -> float:
    """16k PCM16 mono 的归一化 RMS（0..1）。与 runner 现有算法一致。"""
    if not pcm:
        return 0.0
    try:
        samples = np.frombuffer(pcm, dtype=np.int16)
        if samples.size == 0:
            return 0.0
        return float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) / 32768.0
    except Exception:
        return 0.0


def pcm_duration_ms(pcm: bytes) -> float:
    """按 16k PCM16 mono 推算这一帧覆盖的毫秒数；异常长度按 100ms 兜底。"""
    if not pcm:
        return float(FRAME_MS)
    duration = len(pcm) / 2.0 / SAMPLE_RATE * 1000.0
    return duration if math.isfinite(duration) and duration > 0 else float(FRAME_MS)


@dataclass(frozen=True)
class BargeInConfig:
    """停顿探针参数。现场调参优先用环境变量，不必改代码。

    绝对人声下限 ``voice_floor`` 是 0..1 的归一化 RMS。默认 0.02（约 -34dBFS），
    高于 runner 的 VAD 阈值 0.004：VAD 只需要“有声”，打断需要“足够响且持续”。
    """

    enabled: bool = False
    voice_floor: float = 0.02
    margin: float = 0.01
    playback_min: float = 0.005
    playback_max_age: float = 0.30
    ratio_min: float = 0.0
    ratio_max: float = 1.5
    ratio_alpha: float = 0.85
    ratio_update_cap: float = 1.6
    ratio_update_slack: float = 0.05
    calib_frames: int = 12
    ratio_dev_max: float = 0.35
    trigger_ms: float = 300.0
    duck_ms: float = 200.0
    duck_skip_ms: float = 60.0
    duck_keep_ratio: float = 0.55
    cooldown_s: float = 2.0
    max_probes: int = 2
    frame_ms: float = float(FRAME_MS)

    @classmethod
    def from_env(cls) -> "BargeInConfig":
        values = cls(
            enabled=bargein_enabled(),
            voice_floor=_env_float("BARGEIN_VOICE_FLOOR", 0.02, lo=0.0005, hi=0.5),
            margin=_env_float("BARGEIN_MARGIN", 0.01, lo=0.0, hi=0.25),
            playback_min=_env_float("BARGEIN_PLAYBACK_MIN", 0.005, lo=0.0, hi=0.5),
            playback_max_age=_env_float("BARGEIN_PLAYBACK_MAX_AGE", 0.30, lo=0.05, hi=2.0),
            ratio_min=_env_float("BARGEIN_RATIO_MIN", 0.0, lo=0.0, hi=1.5),
            ratio_max=_env_float("BARGEIN_RATIO_MAX", 1.5, lo=0.001, hi=5.0),
            ratio_alpha=_env_float("BARGEIN_RATIO_ALPHA", 0.85, lo=0.1, hi=0.99),
            ratio_update_cap=_env_float("BARGEIN_RATIO_UPDATE_CAP", 1.6, lo=1.0, hi=4.0),
            ratio_update_slack=_env_float("BARGEIN_RATIO_UPDATE_SLACK", 0.05, lo=0.0, hi=0.5),
            calib_frames=_env_int("BARGEIN_CALIB_FRAMES", 12, lo=1, hi=200),
            ratio_dev_max=_env_float("BARGEIN_RATIO_DEV_MAX", 0.35, lo=0.05, hi=2.0),
            trigger_ms=_env_float("BARGEIN_TRIGGER_MS", 300.0, lo=250.0, hi=350.0),
            duck_ms=_env_float("BARGEIN_DUCK_MS", 200.0, lo=180.0, hi=250.0),
            duck_skip_ms=_env_float("BARGEIN_DUCK_SKIP_MS", 60.0, lo=0.0, hi=150.0),
            duck_keep_ratio=_env_float("BARGEIN_DUCK_KEEP_RATIO", 0.55, lo=0.0, hi=1.0),
            cooldown_s=_env_float("BARGEIN_COOLDOWN_S", 2.0, lo=0.0, hi=10.0),
            max_probes=_env_int("BARGEIN_MAX_PROBES", 2, lo=1, hi=5),
            frame_ms=_env_float("BARGEIN_FRAME_MS", FRAME_MS, lo=1.0, hi=1000.0),
        )
        # 开关关闭时把 enabled 也归一化，避免 dataclass 被直接拿去跑。
        if not values.enabled:
            return replace(values, enabled=False)
        return values


class PauseProbe:
    """停顿探针状态机。

    ``playback_level``：无参可调用对象，返回 ``(playback_rms, monotonic_ts)``
      （也接受单个 float，按“当前时刻”处理）。拿不到返回 ``None``。
    ``duck``：``duck(ms) -> bool``，True 表示输出侧已接受静音窗口。
    ``interrupt``：判定真打断后的调用入口，通常是 ``brain.interrupt``。
    """

    def __init__(
        self,
        config: BargeInConfig,
        playback_level: Optional[Callable[[], Optional[Tuple[float, float]]]] = None,
        duck: Optional[Callable[[float], bool]] = None,
        interrupt: Optional[Callable[[], None]] = None,
        clock: Optional[Callable[[], float]] = None,
    ):
        self.config = config
        self._playback_level = playback_level
        self._duck = duck
        self._interrupt = interrupt
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()

        # 句子生命周期
        self._last_speaking = False
        self._probes_this_sentence = 0
        self._triggered = False
        self._duck_unavailable = False

        # 回声耦合比 / 阈值
        self._ratio: Optional[float] = None
        self._ratio_dev = 0.0
        self._ratio_frames = 0
        self._calibrated = False
        self._calibration_logged = False
        self._threshold: Optional[float] = None

        # 候选语音 / duck 探针
        self._candidate_ms = 0.0
        self._candidate_rms: list[float] = []
        self._duck_until = 0.0
        self._duck_skip_until = 0.0
        self._duck_rms_sum = 0.0
        self._duck_rms_n = 0
        self._pre_duck_rms = 0.0
        self._cooldown_until = 0.0
        self._last_result = ACTION_IDLE
        self._probe_count = 0
        self._interrupt_count = 0
        self._duck_call_count = 0

    # ── public ────────────────────────────────────────────────
    def observe(self, pcm: Optional[bytes] = None, input_rms: Optional[float] = None,
                speaking: bool = False, mode: str = "mic") -> str:
        """每采集帧调用一次。返回本帧的处理动作（测试/日志用，可忽略）。"""
        config = self.config
        if not config.enabled:
            return ACTION_DISABLED
        if mode != "mic":
            return ACTION_INACTIVE

        if input_rms is None:
            input_rms = pcm16_rms(pcm or b"")
        try:
            input_rms = float(input_rms)
        except (TypeError, ValueError):
            input_rms = 0.0
        if not math.isfinite(input_rms) or input_rms < 0:
            return ACTION_INVALID
        duration_ms = pcm_duration_ms(pcm) if pcm else config.frame_ms

        fire_interrupt = False
        action = ACTION_IDLE
        with self._lock:
            now = self._clock()
            if not speaking:
                if self._last_speaking:
                    self._reset_sentence()
                    self._last_speaking = False
                    logger.info("[BARGEIN] sentence end; probe state reset")
                self._candidate_ms = 0.0
                self._candidate_rms.clear()
                self._last_result = ACTION_IDLE
                return ACTION_IDLE

            if not self._last_speaking:
                # 新句子：重置本句探针次数，但保留耦合比校准（房间没变）。
                self._last_speaking = True
                self._probes_this_sentence = 0
                self._triggered = False
                self._candidate_ms = 0.0
                self._candidate_rms.clear()
                self._cooldown_until = 0.0

            if self._triggered:
                return ACTION_TRIGGERED
            if self._duck_unavailable:
                return ACTION_DUCK_UNAVAILABLE

            # duck 窗口内：只积累“duck 后”的人声证据，不再看播报能量。
            if self._duck_until:
                if now < self._duck_until:
                    if now >= self._duck_skip_until:
                        self._duck_rms_sum += input_rms
                        self._duck_rms_n += 1
                    self._last_result = ACTION_DUCKING
                    return ACTION_DUCKING
                action = self._finish_duck(now, input_rms)
                fire_interrupt = action == ACTION_CONFIRMED
                # 不在锁外调用回调；下面统一释放锁后触发。
                if not fire_interrupt:
                    return action
            else:
                action = self._observe_candidate(now, input_rms, duration_ms)
                self._last_result = action
                if action == ACTION_CONFIRMED:  # 理论上不会走到
                    fire_interrupt = True

        if fire_interrupt:
            self._fire_interrupt()
            return ACTION_CONFIRMED
        return action

    def stats(self) -> dict:
        """只读快照，供现场调参/测试；runner 不把它塞进 status 契约。"""
        with self._lock:
            return {
                "enabled": bool(self.config.enabled),
                "speaking": self._last_speaking,
                "calibrated": self._calibrated,
                "ratio": self._ratio,
                "ratio_dev": self._ratio_dev,
                "ratio_frames": self._ratio_frames,
                "threshold": self._threshold,
                "probes_this_sentence": self._probes_this_sentence,
                "probe_count": self._probe_count,
                "interrupt_count": self._interrupt_count,
                "duck_call_count": self._duck_call_count,
                "duck_unavailable": self._duck_unavailable,
                "triggered": self._triggered,
                "last_result": self._last_result,
            }

    # ── candidate / probe ────────────────────────────────────
    def _observe_candidate(self, now: float, input_rms: float,
                           duration_ms: float) -> str:
        cfg = self.config

        playback = self._read_playback(now)
        if playback is None:
            self._candidate_ms = 0.0
            self._candidate_rms.clear()
            self._threshold = None
            return ACTION_NO_PLAYBACK
        playback_rms, playback_ts = playback
        age = now - playback_ts
        if age < 0:
            age = 0.0
        if playback_rms < cfg.playback_min or age > cfg.playback_max_age:
            # 播报能量过低/输出侧没有新鲜帧：宁可不判断，也不误打断。
            self._candidate_ms = 0.0
            self._candidate_rms.clear()
            self._threshold = None
            return (ACTION_NO_PLAYBACK if playback_rms < cfg.playback_min
                    else ACTION_PLAYBACK_STALE)

        self._update_ratio(input_rms, playback_rms)
        if not self._calibrated:
            self._candidate_ms = 0.0
            self._candidate_rms.clear()
            self._threshold = None
            return ACTION_CALIBRATING

        threshold = max(cfg.voice_floor, self._ratio * playback_rms + cfg.margin)
        self._threshold = threshold
        if now < self._cooldown_until or self._probes_this_sentence >= cfg.max_probes:
            self._candidate_ms = 0.0
            self._candidate_rms.clear()
            return ACTION_BELOW
        if input_rms <= threshold:
            self._candidate_ms = 0.0
            self._candidate_rms.clear()
            return ACTION_BELOW

        self._candidate_ms += duration_ms
        self._candidate_rms.append(input_rms)
        if len(self._candidate_rms) > 30:  # 最多留 3s，避免无限增长
            del self._candidate_rms[:-30]

        if self._candidate_ms < cfg.trigger_ms:
            return ACTION_OBSERVING

        # 连续超阈值达到 250–350ms：发起一次停顿探针。
        pre_rms = self._recent_mean(self._candidate_rms)
        self._candidate_ms = 0.0
        self._candidate_rms.clear()

        self._duck_call_count += 1
        accepted = False
        if self._duck is not None:
            try:
                accepted = bool(self._duck(float(cfg.duck_ms)))
            except Exception:
                logger.exception("[BARGEIN] duck callback failed:")
                accepted = False
        if not accepted:
            # duck 不可用：本输入会话永久退回置零门控，避免反复试探。
            self._duck_unavailable = True
            self._last_result = ACTION_DUCK_UNAVAILABLE
            logger.warning("[BARGEIN] duck unavailable -> fall back to baseline gate")
            return ACTION_DUCK_UNAVAILABLE

        self._probe_count += 1
        self._duck_until = now + cfg.duck_ms / 1000.0
        self._duck_skip_until = now + min(cfg.duck_skip_ms, cfg.duck_ms) / 1000.0
        self._duck_rms_sum = 0.0
        self._duck_rms_n = 0
        self._pre_duck_rms = pre_rms
        self._last_result = ACTION_PROBE
        logger.info(
            "[BARGEIN] probe input=%.4f playback=%.4f ratio=%.3f threshold=%.4f "
            "pre=%.4f duck=%.0fms", input_rms, playback_rms, self._ratio or 0.0,
            threshold, pre_rms, cfg.duck_ms,
        )
        return ACTION_PROBE

    def _finish_duck(self, now: float, input_rms: float) -> str:
        cfg = self.config
        self._probes_this_sentence += 1
        mean = (self._duck_rms_sum / self._duck_rms_n) if self._duck_rms_n else 0.0
        pre = self._pre_duck_rms
        self._duck_until = 0.0
        self._duck_skip_until = 0.0
        self._last_result = ACTION_ECHO

        sustained = (
            self._duck_rms_n > 0
            and mean >= cfg.voice_floor
            and (pre <= 0 or mean >= pre * cfg.duck_keep_ratio)
        )
        if sustained:
            self._triggered = True
            self._interrupt_count += 1
            self._last_result = ACTION_CONFIRMED
            logger.info(
                "[BARGEIN] confirmed barge-in pre=%.4f duck=%.4f floor=%.4f; interrupt",
                pre, mean, cfg.voice_floor,
            )
            return ACTION_CONFIRMED

        # 回声（或用户已停）：duck 结束自然恢复，进入冷却；本句最多探测 N 次。
        self._cooldown_until = now + cfg.cooldown_s
        logger.info(
            "[BARGEIN] echo-only probe pre=%.4f duck=%.4f floor=%.4f; cooldown %.1fs (%d/%d)",
            pre, mean, cfg.voice_floor, cfg.cooldown_s,
            self._probes_this_sentence, cfg.max_probes,
        )
        return ACTION_ECHO

    def _update_ratio(self, input_rms: float, playback_rms: float) -> None:
        cfg = self.config
        if playback_rms <= 0:
            return
        sample = input_rms / playback_rms
        if not math.isfinite(sample):
            return
        if sample < cfg.ratio_min or sample > cfg.ratio_max:
            return
        if self._ratio is None:
            self._ratio = sample
            self._ratio_dev = 0.0
            self._ratio_frames = 1
        else:
            # 人声叠在回声上会让 ratio 突然很大；这种样本不能污染校准。
            cap = self._ratio * cfg.ratio_update_cap + cfg.ratio_update_slack
            if sample > cap:
                return
            old = self._ratio
            self._ratio = cfg.ratio_alpha * old + (1.0 - cfg.ratio_alpha) * sample
            if self._ratio > 1e-6:
                dev = abs(sample - self._ratio) / self._ratio
            else:
                dev = 0.0
            self._ratio_dev = (cfg.ratio_alpha * self._ratio_dev +
                               (1.0 - cfg.ratio_alpha) * dev)
            self._ratio_frames += 1

        if (self._ratio_frames >= cfg.calib_frames
                and self._ratio is not None
                and math.isfinite(self._ratio)
                and 0.0 <= self._ratio <= cfg.ratio_max
                and self._ratio_dev <= cfg.ratio_dev_max):
            self._calibrated = True
            if not self._calibration_logged:
                self._calibration_logged = True
                logger.info(
                    "[BARGEIN] coupling calibrated ratio=%.3f dev=%.3f frames=%d",
                    self._ratio, self._ratio_dev, self._ratio_frames,
                )

    def _read_playback(self, now: float) -> Optional[Tuple[float, float]]:
        if self._playback_level is None:
            return None
        try:
            value = self._playback_level()
        except Exception:
            logger.exception("[BARGEIN] playback level callback failed:")
            return None
        if value is None:
            return None
        if isinstance(value, dict):
            rms = value.get("rms")
            ts = value.get("ts", value.get("at"))
            if ts is None:
                ts = now
        elif isinstance(value, (tuple, list)) and len(value) >= 2:
            rms, ts = value[0], value[1]
        else:
            rms, ts = value, now
        try:
            rms = float(rms)
            ts = float(ts)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(rms) or not math.isfinite(ts):
            return None
        return rms, ts

    @staticmethod
    def _recent_mean(values: list[float], limit: int = 3) -> float:
        if not values:
            return 0.0
        return float(sum(values[-limit:]) / len(values[-limit:]))

    def _reset_sentence(self) -> None:
        self._candidate_ms = 0.0
        self._candidate_rms.clear()
        self._duck_until = 0.0
        self._duck_skip_until = 0.0
        self._duck_rms_sum = 0.0
        self._duck_rms_n = 0
        self._pre_duck_rms = 0.0
        self._cooldown_until = 0.0
        self._probes_this_sentence = 0
        self._triggered = False
        self._last_result = ACTION_IDLE

    def _fire_interrupt(self) -> None:
        if self._interrupt is None:
            return
        try:
            self._interrupt()
        except Exception:
            logger.exception("[BARGEIN] interrupt callback failed:")
            # 回调失败也不能再重复触发；_triggered 已置位，直到本句结束。
