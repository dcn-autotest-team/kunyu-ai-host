from threading import Lock, Thread
import queue
import re
from queue import Queue
from io import BytesIO
from enum import Enum

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from avatars.base_avatar import BaseAvatar

from utils.logger import logger

_MD_INLINE = re.compile(r"[`*]")
_MD_LINE = re.compile(r"(?m)^[ \t]*(?:#{1,6}|>)[ \t]*")

# Rich answers are normalised in tts/speech_text.py.  The visual original
# stays in host_log/minutes; TTS and the lower-third caption get a short,
# structure-aware rendering (alt summary, table header, code notice, fallback).
from .speech_text import FALLBACK_SPEECH as VISUAL_SPOKEN_FALLBACK
from .speech_text import needs_normalization, normalize_speech, sanitize_mixed_ascii


def clean_tts_text(text: str) -> str:
    """去掉 Markdown 标记再送 TTS。

    Qwen3-TTS 遇到 `**` 等标记会在相邻音节上打结/拖长（实测同一句
    7.0s → 9.5s，出现“需需”“的的”），聊天回复和粘贴的稿子里很常见。
    只清理不影响发音的符号，正文保持不变。

    最后再删掉模型夹在中文里的小写英文单词（"中部是vast的高原"）；显示/
    字幕仍用原文（caption_text 取 _display_text），只有发音被改。
    """
    if not text:
        return text
    raw = text.replace("\u200b", "")
    if needs_normalization(raw):
        return sanitize_mixed_ascii(normalize_speech(raw, "speech"))
    text = _MD_INLINE.sub("", raw)
    text = text.replace("~~", "")
    text = _MD_LINE.sub("", text)
    return sanitize_mixed_ascii(text)


def caption_text(text: str, textevent: dict = None) -> str:
    """给屏幕显示用的原文（保留 ** 等 Markdown，供页面渲染粗体）。

    TTS 合成用清洗后的文本；字幕沿用原稿，避免用户看到被抹掉的符号。
    流程图/ASCII 图只去掉框线、保留节点文字；原始文本仍在 host_log 里。
    """
    display = (textevent or {}).get("_display_text") or text
    if needs_normalization(display):
        return normalize_speech(display, "caption")
    return display


def has_pronounceable_text(text: str) -> bool:
    """False for empty/whitespace/punctuation-only text.

    LLM 流或口令偶尔会产出“……”这类纯标点片段；送进 TTS 会被判 400，
    再触发整场降级。纯标点直接跳过，不消耗主/兜底合成。
    """
    return any(ch.isalnum() for ch in (text or ""))

class State(Enum):
    RUNNING = 0
    PAUSE = 1

class BaseTTS:
    def __init__(self, opt, parent: "BaseAvatar"):
        self.opt = opt
        self.parent = parent

        #self.fps = opt.fps # 20 ms per frame
        self.sample_rate = 16000
        self.chunk = self.sample_rate // (opt.fps*2) # 320 samples per chunk (20ms * 16000 / 1000)
        self.input_stream = BytesIO()

        self.msgqueue = Queue()
        self._queue_lock = Lock()
        self._generation = 0
        self._message_seq = 0
        self.state = State.RUNNING

    def flush_talk(self):
        with self._queue_lock:
            self._generation += 1
            self.state = State.PAUSE
            while True:
                try:
                    self.msgqueue.get_nowait()
                except queue.Empty:
                    break

    def put_msg_txt(self, msg: str, datainfo: dict = None):
        if msg:
            # 合成用清洗文本；字幕沿用原文，供页面渲染粗体等格式。
            textevent = dict(datainfo or {})
            textevent["_display_text"] = msg
            spoken = clean_tts_text(msg)
            with self._queue_lock:
                self.msgqueue.put(((spoken, textevent), self._generation))

    def render(self, quit_event):
        process_thread = Thread(target=self.process_tts, args=(quit_event,))
        process_thread.start()
    
    def process_tts(self, quit_event):        
        while not quit_event.is_set():
            try:
                msg, generation = self.msgqueue.get(block=True, timeout=1)
            except queue.Empty:
                continue
            with self._queue_lock:
                if quit_event.is_set() or generation != self._generation:
                    continue
                self.state = State.RUNNING
            # Remote renderers can bind the queue generation to this TTS thread.
            # A frame already past a RUNNING check must still be rejected after flush.
            set_generation = getattr(self.parent, "_set_tts_generation", None)
            token = None
            if set_generation is not None:
                set_generation(generation)
                self._message_seq += 1
                token = f"{id(self)}:{generation}:{self._message_seq}"
                # Callback-based backends propagate these fields on another thread.
                msg = (msg[0], {**(msg[1] or {}), "_remote_tts_generation": generation,
                                 "_remote_source_token": token})
            try:
                self.txt_to_audio(msg)
            except Exception as e:
                # 单句合成失败不能让 TTS 线程退出，否则整场会议永久失声
                logger.exception("tts txt_to_audio failed: %s", e)
            finally:
                finish_generation = getattr(self.parent, "_finish_tts_generation", None)
                if finish_generation is not None:
                    finish_generation(generation, token)
                if set_generation is not None:
                    set_generation(None)
        self.stop_tts()
        logger.info('ttsreal thread stop')
    
    def txt_to_audio(self, msg: tuple[str, dict]):
        pass

    def stop_tts(self):
        pass
