import os
import base64
import time
import threading
import numpy as np
import resampy

from utils.logger import logger
from .base_tts import BaseTTS, State
from registry import register

try:
    import dashscope
    from dashscope.audio.qwen_tts_realtime import (
        QwenTtsRealtime,
        QwenTtsRealtimeCallback,
        AudioFormat,
    )
except ImportError:
    logger.error("QwenTTS 需要安装 dashscope SDK: pip install dashscope>=1.25.11")
    raise


SRC_SR = 24000   # Qwen TTS 只支持 24kHz 输出
DST_SR = 16000   # 项目标准采样率


class _PendingReply:
    """一次 append_text/commit 的独立等待状态（绑定连接代次与回复 ID）。"""

    def __init__(self, connection_gen, reply_seq):
        self.event = threading.Event()
        self.connection_gen = connection_gen
        self.reply_seq = reply_seq
        self.response_id = None
        self.status = None   # done / error / closed / timeout

    def fail(self, status):
        if self.status is None:
            self.status = status
            self.event.set()


@register("tts", "qwentts")
class QwenTTS(BaseTTS):
    """
    阿里云通义千问实时语音合成 (Qwen TTS Realtime)
    基于 DashScope Python SDK (dashscope >= 1.25.11)
    使用 commit 模式：只建立一次 WebSocket 连接，每次合成通过 append_text + commit 触发。

    需要设置环境变量 DASHSCOPE_API_KEY。
    用法:
        python app.py --tts qwentts --REF_FILE Cherry
    其中 REF_FILE 用作音色名称 (voice)，如 Cherry / Ethan 等系统音色。
    """

    def __init__(self, opt, parent):
        super().__init__(opt, parent)

        # 音色名, 复用 REF_FILE 参数
        self.voice = opt.REF_FILE if opt.REF_FILE else 'Cherry'
        # 模型名
        self.model = getattr(opt, 'qwen_tts_model', 'qwen3-tts-flash-realtime')
        # WebSocket URL
        self.ws_url = getattr(opt, 'qwen_tts_url',
                              'wss://dashscope.aliyuncs.com/api-ws/v1/realtime')

        # 设置 DashScope API Key
        api_key = getattr(opt, 'dashscope_api_key', None) or os.environ.get('DASHSCOPE_API_KEY')
        if api_key:
            dashscope.api_key = api_key
        else:
            logger.warning("QwenTTS: DASHSCOPE_API_KEY 未设置，请设置环境变量或通过参数传入")

        # ---------- 内部状态 ----------
        self._remainder = np.array([], dtype=np.float32)  # 上次重采样后不足一 chunk 的 16kHz 样本
        self._first_chunk = True          # 当前合成的一句话里的第一个音频包
        self._current_text = ''
        self._current_textevent = {}

        # 连接代次 + 单句等待隔离：旧连接 on_close / 旧 response.done 不能唤醒新等待。
        self._lock = threading.RLock()
        self._connection_gen = 0
        self._connection_closed = False
        self._reply_seq = 0
        self._pending_reply = None
        self._seen_response_ids = set()
        self._completed_response_ids = set()
        self._tts_client = None
        self._callback = None
        self.response_timeout = float(getattr(opt, 'qwen_tts_timeout', 60.0))

        # ---------- 建立唯一连接 ----------
        self._connect(self.voice)

    # ========================== 连接生命周期 ==========================

    def _make_callback(self, connection_gen):
        tts_ref = self

        class _Callback(QwenTtsRealtimeCallback):
            def on_open(self) -> None:
                if tts_ref._is_current_connection(connection_gen):
                    logger.info("QwenTTS WebSocket 连接已建立")

            def on_close(self, close_status_code, close_msg) -> None:
                tts_ref._handle_connection_closed(
                    connection_gen, close_status_code, close_msg)

            def on_event(self, response: dict) -> None:
                try:
                    tts_ref._handle_event(connection_gen, response)
                except Exception as e:
                    logger.exception(f"QwenTTS 回调处理异常: {e}")

        return _Callback()

    def _is_current_connection(self, connection_gen):
        with self._lock:
            return connection_gen == self._connection_gen

    def _connect(self, voice):
        """建立新连接代次；旧连接回调在代次递增后全部失效。"""
        with self._lock:
            old_client = self._tts_client
            self._connection_gen += 1
            connection_gen = self._connection_gen
            self._tts_client = None
            self._connection_closed = False

        if old_client is not None:
            try:
                old_client.close()
            except Exception:
                logger.exception("QwenTTS 关闭旧连接失败")

        callback = self._make_callback(connection_gen)
        client = QwenTtsRealtime(
            model=self.model,
            callback=callback,
            url=self.ws_url,
        )
        try:
            client.connect()
            client.update_session(
                voice=voice,
                response_format=AudioFormat.PCM_24000HZ_MONO_16BIT,  # Qwen TTS 只支持 24kHz 输出
                sample_rate=16000,
                mode='commit',
            )
        except Exception:
            try:
                client.close()
            except Exception:
                pass
            raise

        with self._lock:
            stale = connection_gen != self._connection_gen
            if not stale:
                self._tts_client = client
                self._callback = callback
                self.voice = voice
        if stale:
            try:
                client.close()
            except Exception:
                pass
            return
        logger.info(f"QwenTTS 初始化完成: model={self.model}, voice={voice}")

    def _retire_connection_locked(self, connection_gen):
        """Retire a connection that cannot pair replies anymore.

        On timeout/error the committed reply may still deliver ``response.created``
        / ``response.done`` later. Bumping the generation makes those events stale
        so they can never complete the next sentence; the caller closes the
        returned client outside the lock.
        """
        if connection_gen != self._connection_gen:
            return None
        self._connection_gen += 1
        client = self._tts_client
        self._tts_client = None
        self._callback = None
        self._connection_closed = True
        return client

    def _handle_connection_closed(self, connection_gen, close_status_code, close_msg):
        with self._lock:
            if connection_gen != self._connection_gen:
                logger.info(
                    f"QwenTTS 忽略旧连接关闭: gen={connection_gen}, "
                    f"current={self._connection_gen}, code={close_status_code}")
                return
            logger.info(f"QwenTTS WebSocket 关闭: code={close_status_code}, msg={close_msg}")
            self._connection_closed = True
            pending = self._pending_reply
            if pending is not None and pending.connection_gen == connection_gen:
                pending.fail('closed')

    @staticmethod
    def _extract_response_id(response: dict):
        response_id = response.get('response_id')
        if response_id:
            return response_id
        nested = response.get('response')
        if isinstance(nested, dict):
            return nested.get('id') or nested.get('response_id')
        return None

    def _claim_event_locked(self, pending, response_id):
        """判断事件是否属于当前等待的回复；必要时绑定首个回复 ID。"""
        if pending is None or pending.status is not None:
            return False
        if pending.connection_gen != self._connection_gen:
            return False
        if response_id:
            if pending.response_id is None:
                if (response_id in self._seen_response_ids
                        or response_id in self._completed_response_ids):
                    return False
                pending.response_id = response_id
                self._seen_response_ids.add(response_id)
            elif response_id != pending.response_id:
                return False
        return True

    def _handle_event(self, connection_gen, response: dict):
        event_type = response.get('type', '')
        response_id = self._extract_response_id(response)
        action = None
        with self._lock:
            if connection_gen != self._connection_gen:
                logger.debug(
                    f"QwenTTS 忽略旧连接事件: gen={connection_gen}, "
                    f"current={self._connection_gen}, type={event_type}")
                return
            pending = self._pending_reply

            if event_type == 'session.created':
                logger.info(f"QwenTTS session: {response.get('session', {}).get('id', '')}")
                return

            if event_type == 'response.created':
                if response_id:
                    if (pending is not None and pending.status is None
                            and pending.response_id is None
                            and response_id not in self._seen_response_ids
                            and response_id not in self._completed_response_ids):
                        pending.response_id = response_id
                        self._seen_response_ids.add(response_id)
                    elif response_id not in self._completed_response_ids:
                        self._seen_response_ids.add(response_id)
                return

            if event_type == 'response.audio.delta':
                if not self._claim_event_locked(pending, response_id):
                    return
                audio_b64 = response.get('delta', '')
                if audio_b64:
                    action = ('audio', base64.b64decode(audio_b64))

            elif event_type == 'response.done':
                if not self._claim_event_locked(pending, response_id):
                    return
                if response_id:
                    self._seen_response_ids.add(response_id)
                    self._completed_response_ids.add(response_id)
                logger.info("QwenTTS response done")
                pending.status = 'done'
                action = ('done', pending)

            elif event_type == 'error':
                logger.error(f"QwenTTS 错误: {response}")
                if pending is not None:
                    if (response_id and pending.response_id
                            and response_id != pending.response_id):
                        return
                    pending.fail('error')
                return

        if action is None:
            return
        if action[0] == 'audio':
            self._on_audio_data(action[1])
        else:
            pending = action[1]
            self._flush_remainder()
            with self._lock:
                if pending.status == 'done':
                    pending.event.set()

    # ========================== 核心方法 ==========================

    def txt_to_audio(self, msg: tuple[str, dict]):
        text, textevent = msg
        t_start = time.perf_counter()

        ref_file = textevent.get('tts', {}).get('ref_file', self.voice)
        pending = None

        try:
            with self._lock:
                need_connect = (ref_file != self.voice
                                or self._tts_client is None
                                or self._connection_closed)
            if need_connect:
                if ref_file != self.voice:
                    logger.info(f'ref_file:{ref_file},self.voice:{self.voice}')
                self._connect(ref_file)

            # 重置状态，并为这一句创建独立等待对象（必须在新连接建立之后）
            with self._lock:
                self._remainder = np.array([], dtype=np.float32)
                self._first_chunk = True
                self._current_text = text
                self._current_textevent = textevent
                self._reply_seq += 1
                pending = _PendingReply(self._connection_gen, self._reply_seq)
                self._pending_reply = pending
                client = self._tts_client

            if client is None:
                raise ConnectionError("QwenTTS 连接未建立")

            client.append_text(text)
            client.commit()

            # 等待当前连接的当前回复 response.done（音频在回调中流式处理）
            completed = pending.event.wait(timeout=self.response_timeout)
            retire = None
            with self._lock:
                status = pending.status
                if self._pending_reply is pending:
                    self._pending_reply = None
                if not completed or status != 'done':
                    retire = self._retire_connection_locked(pending.connection_gen)
            if retire is not None:
                try:
                    retire.close()
                except Exception:
                    logger.exception("QwenTTS 关闭失效连接失败")

            if not completed or status != 'done':
                logger.warning(
                    f"QwenTTS 合成未完成: status={status or 'timeout'}, "
                    f"timeout={self.response_timeout}s")
                return False
            t_end = time.perf_counter()
            logger.info(f"QwenTTS 合成完成，耗时: {t_end - t_start:.2f}s")
            return True

        except Exception as e:
            retire = None
            if pending is not None:
                with self._lock:
                    if self._pending_reply is pending:
                        self._pending_reply = None
                    retire = self._retire_connection_locked(pending.connection_gen)
            if retire is not None:
                try:
                    retire.close()
                except Exception:
                    logger.exception("QwenTTS 关闭失效连接失败")
            logger.exception(f"QwenTTS txt_to_audio 异常: {e}")
            return False

    # ========================== 流式音频处理（回调中调用）==========================

    def _on_audio_data(self, pcm_data: bytes):
        """收到 PCM 24kHz 16bit mono 音频，一次性 resample 到 16kHz 后分块推送"""
        if self.state != State.RUNNING:
            self._remainder = np.array([], dtype=np.float32)
            return

        # 整段 24kHz PCM -> float32 -> 一次性 resample 到 16kHz
        samples_16k = np.frombuffer(pcm_data, dtype=np.int16).astype(np.float32) / 32768.0
        #samples_16k = resampy.resample(x=samples_24k, sr_orig=SRC_SR, sr_new=DST_SR)

        # 拼接上次剩余
        if self._remainder.shape[0] > 0:
            samples_16k = np.concatenate([self._remainder, samples_16k])

        # 按 self.chunk (320 samples = 20ms @16kHz) 分块推送
        idx = 0
        total = samples_16k.shape[0]
        while total - idx >= self.chunk and self.state == State.RUNNING:
            frame = samples_16k[idx:idx + self.chunk]
            eventpoint = {}
            if self._first_chunk:
                eventpoint = {'status': 'start', 'text': self._current_text}
                self._first_chunk = False
            eventpoint.update(**self._current_textevent)
            self.parent.put_audio_frame(frame, eventpoint)
            idx += self.chunk

        # 不足一 chunk 的留到下次
        self._remainder = samples_16k[idx:] if idx < total else np.array([], dtype=np.float32)

    def _flush_remainder(self):
        """合成完毕，推送剩余样本并发送 end 事件"""
        if self.state != State.RUNNING:
            self._remainder = np.array([], dtype=np.float32)
            return

        # 推送剩余完整 chunk
        if self._remainder.shape[0] >= self.chunk:
            idx = 0
            total = self._remainder.shape[0]
            while total - idx >= self.chunk and self.state == State.RUNNING:
                frame = self._remainder[idx:idx + self.chunk]
                eventpoint = {}
                if self._first_chunk:
                    eventpoint = {'status': 'start', 'text': self._current_text}
                    self._first_chunk = False
                eventpoint.update(**self._current_textevent)
                self.parent.put_audio_frame(frame, eventpoint)
                idx += self.chunk

        self._remainder = np.array([], dtype=np.float32)

        # 发送 end 事件
        eventpoint = {'status': 'end', 'text': self._current_text}
        eventpoint.update(**self._current_textevent)
        self.parent.put_audio_frame(np.zeros(self.chunk, np.float32), eventpoint)

    def stop_tts(self):
        with self._lock:
            self._connection_gen += 1
            client = self._tts_client
            self._tts_client = None
            self._connection_closed = True
            pending = self._pending_reply
            self._pending_reply = None
            if pending is not None:
                pending.fail('closed')
        if client is not None:
            try:
                client.close()
            except Exception:
                logger.exception("QwenTTS close 异常")
        logger.info("QwenTTS 已关闭")