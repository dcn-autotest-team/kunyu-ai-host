###############################################################################
#  Copyright (C) 2024 LiveTalking@lipku https://github.com/lipku/LiveTalking
#  email: lipku@foxmail.com
# 
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#  
#       http://www.apache.org/licenses/LICENSE-2.0
# 
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
###############################################################################

import asyncio
import json
import math
import os
import threading
import time
from collections import deque
from typing import Tuple, Dict, Optional, Set, Union
import queue
from av.frame import Frame
from av.packet import Packet
from av import AudioFrame
import fractions
import numpy as np

from utils import trace

AUDIO_PTIME = 0.020  # 20ms audio packetization
# A sparse sender can strand the last ~310 ms in Opus / receiver buffers.
# Drain only after end or interrupt; never append padding to programme PCM.
AUDIO_DRAIN_PACKETS = 20
VIDEO_CLOCK_RATE = 90000
# 与 avatar/renderserver 的 KUNYU_RENDER_FPS 保持一致；25 为历史默认。
_VIDEO_FPS_RAW = os.getenv("KUNYU_RENDER_FPS",
                           os.getenv("REMOTE_RENDER_FPS", "25"))
try:
    VIDEO_FPS = int(_VIDEO_FPS_RAW)
except (TypeError, ValueError):
    VIDEO_FPS = 25
if VIDEO_FPS not in (25, 30):
    VIDEO_FPS = 25
VIDEO_PTIME = 1.0 / VIDEO_FPS
# exact RTP ticks per frame (90000/30=3000); int(VIDEO_PTIME*90000) would
# truncate to 2999 and slowly drift A/V over a long meeting.
VIDEO_TICKS = VIDEO_CLOCK_RATE // VIDEO_FPS
VIDEO_TIME_BASE = fractions.Fraction(1, VIDEO_CLOCK_RATE)
SAMPLE_RATE = 16000
AUDIO_TIME_BASE = fractions.Fraction(1, SAMPLE_RATE)

#from aiortc.contrib.media import MediaPlayer, MediaRelay
#from aiortc.rtcrtpsender import RTCRtpSender
from aiortc import (
    MediaStreamTrack,
)
from aiortc.mediastreams import MediaStreamError

from utils.logger import logger as mylogger


class PlayerStreamTrack(MediaStreamTrack):
    """
    A video track that returns an animated flag.
    """

    def __init__(self, player, kind):
        super().__init__()  # don't forget this!
        self.kind = kind
        self._player = player
        self._queue = queue.Queue(maxsize=100)
        self._queue_lock = threading.Lock()
        self._queue_generation = 0
        self._sent_audio = False
        self._drain_packets = 0
        self.current_frame_count = 0
        # 停顿探针的 duck 窗口：只静音音频帧，视频/句子事件/PTS 都不动。
        # 没有消费者时只留一个截止时间，不阻塞、不 flush、不入队。
        self._duck_lock = threading.Lock()
        self._duck_until = 0.0
        self.ducked_frames = 0
        # 监控用：累计发送帧数 + 最近 1 秒实际发帧率（不参与播放逻辑）
        self.sent_total = 0
        self.fps = 0.0
        self._fps_window_start = time.perf_counter()
        self._fps_window_count = 0
        # 最近 240 个视频帧的发出时刻，用于 p99 出帧间隔（不逐帧落盘）
        self._frame_times = deque(maxlen=240)
        if self.kind == 'video':
            self.framecount = 0
            self.lasttime = time.perf_counter()
            self.totaltime = 0
    
    _start: float
    _timestamp: int

    async def next_timestamp(self) -> Tuple[int, fractions.Fraction]:
        if self.readyState != "live":
            raise MediaStreamError
        period = VIDEO_PTIME if self.kind == 'video' else AUDIO_PTIME
        clock = VIDEO_CLOCK_RATE if self.kind == 'video' else SAMPLE_RATE
        time_base = VIDEO_TIME_BASE if self.kind == 'video' else AUDIO_TIME_BASE
        now = time.monotonic()
        if not hasattr(self, "_timestamp"):
            self._start = now
            self._timestamp = 0
            mylogger.info('%s start:%f', self.kind, self._start)
        else:
            # 在分片供给中断期间，同步音视频的时钟到实际时间；不能把
            # 之前停顿的音频帧按旧时间戳快速补发，导致音画轨长期错位。
            expected = self.current_frame_count + 1
            elapsed = int((now - self._start) / period)
            self.current_frame_count = max(expected, elapsed)
            ticks = (VIDEO_TICKS if self.kind == "video"
                     else int(AUDIO_PTIME * SAMPLE_RATE))
            self._timestamp = self.current_frame_count * ticks
            wait = self._start + self.current_frame_count * period - now
            if wait > 0:
                await asyncio.sleep(wait)
        return self._timestamp, time_base

    async def recv(self) -> Union[Frame, Packet]:
        with self._queue_lock:
            player = self._player
        if player is None or self.readyState != "live":
            raise MediaStreamError
        player._start(self)
        while self.readyState == "live":
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                if not self._drain_packets:
                    await asyncio.sleep(0.005)
                    continue
                item = None
            pts, time_base = await self.next_timestamp()
            if self.readyState != "live":
                raise MediaStreamError
            if item is None:
                # The next real frame may have arrived while waiting for this tick.
                with self._queue_lock:
                    try:
                        item = self._queue.get_nowait()
                    except queue.Empty:
                        if not self._drain_packets:
                            continue
                        self._drain_packets -= 1
                        quiet = AudioFrame(format="s16", layout="mono",
                                           samples=round(SAMPLE_RATE * AUDIO_PTIME))
                        quiet.planes[0].update(bytes(quiet.planes[0].buffer_size))
                        quiet.sample_rate = SAMPLE_RATE
                        quiet.pts, quiet.time_base = pts, time_base
                        return quiet
            frame, eventpoint, generation = item
            if frame is None:
                self.stop()
                raise MediaStreamError
            # 打断可能发生在等待时间戳期间，不能再发旧帧或旧字幕。
            notify_player = None
            with self._queue_lock:
                if generation != self._queue_generation:
                    continue
                frame.pts = pts
                frame.time_base = time_base
                if self.kind == "audio":
                    self._sent_audio = True
                    self._drain_packets = (AUDIO_DRAIN_PACKETS if eventpoint
                                           and eventpoint.get("status") == "end" else 0)
                if eventpoint and self._player is not None:
                    notify_player = self._player
            # 外部 notify 回调可能重入 enqueue/flush，必须在释放队列锁之后调用；
            # 使用锁内读取到的稳定 player 引用，避免 stop() 清空 _player 的 TOCTOU。
            if notify_player is not None and self.readyState == "live":
                notify_player.notify(eventpoint)
            if (self.kind == 'audio' and eventpoint
                    and eventpoint.get("status") == "start"
                    and eventpoint.get("_trace_id")):
                trace.event("webrtc_audio_start",
                            trace_id=eventpoint.get("_trace_id"),
                            turn_id=eventpoint.get("_turn_id"),
                            kind=eventpoint.get("kind"))
            if self.kind == 'audio':
                # duck 只把这一帧的样本清零（仍按原 PTS 发出、事件照旧 notify），
                # 这样音画时钟、字幕和句子状态都与基线一致。
                self._apply_duck(frame)
                self._report_playback(frame, player)
            if self.kind == 'video':
                self.totaltime += (time.perf_counter() - self.lasttime)
                self.framecount += 1
                self.sent_total += 1
                self.lasttime = time.perf_counter()
                self._frame_times.append(self.lasttime)
                self._fps_window_count += 1
                window = self.lasttime - self._fps_window_start
                if window >= 1.0:
                    self.fps = self._fps_window_count / window
                    self._fps_window_start = self.lasttime
                    self._fps_window_count = 0
                if self.framecount==100:
                    mylogger.info(f"------actual avg final fps:{self.framecount/self.totaltime:.4f}")
                    self.framecount = 0
                    self.totaltime=0
            return frame
        raise MediaStreamError
    
    def stop(self):
        super().stop()
        self._clear_duck()
        # Drain & delete remaining frames（与 enqueue/flush_pending 共用队列锁）
        with self._queue_lock:
            while True:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
            player, self._player = self._player, None
        if player is not None:
            player._stop(self)

    # ── 停顿探针输出侧 duck ──────────────────────────────────
    def duck(self, ms):
        """静音接下来 ``ms`` 毫秒的音频帧（视频与句子事件完全不动）。

        只设定截止时间，不阻塞、不清队列、不通知任何事件。无消费者或队列
        满时同样安全：生产者照旧受队列背压，duck 到期自然失效。
        """
        if self.kind != 'audio' or self.readyState != "live":
            return False
        try:
            ms = float(ms)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(ms) or ms <= 0:
            return False
        ms = min(max(ms, 1.0), 1000.0)
        deadline = time.monotonic() + ms / 1000.0
        with self._duck_lock:
            self._duck_until = max(self._duck_until, deadline)
        return True

    def duck_active(self) -> bool:
        with self._duck_lock:
            return bool(self._duck_until) and time.monotonic() < self._duck_until

    def _clear_duck(self) -> None:
        with self._duck_lock:
            self._duck_until = 0.0

    def _apply_duck(self, frame) -> bool:
        """把音频帧样本清零但保留帧/时间戳；返回是否被 duck。"""
        if not self.duck_active():
            return False
        try:
            frame.planes[0].update(bytes(frame.planes[0].buffer_size))
            self.ducked_frames += 1
            return True
        except Exception:
            # 格式异常时退回原帧，别让探针影响正常播出。
            mylogger.exception("duck mute failed; disabling duck window")
            self._clear_duck()
            return False

    def _report_playback(self, frame, player) -> None:
        """把“真正发到网络”的音频 RMS 报给 HumanPlayer，供停顿探针校准。"""
        report = getattr(player, "report_playback", None)
        if not callable(report):
            return
        try:
            samples = frame.to_ndarray().astype(np.float32)
            if samples.size == 0:
                return
            report(float(np.sqrt(np.mean(samples ** 2))) / 32768.0)
        except Exception:
            return

    def enqueue(self, frame, eventpoint=None):
        with self._queue_lock:
            if self.readyState == "live":
                try:
                    self._queue.put_nowait((frame, eventpoint, self._queue_generation))
                    return True
                except queue.Full:
                    # Producer decides whether to wait; legacy outputs may drop.
                    return False
            return False

    def flush_pending(self):
        # 打断/flush 后不应继续静音新一句的开头。
        self._clear_duck()
        with self._queue_lock:
            self._queue_generation += 1
            if self._sent_audio:
                self._drain_packets = AUDIO_DRAIN_PACKETS
            while True:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break

    def stats(self) -> dict:
        """给后台监控用的轻量快照；只读计数，不改变播放状态。"""
        with self._queue_lock:
            queue_depth = self._queue.qsize()
        age_ms = None
        gap_p99 = max_gap = None
        if self.kind == 'video':
            lasttime = getattr(self, 'lasttime', None)
            if lasttime is not None:
                age_ms = round((time.perf_counter() - lasttime) * 1000, 1)
            times = list(self._frame_times)
            if len(times) > 1:
                gaps = sorted((b - a) * 1000 for a, b in zip(times, times[1:]))
                gap_p99 = round(gaps[min(len(gaps) - 1, int(len(gaps) * 0.99))], 1)
                max_gap = round(gaps[-1], 1)
        return {
            "kind": self.kind,
            "frames_sent": self.sent_total,
            "fps": round(self.fps, 1),
            "queue_depth": queue_depth,
            "last_frame_age_ms": age_ms,
            "gap_p99_ms": gap_p99,
            "max_gap_ms": max_gap,
        }

def player_worker_thread(
    quit_event,
    container
):
    container.render(quit_event)

class HumanPlayer:

    def __init__(
        self, avatar_session, format=None, options=None, timeout=None, loop=False, decode=True
    ):
        self.__thread: Optional[threading.Thread] = None
        self.__thread_quit: Optional[threading.Event] = None

        # examine streams
        self.__started: Set[PlayerStreamTrack] = set()
        self.__audio: Optional[PlayerStreamTrack] = None
        self.__video: Optional[PlayerStreamTrack] = None

        self.__audio = PlayerStreamTrack(self, kind="audio")
        self.__video = PlayerStreamTrack(self, kind="video")

        self.__container = avatar_session
        if hasattr(self.__container, 'output'):
            self.__container.output._player = self
        # 最近一次真正发出的音频 RMS；停顿探针用它估计“当前播报能量”。
        # 保留约 100ms（5×20ms）的滑动均值，和采集侧 100ms 帧对齐。
        self._level_lock = threading.Lock()
        self._playback_rms = 0.0
        self._playback_at = 0.0
        self._playback_hist = deque(maxlen=5)

    def push_video(self, frame):
        from av import VideoFrame
        new_frame = VideoFrame.from_ndarray(frame, format="bgr24")
        return self.__video.enqueue(new_frame)

    def push_audio(self, frame, eventpoint=None):
        from av import AudioFrame
        new_frame = AudioFrame(format='s16', layout='mono', samples=frame.shape[0])
        new_frame.planes[0].update(frame.tobytes())
        new_frame.sample_rate = 16000
        return self.__audio.enqueue(new_frame, eventpoint)

    def get_buffer_size(self) -> int:
        return self.__video._queue.qsize()

    def queue_depths(self):
        """(audio_frames, video_frames) waiting in the two sender tracks."""
        try:
            return (self.__audio.stats().get('queue_depth'),
                    self.__video.stats().get('queue_depth'))
        except Exception:
            return (None, None)

    def flush_pending(self):
        self.__audio.flush_pending()
        self.__video.flush_pending()

    # ── 停顿探针接口（HostRunner 通过 avatar.output 取到） ─────
    def duck(self, ms):
        """透传给音频轨道：静音 ms 毫秒音频帧，视频/事件不变。"""
        if self.__audio is None:
            return False
        return bool(self.__audio.duck(ms))

    def playback_level(self):
        """返回 (最近播出 RMS, monotonic 时间戳)；从未播出过返回 None。"""
        with self._level_lock:
            if self._playback_at <= 0:
                return None
            return self._playback_rms, self._playback_at

    def report_playback(self, rms):
        """PlayerStreamTrack.recv 在帧真正发出后调用。"""
        try:
            value = max(0.0, float(rms))
        except (TypeError, ValueError):
            return
        with self._level_lock:
            self._playback_hist.append(value)
            self._playback_rms = sum(self._playback_hist) / len(self._playback_hist)
            self._playback_at = time.monotonic()

    def notify(self,eventpoint):
        if self.__container is not None:
            self.__container.notify(eventpoint)

    @property
    def audio(self) -> MediaStreamTrack:
        """
        A :class:`aiortc.MediaStreamTrack` instance if the file contains audio.
        """
        return self.__audio

    @property
    def video(self) -> MediaStreamTrack:
        """
        A :class:`aiortc.MediaStreamTrack` instance if the file contains video.
        """
        return self.__video

    def _start(self, track: PlayerStreamTrack) -> None:
        self.__started.add(track)
        if self.__thread is None:
            self.__log_debug("Starting worker thread")
            self.__thread_quit = threading.Event()
            self.__thread = threading.Thread(
                name="media-player",
                daemon=True,
                target=player_worker_thread,
                args=(
                    self.__thread_quit,
                    self.__container
                ),
            )
            self.__thread.start()

    def _stop(self, track: PlayerStreamTrack) -> None:
        self.__started.discard(track)

        if not self.__started and self.__thread is not None:
            self.__log_debug("Stopping worker thread")
            self.__thread_quit.set()

    async def close(self):
        self.audio.stop()
        self.video.stop()
        if self.__thread is not None:
            self.__thread_quit.set()
            await asyncio.to_thread(self.__thread.join, 3.0)
            if self.__thread.is_alive():
                mylogger.warning("WebRTC render worker did not stop within 3 seconds")

    def __log_debug(self, msg: str, *args) -> None:
        mylogger.debug(f"HumanPlayer {msg}", *args)
