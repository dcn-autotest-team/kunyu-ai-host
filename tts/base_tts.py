from threading import Lock, Thread
import queue
from queue import Queue
from io import BytesIO
from enum import Enum

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from avatars.base_avatar import BaseAvatar

from utils.logger import logger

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
            with self._queue_lock:
                self.msgqueue.put(((msg, datainfo or {}), self._generation))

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
            try:
                self.txt_to_audio(msg)
            except Exception as e:
                # 单句合成失败不能让 TTS 线程退出，否则整场会议永久失声
                logger.exception("tts txt_to_audio failed: %s", e)
        self.stop_tts()
        logger.info('ttsreal thread stop')
    
    def txt_to_audio(self, msg: tuple[str, dict]):
        pass

    def stop_tts(self):
        pass
