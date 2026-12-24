"""Local funasr SenseVoice ASR over the in-process /api/asr WebSocket.

Third fallback: 150 ASR -> SenseTime cloud -> local funasr. Reuses the
KuntaiASR energy segmenter and swaps only the final transcription call.
"""
import io
import json
import os
import threading
import wave

from websockets.sync.client import connect

from host import vocab
from host.kuntai_asr import KuntaiASR, _fix_name
from utils.logger import logger

LOCAL_ASR_WS = os.getenv("HOST_LOCAL_ASR_URL", "ws://127.0.0.1:8010/api/asr")
CHUNK_BYTES = 3200


class LocalASR(KuntaiASR):
    def __init__(self, on_final, on_delta=None, on_error=None):
        super().__init__(on_final, on_delta, on_error)
        self.name = "ASR-local"
        self._ws = None
        self._ws_lock = threading.Lock()

    def start(self):
        if self._closing or self._stop.is_set():
            self.connected = False
            self.error = self.error or "local ASR closed"
            self._ready.set()
            return
        try:
            ws = connect(LOCAL_ASR_WS, open_timeout=5, close_timeout=1)
        except Exception as e:
            self.error = f"local ASR unreachable: {e}"
            self.connected = False
            self._ready.set()
            logger.warning(self.error)
            return
        with self._deliver_lock:
            if self._closing or self._stop.is_set():
                try:
                    ws.close()
                except Exception:
                    pass
                self.connected = False
                self.error = self.error or "local ASR closed"
                self._ready.set()
                return
            self._ws = ws
            self.connected = True
            self.error = None
            self._worker = threading.Thread(target=self._run, name="local-asr", daemon=True)
            self._worker.start()
            self._ready.set()
        logger.info("Local funasr ASR connected: %s", LOCAL_ASR_WS)

    def _transcribe(self, wav: bytes) -> str:
        with self._ws_lock:
            if self._ws is None:
                if self._stop.is_set() or getattr(self, "_closing", False):
                    raise RuntimeError("local ASR is closing")
                self._ws = connect(LOCAL_ASR_WS, open_timeout=5, close_timeout=1)
            with wave.open(io.BytesIO(wav), "rb") as w:
                pcm = w.readframes(w.getnframes())
            hotwords = vocab.hotwords_param()
            start = {
                "chunk_size": [5, 10, 5],
                "wav_name": "live",
                "is_speaking": True,
                "mode": "2pass",
                "itn": False,
            }
            # 只有词表非空才加字段：空词表时配置与改动前一致。
            if hotwords:
                start["hotwords"] = hotwords
            try:
                self._ws.send(json.dumps(start))
                for off in range(0, len(pcm), CHUNK_BYTES):
                    self._ws.send(pcm[off:off + CHUNK_BYTES])
                self._ws.send(json.dumps({"is_speaking": False, "mode": "2pass"}))
                msg = None
                for _ in range(60):
                    if self._stop.is_set() or getattr(self, "_closing", False):
                        raise TimeoutError("local ASR is closing")
                    try:
                        msg = self._ws.recv(timeout=0.5)
                        break
                    except TimeoutError:
                        continue
                if msg is None:
                    raise TimeoutError("local ASR recv timeout")
            except Exception:
                # A late response from this recording must not become the next transcript.
                self._close_socket()
                raise
        try:
            data = json.loads(msg)
        except Exception as exc:
            raise RuntimeError(f"local ASR invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise RuntimeError("local ASR invalid payload")
        if data.get("error"):
            raise RuntimeError(data["error"])
        text = data.get("text")
        if not isinstance(text, str):
            raise RuntimeError("local ASR response missing string text")
        return _fix_name(text.strip())

    def close(self):
        # Wake a worker blocked in recv() within ~0.5s instead of waiting for
        # the 30s recv timeout, then close the socket outside the worker's lock.
        self._stop.set()
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                logger.debug("ASR WebSocket close failed", exc_info=True)
        super().close()
        with self._ws_lock:
            self._close_socket()

    def _close_socket(self):
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                logger.debug("ASR WebSocket close failed", exc_info=True)
