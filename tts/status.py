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
