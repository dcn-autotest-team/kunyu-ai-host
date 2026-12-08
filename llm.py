import time
import os
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from avatars.base_avatar import BaseAvatar
from utils.logger import logger
from utils.llm_compat import thinking_off_extra_body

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
        "default_model": "npu/deepseek-v41-flash-1017-w4a8",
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
TTS_SENTENCE_END = "。！？!?…\n"
TTS_CLAUSE_END = "，,；;：:"
TTS_MIN_FRAGMENT_CHARS = max(
    20, int(os.getenv("HOST_TTS_MIN_FRAGMENT_CHARS", "60") or 60))
TTS_MAX_FRAGMENT_CHARS = max(
    TTS_MIN_FRAGMENT_CHARS,
    int(os.getenv("HOST_TTS_MAX_FRAGMENT_CHARS", "140") or 140))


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


def llm_response(message,avatar_session:'BaseAvatar',datainfo:dict={}):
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

        for fragment in _speech_fragments(_text_deltas()):
            logger.info(fragment)
            avatar_session.put_msg_txt(fragment, datainfo)
        end = time.perf_counter()
        logger.info(f"llm Time to last chunk: {end-start}s")

    except Exception as e:
        logger.exception('llm exceptiopn:')
        return
