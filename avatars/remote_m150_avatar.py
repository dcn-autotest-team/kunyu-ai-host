###############################################################################
#  远程渲染 Avatar —— MuseTalk 推理在 150（910B4）上，本机只做解封装 + 推轨
#
#  链路：TTS(20ms 流) → put_audio_frame 拦截 → 按句攒 WAV（句边界=事件）
#       → POST 150:18830 /render → mp4 → PyAV 解封装
#       → 视频 25fps pacer 推 push_video_frame；音频按 mp4 音轨回灌
#         push_audio_frame（is_speaking/字幕/打断信号链全部保留）
#
#  回退：render_mode: local（或 model: musetalk）即回本机 4090 渲染。
###############################################################################
import io
import os
import queue
import time
import wave
from fractions import Fraction
from threading import Thread, Lock

import numpy as np
import requests

from utils.logger import logger
from registry import register

try:
    import av as pyav
except ImportError:  # 测试环境可能无 PyAV
    pyav = None

from avatars.base_avatar import BaseAvatar, AudioFrameData


# ─── 配置（opt 透传，默认保守）───────────────────────────────────────
REMOTE_TIMEOUT_CONNECT = float(os.getenv("REMOTE_RENDER_CONNECT_TIMEOUT", "5"))
REMOTE_TIMEOUT_READ = float(os.getenv("REMOTE_RENDER_READ_TIMEOUT", "60"))
# 攒句上限（秒音频）：TTS 一句超过此时长先切出去渲，避免长句无限等
SENTENCE_MAX_SEC = float(os.getenv("REMOTE_RENDER_SENTENCE_MAX_SEC", "12"))
# 渲染失败/不可达时，本句音频是否仍走“纯音频播报”（口型停住但话不断）
AUDIO_ONLY_FALLBACK = os.getenv("REMOTE_RENDER_AUDIO_ONLY", "1").strip().lower() not in (
    "", "0", "false", "off", "no",
)


def _wav_bytes(samples: np.ndarray, sample_rate: int) -> bytes:
    """float32 [-1,1] 单声道 → WAV bytes（与 150 musetalk_server 输入一致）。"""
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


@register("avatar", "remote_m150")
class RemoteMuseAvatar(BaseAvatar):
    """渲染在 150 的 avatar：本机零 GPU。

    BaseAvatar 的 TTS/输出/录制/事件链路全部复用；只覆写：
    - put_audio_frame：拦截 TTS 20ms 帧，按句攒 WAV；
    - render：起“取片线程 + 解封装线程”，替代本地 inference/process_frames；
    - flush_talk：打断时废弃在途请求与队列；
    - inference_batch：保留签名，供 _prewarm_session 之类调用（无 GPU，空转）。
    """

    def __init__(self, opt, model=None, avatar=None):
        # BaseAvatar.__init__ 会建 TTS 与 output，不动
        super().__init__(opt)
        self.render_url = getattr(opt, "render_url", "").rstrip("/")
        if not self.render_url:
            raise ValueError("remote_m150 需要 render_url（如 http://192.168.41.150:18830）")

        # 句缓冲：TTS 帧先攒这里；句结束（收到 end 事件或达上限）才送去渲
        self._sent_buf: list[np.ndarray] = []
        self._sent_samples = 0
        self._sent_meta: dict = {}          # 句首帧带的 userdata（字幕等）
        self._sent_generation = 0           # 打断计数器：旧句整体作废
        self._buf_lock = Lock()

        # 解封装线程 → 逐帧推轨的队列：(kind, payload, eventpoint)
        self._frame_queue: "queue.Queue" = queue.Queue(maxsize=200)
        self._render_quit = None
        self._video_pacer_done = None

        # 静音期推的背景帧（从 a36 素材读第 0 张，仅 CPU）
        self._idle_frame = self._load_idle_frame(opt.avatar_id)

        logger.info("[RemoteM150] render_url=%s idle_frame=%s", self.render_url,
                    "ok" if self._idle_frame is not None else "none")

    # ── 静音背景帧（只读一张 jpg，不碰 GPU）─────────────────────────
    @staticmethod
    def _load_idle_frame(avatar_id):
        import cv2
        import glob as _glob
        path = f"./data/avatars/{avatar_id}/full_imgs"
        files = sorted(_glob.glob(os.path.join(path, "*.[jpJP][pnPN]*[gG]")),
                       key=lambda x: int(os.path.splitext(os.path.basename(x))[0]))
        if not files:
            return None
        frame = cv2.imread(files[0])
        return frame

    # ── TTS 音频拦截：按句攒 WAV ────────────────────────────────────
    def put_audio_frame(self, audio_chunk, datainfo=None):
        """覆写 BaseAudio 通路：不再进 whisper 特征管线，改按句攒。"""
        if audio_chunk is None or audio_chunk.size == 0:
            return
        meta = dict(datainfo or {})
        status = meta.get("status")
        with self._buf_lock:
            if self._sent_generation != getattr(self, "_active_generation", 0):
                # 打断后旧句残帧直接丢
                if status not in ("start",):
                    return
            if status == "start":
                self._sent_buf = []
                self._sent_samples = 0
                self._sent_meta = {k: v for k, v in meta.items() if k != "status"}
            elif not self._sent_buf and not self._sent_meta:
                # 没收到 start 也开播（如 /humanaudio 路径）：宽容起句
                self._sent_meta = {k: v for k, v in meta.items() if k != "status"}
            self._sent_buf.append(np.asarray(audio_chunk, dtype=np.float32))
            self._sent_samples += audio_chunk.size
            flush_reason = None
            if status == "end":
                flush_reason = "end"
            elif self._sent_samples >= SENTENCE_MAX_SEC * self.sample_rate:
                flush_reason = "max"
            wav_samples = np.concatenate(self._sent_buf) if flush_reason else None
            meta_out = dict(self._sent_meta)
            generation = self._active_generation if hasattr(self, "_active_generation") else 0
        if flush_reason and wav_samples is not None and wav_samples.size > 0:
            with self._buf_lock:
                self._sent_buf = []
                self._sent_samples = 0
                self._sent_meta = {}
            self._submit_sentence(wav_samples, meta_out, generation, is_end=(flush_reason == "end"))

    def _submit_sentence(self, samples: np.ndarray, meta: dict, generation: int, is_end: bool):
        """把整句 WAV 丢给渲染线程队列（不在 TTS 线程里做网络 IO）。"""
        try:
            self._render_queue.put_nowait((samples, meta, generation, is_end))
        except queue.Full:
            logger.warning("[RemoteM150] render queue full; drop sentence (%.2fs)",
                           samples.size / self.sample_rate)

    # ── 渲染编排（替代 inference + process_frames 两线程）───────────
    def render(self, quit_event):
        self.quit_event = quit_event
        self._render_quit = quit_event
        self._active_generation = 0
        self._render_queue: "queue.Queue" = queue.Queue(maxsize=8)
        # TTS 线程由 BaseAvatar 语义启动（文本→音频帧的唯一驱动源）
        self.init_customindex()
        self.tts.render(quit_event)
        self.output.start()

        fetcher = Thread(target=self._fetch_loop, name="remote-fetch", daemon=True)
        fetcher.start()

        # 解封装 + pacer 在本线程做：出帧节奏 40ms/帧，与本地 process_frames 对齐
        while not quit_event.is_set():
            try:
                item = self._frame_queue.get_nowait()
            except queue.Empty:
                # 空闲也要按 25fps 推背景帧：WebRTC 视频轨 40ms 一帧，
                # 若这里每秒只补几帧，浏览器侧 fps 会掉到 4 左右（曾实测）。
                if self._idle_frame is not None:
                    self.output.push_video_frame(self._idle_frame)
                time.sleep(0.04)
                continue
            kind = item[0]
            if kind == "audio":
                _, pcm, eventpoint = item
                self.speaking = True
                self.output.push_audio_frame(pcm, eventpoint)
                self.record_audio_data(pcm)
                # 音频块按真实播放节奏出队：20ms 一块。音频轨 pacer 只保证
                # “不早于”该时刻，但入队过快会灌满 100 帧轨队列（≈2s 提前量），
                # 也会让 video 轨积压 —— 这里主动按 20ms 节流。
                time.sleep(0.02)
            elif kind == "video":
                _, frame, idx = item
                self.output.push_video_frame(frame)
                self.record_video_data(frame)
                if idx is not None:
                    self._maybe_end_speaking(idx)
                # 视频块 40ms 一帧；音频已在自己的 sleep 对齐，视频同样节流
                time.sleep(0.02)
            elif kind == "sentence_end":
                self.speaking = False
        self.output.stop()
        logger.info("[RemoteM150] render loop stop")

    # ── 取片线程：POST /render → 解封装 → 逐帧入队 ──────────────────
    def _fetch_loop(self):
        quit = self._render_quit
        while not quit.is_set():
            try:
                item = self._render_queue.get(timeout=1)
            except queue.Empty:
                continue
            self._fetch_one(item)

    def _fetch_one(self, item):
        samples, meta, generation, is_end = item
        if generation != self._active_generation:
            logger.info("[RemoteM150] drop stale sentence gen=%d", generation)
            return
        t0 = time.perf_counter()
        mp4 = None
        try:
            wav = _wav_bytes(samples, self.sample_rate)
            res = requests.post(
                f"{self.render_url}/render",
                data=wav,
                headers={"Content-Type": "application/octet-stream"},
                timeout=(REMOTE_TIMEOUT_CONNECT, REMOTE_TIMEOUT_READ),
            )
            if res.status_code == 200:
                mp4 = res.content
                logger.info("[RemoteM150] render ok: audio=%.2fs gen=%.2fs bytes=%d",
                            samples.size / self.sample_rate,
                            time.perf_counter() - t0, len(mp4))
            else:
                logger.error("[RemoteM150] render HTTP %s", res.status_code)
        except Exception as e:
            logger.error("[RemoteM150] render failed: %s", e)
        if mp4:
            self._decode_and_feed(mp4, meta, generation)
        elif AUDIO_ONLY_FALLBACK:
            # 150 不可达：口型停住，话不断 —— 音频直接推轨
            logger.warning("[RemoteM150] audio-only fallback for this sentence")
            self._feed_audio_only(samples, meta, is_end)
        elif is_end:
            self._frame_queue.put(("sentence_end", None, None))

    # ── PyAV 解封装：视频帧 + 音频帧按时间轴入队 ─────────────────────
    def _decode_and_feed(self, mp4: bytes, meta: dict, generation: int):
        if pyav is None:
            logger.error("[RemoteM150] PyAV unavailable; audio-only")
            return
        try:
            container = pyav.open(io.BytesIO(mp4))
        except Exception as e:
            logger.error("[RemoteM150] mp4 open failed: %s", e)
            return
        v_frames = []
        a_pcm = []
        a_sr = 16000
        try:
            for frame in container.decode():
                if generation != self._active_generation:
                    return
                if isinstance(frame, pyav.video.frame.VideoFrame):
                    v_frames.append(frame)
                elif isinstance(frame, pyav.audio.frame.AudioFrame):
                    arr = frame.to_ndarray().reshape(-1)
                    if frame.sample_rate != 16000:
                        import resampy
                        arr = resampy.resample(arr.astype(np.float32),
                                               sr_orig=frame.sample_rate, sr_new=16000)
                        a_sr = 16000
                    a_pcm.append(arr)
        finally:
            container.close()
        if not v_frames and not a_pcm:
            logger.error("[RemoteM150] decoded nothing from mp4")
            return

        # 音频：整句 PCM 一次性可拿到 → 切 20ms 帧，事件只在句首/句尾
        audio_all = np.concatenate(a_pcm).astype(np.float32) if a_pcm else None
        n_video = len(v_frames)
        video_done = [False]

        # 视频节奏与音频按“帧号对应音频时刻”交错入队：
        # 视频帧 i 的播放时刻 = i/25；音频块 j 的时刻 = j*0.02 —— 数值相同。
        total_steps = max(n_video,
                          int(audio_all.size / self.chunk) if audio_all is not None else 0)
        for step in range(total_steps):
            if generation != self._active_generation:
                return
            if self._render_quit is not None and self._render_quit.is_set():
                return
            # 该时刻的视频帧
            if step < n_video:
                img = v_frames[step].to_ndarray(format="bgr24")
                end_flag = (step == total_steps - 1)
                self._frame_queue.put(("video", img, "sentence_end" if end_flag else None))
            # 该时刻的音频块
            if audio_all is not None:
                start = step * self.chunk
                seg = audio_all[start:start + self.chunk]
                if seg.size:
                    if seg.size < self.chunk:
                        seg = np.pad(seg, (0, self.chunk - seg.size))
                    ep = dict(meta)
                    if step == 0:
                        ep["status"] = "start"
                    elif step == total_steps - 1:
                        ep["status"] = "end"
                    self._frame_queue.put(("audio", (seg * 32767.0).astype(np.int16), ep))
        # 视频帧数不足时补 end 音频事件由上面循环兜住；音频不足则视频已带 end
        self._frame_queue.put(("sentence_end", None, None))

    def _feed_audio_only(self, samples: np.ndarray, meta: dict, is_end: bool):
        steps = int(np.ceil(samples.size / self.chunk))
        for step in range(steps):
            if self._render_quit is not None and self._render_quit.is_set():
                return
            seg = samples[step * self.chunk:(step + 1) * self.chunk]
            if seg.size < self.chunk:
                seg = np.pad(seg, (0, self.chunk - seg.size))
            ep = dict(meta)
            if step == 0:
                ep["status"] = "start"
            elif step == steps - 1:
                ep["status"] = "end"
            self._frame_queue.put(("audio", (seg * 32767.0).astype(np.int16), ep))
        if is_end:
            self._frame_queue.put(("sentence_end", None, None))

    def _maybe_end_speaking(self, flag):
        if flag == "sentence_end":
            self.speaking = False

    # ── 打断：废弃在途句与已入队帧 ──────────────────────────────────
    def flush_talk(self):
        # 先涨 generation：取片线程/解封装循环会自查并放弃
        if hasattr(self, "_active_generation"):
            self._active_generation += 1
        with self._buf_lock:
            self._sent_buf = []
            self._sent_samples = 0
            self._sent_meta = {}
        # TTS 队列清空（复用基类语义）
        super().flush_talk()
        # 在途渲染请求与已解封装待推的帧全部丢弃
        for q_name in ("_render_queue", "_frame_queue"):
            q = getattr(self, q_name, None)
            if q is None:
                continue
            dropped = 0
            while True:
                try:
                    q.get_nowait()
                    dropped += 1
                except queue.Empty:
                    break
            if dropped:
                logger.info("[RemoteM150] flush dropped %d items from %s", dropped, q_name)
        self.speaking = False

    # ── 兼容接口：prewarm / warm_up 调用空转 ────────────────────────
    def inference_batch(self, index, audiofeat_batch):
        return None

    def get_avatar_length(self):
        return 1


# ─── 模块级接口（app.py 按此约定 import）────────────────────────────
def load_model():
    return None


def load_avatar(avatar_id):
    return None


def warm_up(batch_size, model):
    logger.info("[RemoteM150] warm_up skipped (no local GPU)")
