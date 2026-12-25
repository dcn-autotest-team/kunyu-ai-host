"""TTS 播报结果的共享状态。

抛出静默失败的“假红条”/“未发现问题”都源于只看单一后端：主链可能是 omnitts，
兜底又会切到 kuntai。这里让所有 TTS 后端写同一份最近播报状态，runner.status()
据此上报 tts_error。

判定口径：
- 失败：主链和兜底都没有合成出可播音频（all fallbacks failed / 空 WAV）。
- 非静音：送出的样本峰值需高过阈值；只 count>0 不够，避免“只吐静音”被当成成功。

只做内存字符串，不新增线程/轮询。
"""
import numpy as np

# 峰值阈值：16k float32 [-1,1]。TTS 正常语音峰值一般 >0.05；留足余量到 0.01，
# 低于它基本可视为静音/全零填充。
SILENCE_PEAK_THRESHOLD = 0.01

_lasterror = None


def last_error():
    return _lasterror


def mark_error(msg):
    global _lasterror
    _lasterror = msg


def mark_ok():
    global _lasterror
    _lasterror = None


def is_audible(samples) -> bool:
    """样本峰值是否高过静音阈值。None/空/全零 -> False。"""
    if samples is None:
        return False
    arr = np.asarray(samples, dtype=np.float32)
    if arr.size == 0:
        return False
    return float(np.max(np.abs(arr))) > SILENCE_PEAK_THRESHOLD


def is_audible_peak(peak) -> bool:
    """已统计好的峰值是否高过静音阈值。"""
    try:
        return float(peak or 0.0) > SILENCE_PEAK_THRESHOLD
    except (TypeError, ValueError):
        return False

import time as _time

_last_fallback = None
_audit_sink = None


def set_audit_sink(sink):
    """注册运行时审计回调：sink(action, *, message, status, degraded, args)。"""
    global _audit_sink
    _audit_sink = sink


def last_fallback():
    """返回最近一次降级/兜底记录（副本）；即使后续兜底成功也不会清空。"""
    return dict(_last_fallback) if isinstance(_last_fallback, dict) else None


def mark_fallback(action="tts_degrade", *, reason="", primary="", fallback="",
                  requested_voice="", actual_voice="", status="degraded",
                  degraded=True):
    """记录 TTS 降级/切兜底事实并写入运行时审计（失败不影响播报）。"""
    global _last_fallback
    parts = [str(reason or "").strip() or "主语音不可用"]
    if primary or fallback:
        parts.append("%s → %s" % (primary or "-", fallback or "-"))
    if actual_voice and requested_voice and actual_voice != requested_voice:
        parts.append("音色 %s → %s" % (requested_voice, actual_voice))
    elif actual_voice:
        parts.append("音色 %s" % actual_voice)
    message = "；".join(parts)
    entry = {
        "ts": int(_time.time() * 1000),
        "action": str(action or "tts_degrade"),
        "reason": str(reason or ""),
        "primary": str(primary or ""),
        "fallback": str(fallback or ""),
        "requested_voice": str(requested_voice or ""),
        "actual_voice": str(actual_voice or ""),
        "message": message,
        "status": str(status or "degraded"),
        "degraded": bool(degraded),
    }
    _last_fallback = entry
    sink = _audit_sink
    if callable(sink):
        try:
            sink(
                entry["action"],
                message=message,
                status=entry["status"],
                degraded=entry["degraded"],
                args={
                    "reason": entry["reason"],
                    "primary": entry["primary"],
                    "fallback": entry["fallback"],
                    "requested_voice": entry["requested_voice"],
                    "actual_voice": entry["actual_voice"],
                },
            )
        except Exception:
            pass
    return entry
