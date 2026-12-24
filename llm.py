import time
import os
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from avatars.base_avatar import BaseAvatar
from utils.logger import logger
from utils.llm_compat import thinking_off_extra_body
from host.last_chat import write_last_chat

# Built-in LLM providers. Each exposes an OpenAI-compatible chat completions
# endpoint; the active one is selected with --llm_provider (default: dashscope).
LLM_PROVIDERS = {
    "dashscope": {
        "api_key_env": "DASHSCOPE_API_KEY",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
    },
    "orcarouter": {
        "api_key_env": "ORCAROUTER_API_KEY",
        "base_url": "https://api.orcarouter.ai/v1",
        "default_model": "orcarouter/auto",
    },
    "magpie": {
        "api_key_env": "MAGPIE_API_KEY",
        "base_url": os.getenv("MAGPIE_BASE_URL", "http://127.0.0.1:3425/v1"),
        "default_model": "npu/deepseek-v41-flash-1214-w4a8",
    },
}


def _llm_provider(opt) -> str:
    """Return the configured provider name, defaulting to dashscope."""
    return getattr(opt, 'llm_provider', 'dashscope') or 'dashscope'


_LLM_CLIENTS = {}


def _llm_client(opt):
    """Create or reuse the OpenAI-compatible client for the configured provider."""
    from openai import OpenAI
    provider = _llm_provider(opt)
    cfg = LLM_PROVIDERS.get(provider, LLM_PROVIDERS['dashscope'])
    api_key = os.getenv(cfg['api_key_env'])
    if provider == 'magpie' and not api_key:
        api_key = 'not-needed'  # local gateway, auth disabled
    key = (provider, cfg['base_url'], api_key)
    client = _LLM_CLIENTS.get(key)
    if client is None:
        client = OpenAI(
            api_key=api_key,
            base_url=cfg['base_url'],
            timeout=60.0,
            max_retries=1,
        )
        _LLM_CLIENTS[key] = client
    return client


def _llm_model(opt) -> str:
    """Resolve the model name, falling back to the provider default."""
    cfg = LLM_PROVIDERS.get(_llm_provider(opt), LLM_PROVIDERS['dashscope'])
    return getattr(opt, 'llm_model', '') or cfg['default_model']


def _warm_request(opt) -> None:
    """真正打一次 1-token 请求，把远端模型从冷启动唤醒（不阻塞启动）。"""
    try:
        client = _llm_client(opt)
        model = _llm_model(opt)
        t0 = time.perf_counter()
        kwargs = {}
        extra = thinking_off_extra_body()
        if extra:
            kwargs['extra_body'] = extra
        client.chat.completions.create(
            model=model,
            messages=[{'role': 'user', 'content': '只回复：好'}],
            max_tokens=1,
            **kwargs,
        )
        logger.info("llm model warm request ok: %.2fs", time.perf_counter() - t0)
    except Exception as e:
        logger.warning("llm model warm request failed (first use will retry): %s", e)


def warm_up_llm(opt) -> None:
    """Pre-create the LLM client and wake the remote model in the background."""
    try:
        _llm_client(opt)
        logger.info("llm client warmed up: %s / %s", _llm_provider(opt), _llm_model(opt))
        import threading
        threading.Thread(target=_warm_request, args=(opt,), name="llm-warm", daemon=True).start()
    except Exception as e:
        logger.warning("llm client warmup skipped: %s", e)


# Chat answers are synthesized in sentence groups, not tiny clauses.  One
# fragment == one TTS request: every request pays ~1.0-1.9 s of first-sound
# latency, restarts the renderer at frame 0 and resets prosody, so splitting
# every ~16 chars makes the answer sound like "say one bit, pause, say the
# next".  Merge whole sentences until TTS_MIN_FRAGMENT_CHARS and only cut
# mid-sentence when TTS_MAX_FRAGMENT_CHARS forces it (preferring the last
# clause break).  Merging costs only the time the model needs to stream those
# characters, which is small next to the TTS first-sound latency.
#
# 2026-12-08: cap 90 chars (was 140).  A 140-char fragment is ~10-15 s of
# audio; when the shared TTS drops below 1x realtime that fragment outruns
# the 1.92-5.9 s prebuffer and the pacer has to drop video frames (frozen
# lips).  Smaller fragments keep each TTS request shorter than the buffer /
# render window, trading a few more seams for sustained playback.
TTS_SENTENCE_END = "。！？!?…\n"
TTS_CLAUSE_END = "，,；;：:"
TTS_MIN_FRAGMENT_CHARS = max(
    20, int(os.getenv("HOST_TTS_MIN_FRAGMENT_CHARS", "60") or 60))
TTS_MAX_FRAGMENT_CHARS = max(
    TTS_MIN_FRAGMENT_CHARS,
    int(os.getenv("HOST_TTS_MAX_FRAGMENT_CHARS", "90") or 90))

# 编导台 chat/LLM 回答的朗读预算（字符）。超过后仍继续消费/落盘完整回答供
# 编导台查看，但不再送 TTS，避免万字长文把实时 TTS 拖到欠载。0 = 不限制。
MAX_CHAT_SPEECH_CHARS = max(
    0, int(os.getenv("HOST_CHAT_MAX_SPEECH_CHARS", "2000") or 0))


def _speech_fragments(deltas):
    """Yield TTS-sized fragments from a streaming LLM text delta iterator."""
    buf = ""
    for delta in deltas:
        if not delta:
            continue
        for char in delta:
            buf += char
            if char in TTS_SENTENCE_END:
                if buf.strip() and len(buf.strip()) >= TTS_MIN_FRAGMENT_CHARS:
                    yield buf
                    buf = ""
                continue
            if len(buf) >= TTS_MAX_FRAGMENT_CHARS:
                # Prefer the last clause break so no phrase is cut in half; a
                # punctuation-free run falls back to a hard cut at the cap.
                cut = max(buf.rfind(c) for c in TTS_CLAUSE_END) + 1
                if cut <= 0:
                    cut = len(buf)
                yield buf[:cut]
                buf = buf[cut:]
    if buf.strip():
        yield buf


def _speech_budget_stream(deltas, max_chars, state):
    """Like _speech_fragments, but stop *speaking* after max_chars.

    The whole delta stream is still consumed (and accumulated in
    ``state['full']``) so the operator can read the rest in the console;
    fragments beyond the budget are simply not yielded to TTS.
    """
    full = []
    spoken = 0
    capped = False

    def tee():
        for delta in deltas:
            if delta:
                full.append(delta)
            yield delta

    for fragment in _speech_fragments(tee()):
        if capped:
            continue
        if max_chars and spoken + len(fragment) > max_chars:
            capped = True
            continue
        spoken += len(fragment)
        yield fragment
    state["full"] = "".join(full)
    state["spoken_chars"] = spoken
    state["capped"] = capped


def llm_response(message,avatar_session:'BaseAvatar',datainfo:dict={},should_speak=None):
    try:
        opt = avatar_session.opt
        start = time.perf_counter()
        client = _llm_client(opt)
        model = _llm_model(opt)
        end = time.perf_counter()
        logger.info(f"llm Time init: {end-start}s,{message}")
        kwargs = {}
        extra = thinking_off_extra_body()
        if extra:
            kwargs['extra_body'] = extra
        completion = client.chat.completions.create(
            model=model,
            messages=[
                # 语音场景：模型偶尔在中文里插英文词（vast/another/just），
                # 中文 TTS 会读成半截英文；源头先约束语言，clean_tts_text
                # 再兜底删掉夹带的小写英文单词。
                {'role': 'system', 'content': (
                    '你是一个中文知识助手，尽量以简短、口语化的方式用简体中文回答。'
                    '不要夹带英文单词或拼音（AI、CPU、GPU、API 等常见缩写除外）。')},
                {'role': 'user', 'content': message}],
            stream=True,
            # Display token usage in the last line of the streamed response.
            stream_options={"include_usage": True},
            **kwargs,
        )
        first = True

        def _text_deltas():
            nonlocal first
            for chunk in completion:
                if not chunk.choices:
                    continue
                if first:
                    end_ = time.perf_counter()
                    logger.info(f"llm Time to first chunk: {end_-start}s")
                    first = False
                msg = chunk.choices[0].delta.content
                if msg:
                    yield msg

        budget = {}
        spoken_actual = 0
        cancelled = False
        for fragment in _speech_budget_stream(
                _text_deltas(), MAX_CHAT_SPEECH_CHARS, budget):
            logger.info(fragment)
            # A panic/interrupt bumps the show cue epoch; late chunks from this
            # in-flight stream must never enter the avatar queue (even after recover).
            if should_speak is not None and not should_speak():
                cancelled = True
                continue
            avatar_session.put_msg_txt(fragment, datainfo)
            spoken_actual += len(fragment)
        end = time.perf_counter()
        full = str(budget.get("full") or "")
        spoken = spoken_actual if cancelled else int(budget.get("spoken_chars") or 0)
        capped = bool(budget.get("capped"))
        if capped:
            logger.warning(
                "[LLM] chat speech budget reached: spoken=%d/%d chars; "
                "rest is display-only (console can fetch /api/host/last-chat)",
                spoken, len(full))
            # 不要让长篇回答“念着念着突然没了”：补一句收尾说明，听众知道
            # 后面在侧栏（console/舞台资料层），而不是以为播报坏了。
            notice = "全文较长，我先念到这里，完整内容在侧栏里。"
            try:
                if not cancelled and (should_speak is None or should_speak()):
                    avatar_session.put_msg_txt(notice, datainfo)
                    spoken += len(notice)  # spoken_chars 记“实际念出的字数”
            except Exception:
                logger.warning("[LLM] capped notice not spoken (session gone)")
        if full:
            write_last_chat(message, full, spoken_chars=spoken, capped=capped)
        logger.info(f"llm Time to last chunk: {end-start}s")

    except Exception as e:
        logger.exception('llm exceptiopn:')
        return
