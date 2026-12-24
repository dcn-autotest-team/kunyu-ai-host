"""SenseTime VAD segmented ASR WebSocket client (seed-asr-2.0).

Uses /ws/v1/audio/transcriptions, which emits one `result_final` per VAD
segment. This is what the meeting-host brain consumes; the realtime bridge
(/ws/v1/realtime/transcriptions) returns one final for the whole session.
"""
import asyncio
import json
import threading
from urllib.parse import quote

import websockets

from utils.logger import logger
from utils.sensetime import get_api_key

WS_URL = "wss://token.sensetime.com/ws/v1/audio/transcriptions"


class RealtimeASR:
    """Runs the VAD WebSocket in a dedicated thread; callbacks fire there."""

    def __init__(self, on_final, on_delta=None, on_error=None):
        self.on_final = on_final
        self.on_delta = on_delta
        self.on_error = on_error
        self._loop = None
        self._ws = None
        self._thread = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._deliver_lock = threading.RLock()
        self.connected = False
        self.error = None
        self.sent = 0
        self.dropped = 0
        self.send_errors = 0

    def start(self):
        if self._stop.is_set():
            self._ready.set()
            return
        self._thread = threading.Thread(target=self._run, name="sensetime-vad-asr", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=15)
        if not self.connected and not self._stop.is_set():
            logger.warning("SenseTime VAD ASR not ready: %s", self.error)

    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception as e:
            self.error = str(e)
            logger.exception("SenseTime VAD ASR thread failed:")
            self._ready.set()
        finally:
            self.connected = False
            try:
                self._loop.close()
            except Exception:
                pass

    async def _main(self):
        if self._stop.is_set():
            self._ready.set()
            return
        key = get_api_key()
        uri = f"{WS_URL}?access_token={quote(key, safe='')}"
        async with websockets.connect(uri, max_size=None, open_timeout=10) as ws:
            self._ws = ws
            if self._stop.is_set():
                await ws.close()
                self._ready.set()
                return
            await ws.send(json.dumps({
                "event": "task_start",
                "model": "seed-asr-2.0",
                "audio_setting": {"sample_rate": 16000, "format": "pcm", "channel": 1},
                "transcription_setting": {"recognize_mode": "auto"},
            }))
            if self._stop.is_set():
                await ws.close()
                self._ready.set()
                return
            finished_cleanly = False
            failed = False
            async for msg in ws:
                if self._stop.is_set():
                    break
                if isinstance(msg, bytes):
                    continue
                try:
                    data = json.loads(msg)
                except Exception:
                    continue
                event = data.get("event", "")
                if event == "task_started":
                    self.connected = True
                    self._ready.set()
                    logger.info("SenseTime VAD ASR connected")
                elif event == "result_final":
                    text = ((data.get("data") or {}).get("text") or "").strip()
                    if text and not self._stop.is_set():
                        logger.info("[ASR] %s", text)
                        with self._deliver_lock:
                            if not self._stop.is_set() and self.on_final:
                                self.on_final(text)
                elif event == "task_failed":
                    failed = True
                    self.error = (data.get("base_resp") or {}).get("status_msg", "task failed")
                    logger.warning("SenseTime VAD ASR task failed: %s", self.error)
                    self._ready.set()
                    if not self._stop.is_set():
                        with self._deliver_lock:
                            if not self._stop.is_set() and self.on_error:
                                self.on_error(self.error)
                    break
                elif event == "task_finished":
                    finished_cleanly = True
                    break
            self.connected = False
            self._ready.set()
            # A socket closed by the peer or the network mid-meeting must reach
            # failover now; otherwise every later PCM frame is dropped silently
            # and the host simply stops hearing the room.
            if not finished_cleanly and not failed and not self._stop.is_set():
                self.error = self.error or "SenseTime ASR connection closed"
                logger.warning("SenseTime VAD ASR connection closed")
                with self._deliver_lock:
                    if not self._stop.is_set() and self.on_error:
                        self.on_error(self.error)

    def send_pcm(self, pcm: bytes):
        if not self._ws or self._stop.is_set() or not self.connected:
            self.dropped += 1
            return
        if self._loop is None or self._loop.is_closed():
            self.dropped += 1
            return
        try:
            future = asyncio.run_coroutine_threadsafe(self._send_pcm(pcm), self._loop)
            future.add_done_callback(self._send_done)
            self.sent += 1
            if self.sent == 1 or self.sent % 100 == 0:
                logger.info("SenseTime ASR sent frames=%d dropped=%d errors=%d", self.sent, self.dropped, self.send_errors)
        except Exception:
            self.dropped += 1

    def _send_done(self, future):
        try:
            future.result()
        except Exception as e:
            self.send_errors += 1
            if self.send_errors <= 3:
                logger.warning("SenseTime ASR send failed: %s", e)

    async def _send_pcm(self, pcm: bytes):
        if self._ws:
            await self._ws.send(pcm)

    def finish(self):
        if self._loop and self._ws and not self._loop.is_closed():
            try:
                asyncio.run_coroutine_threadsafe(self._finish(), self._loop)
            except RuntimeError:
                pass

    async def _finish(self):
        if self._ws:
            await self._ws.send(json.dumps({"event": "task_finish"}))

    def close(self):
        with self._deliver_lock:
            self._stop.set()
        if self._loop and not self._loop.is_closed():
            try:
                asyncio.run_coroutine_threadsafe(self._close_ws(), self._loop)
            except RuntimeError:
                pass
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=5)
        self.connected = False

    async def _close_ws(self):
        if self._ws:
            await self._ws.close()
