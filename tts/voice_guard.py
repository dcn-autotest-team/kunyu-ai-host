"""TTS 音色守卫：不允许把空音色或服务端默认占位音色发给 150 的 8002。

背景（2026-12-13 线上事故）
--------------------------
150 的 TTS 服务（vllm-omni + Qwen3-TTS-12Hz-1.7B-Base）对外暴露 OpenAI 兼容
``/v1/audio/speech``。当请求里 **没有** ``voice``（或给了空串）时，vllm-omni 会落到
自己的默认 speaker ``vivian``——那是 CustomVoice 模型的音色，Base 模型根本没有，
于是引擎在 ``qwen3_tts_talker._build_prompt_embeds`` 抛
``ValueError: Unsupported speaker: vivian``。这个异常发生在 EngineCore 的
busy loop 里，vllm 会把它当成 worker 致命错误（EngineDeadError）并让整个 API
server 退出，所有会话一起断。

所以客户端这一侧必须做到两件事：
1. 永远显式下发一个**真实存在**的音色名，绝不靠服务端默认值；
2. 发现音色为空/占位/黑名单值时，**在本地就失败**，不要把请求打到引擎上。

这里只做静态判断（不查服务端），运行期的“音色是否真的注册过”由
``host.tts_probe`` 与 ``OmniTTS`` 的启动预检负责。
"""

from __future__ import annotations

#: 服务端默认占位音色 / 常见误填值：一旦出现在请求里，必然打崩 Base 模型。
PLACEHOLDER_VOICES = frozenset({"default", "none", "null", "vivian", "auto"})

#: 允许出现在配置里的最小长度（音色名都很短，这里只挡明显异常值）。
_MIN_LEN = 2
_MAX_LEN = 64


def clean_voice(value) -> str:
    """把配置/请求里的音色名规整成合法值；不合法时返回空串（不抛异常）。

    用于“能回退”的位置（例如逐句覆盖参数回退到实例默认音色）。
    """
    voice = str(value or "").strip()
    if not voice:
        return ""
    if len(voice) < _MIN_LEN or len(voice) > _MAX_LEN:
        return ""
    if voice.lower() in PLACEHOLDER_VOICES:
        return ""
    return voice


def is_valid_voice(value) -> bool:
    return bool(clean_voice(value))


def require_voice(value, *, source: str = "tts.ref_file") -> str:
    """取出必填音色；不合法直接抛 ``ValueError``（在本地失败，别打崩 150）。

    ``source`` 只用于把错误信息指向具体配置项，方便现场定位。
    """
    voice = clean_voice(value)
    if voice:
        return voice
    raw = "" if value is None else str(value).strip()
    if raw.lower() in PLACEHOLDER_VOICES:
        reason = f"占位音色 {raw!r} 不被模型支持（会触发 150 TTS 的 EngineDead）"
    elif raw:
        reason = f"音色名 {raw!r} 非法"
    else:
        reason = "音色为空"
    raise ValueError(
        f"{source} 不可用：{reason}。请在 config.yaml 里把 REF_FILE 设成一个真实注册的"
        f"音色（会议默认 zh_meet_m01），或删掉逐句的 tts.ref_file 覆盖。"
    )
