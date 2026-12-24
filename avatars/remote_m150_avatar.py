###############################################################################
#  远程 MuseTalk：流式 TTS PCM → 有界分块 → /render MP4 → WebRTC 音视频帧
###############################################################################
from collections import deque
import io
import os
import queue
import time
import uuid
import wave
from threading import BoundedSemaphore, Event, Lock, Thread, get_ident, local

import numpy as np
import requests

from utils.logger import logger
from utils.storage import data_root
from server.avatar_paths import avatar_directory
from utils import trace
from utils.image import mirror_index
from registry import register

try:
    import av as pyav
except ImportError:
    pyav = None

from avatars.base_avatar import BaseAvatar

REMOTE_TIMEOUT_CONNECT = float(os.getenv("REMOTE_RENDER_CONNECT_TIMEOUT", "5"))
REMOTE_TIMEOUT_READ = float(os.getenv("REMOTE_RENDER_READ_TIMEOUT", "60"))
# 首片屏障会等 /render；渲染服务卡死时不能把整句音频一起等 60s。
# 超时按 audio-only 放行，下一片继续正常渲染。瞬时失败会重试一次，
# 重试上限单独封顶，避免服务端冷启动/串行时首片一直卡到 60s。
REMOTE_TIMEOUT_READ_FIRST = float(os.getenv("REMOTE_RENDER_READ_TIMEOUT_FIRST", "8"))
REMOTE_TIMEOUT_READ_RETRY = min(
    REMOTE_TIMEOUT_READ,
    max(REMOTE_TIMEOUT_READ_FIRST,
        float(os.getenv("REMOTE_RENDER_READ_TIMEOUT_RETRY", "20"))))
SENTENCE_MAX_SEC = float(os.getenv("REMOTE_RENDER_SENTENCE_MAX_SEC", "12"))
# 首片短、后续片较长，优先选择静音处。设为 0 可退回按句/上限送渲。
# 实测 TTS 供给比 p50 1.14x（最慢句 1.05x）：首片 2.1s 给下一片留出
# 播放期内的攒片余量；供给掉到 1.0x 附近时才容易在句尾出现空档。
FIRST_CHUNK_SEC = float(os.getenv("REMOTE_RENDER_FIRST_CHUNK_SEC", "2.1"))
# 后续片 1.6s：TTS 供给约 1.1x、单片渲染约 0.7s，1.6s 片可在上一片播完前
# 完成下一片；2.4s 片实测在第二片处出现 0.57–0.78s 空档（2026-12-06）。
CHUNK_SEC = float(os.getenv("REMOTE_RENDER_CHUNK_SEC", "1.6"))
# 切分下限。首片 1.6s / 后续 1.2s：只调小上限不足以提前切出下一片。
FIRST_CHUNK_MIN_SEC = float(os.getenv("REMOTE_RENDER_FIRST_MIN_SEC", "1.6"))
CHUNK_MIN_SEC = float(os.getenv("REMOTE_RENDER_CHUNK_MIN_SEC", "1.2"))
# 下一片预渲染：播放当前片期间，用空闲的 fetch 线程提前 POST 队列头。
# 只缓存 MP4 bytes，不提前解码、不改 audio-first/continuity/context 状态；
# 同一时刻最多领先一片，当前片的请求仍先行。设 0 回退为逐片串行。
PREFETCH_ENABLED = os.getenv("REMOTE_RENDER_PREFETCH", "1").strip().lower() not in (
    "", "0", "false", "off", "no",
)
_UNSET = object()
SILENCE_RMS = float(os.getenv("REMOTE_RENDER_SILENCE_RMS", "0.012"))
AUDIO_ONLY_FALLBACK = os.getenv("REMOTE_RENDER_AUDIO_ONLY", "1").strip().lower() not in (
    "", "0", "false", "off", "no",
)

# ── cross-chunk continuity (needs render service api>=2) ────────────────────
# start_frame is sent as a request header: an old render server ignores
# unknown headers, so this client can be rolled out before the server.
CONTINUITY = os.getenv("REMOTE_RENDER_CONTINUITY", "1").strip().lower() not in (
    "", "0", "false", "off", "no",
)
# Optional leading PCM (same speech) used only as Whisper context.  0 = off.
# 200 ms is the recommended first trial value; see design.md.
CONTEXT_MS = max(0.0, float(os.getenv("REMOTE_RENDER_CONTEXT_MS", "0")))
# 输出帧率：25 为历史基线，30 提升口型/待机的观感；渲染服务和
# server/webrtc.py 的播放时钟必须使用同一个 KUNYU_RENDER_FPS。
# 素材（latents/full_imgs）仍是 25 fps，时间轴按 SOURCE_FPS 映射。
_RENDER_FPS_RAW = os.getenv("KUNYU_RENDER_FPS",
                            os.getenv("REMOTE_RENDER_FPS", "25"))
try:
    RENDER_FPS = int(_RENDER_FPS_RAW)
except (TypeError, ValueError):
    RENDER_FPS = 25
try:
    SOURCE_FPS = int(os.getenv("REMOTE_RENDER_SOURCE_FPS", "25"))
except (TypeError, ValueError):
    SOURCE_FPS = 25
if RENDER_FPS not in (25, 30):
    RENDER_FPS = 25
# While speaking, a render/queue stall holds the last video frame instead of
# pushing material frame 0 (the idle frame).  Without this, a late next chunk
# still flashes frame 0 between two otherwise continuous chunks.
HOLD_FRAME = os.getenv("REMOTE_RENDER_HOLD_FRAME", "1").strip().lower() not in (
    "", "0", "false", "off", "no",
)

# ── fixed-line A/V cache (HOST_FIXED_CACHE=0 keeps the legacy path) ──────────
FIXED_CACHE_ENABLED = os.getenv("HOST_FIXED_CACHE", "0").strip().lower() not in (
    "", "0", "false", "off", "no",
)
FIXED_CACHE_DIR = os.getenv("HOST_FIXED_CACHE_DIR", "meeting_host/cache")
FIXED_CACHE_KINDS = tuple(
    k.strip() for k in os.getenv("HOST_FIXED_CACHE_KINDS", "opening,closing").split(",")
    if k.strip()
)
FIXED_CACHE_LOG = os.getenv("HOST_FIXED_CACHE_LOG", "0").strip().lower() in (
    "1", "true", "yes", "on",
)

# ── audio-first + video async (REMOTE_RENDER_AUDIO_FIRST=0 keeps today) ──────
try:
    from avatars.audio_first import (
        AudioFirstSettings, AUDIO_STEP, should_drop_due, should_resync_due,
        frame_due_at, startup_reserve_sec,
    )
except Exception:  # a broken optional helper must not stop the avatar
    AudioFirstSettings = None
    AUDIO_STEP = 0.020

    def should_drop_due(due_at, now, policy, tolerance_sec=0.040):
        return False

    def should_resync_due(due_at, now, started, max_lag_sec):
        return False

    def startup_reserve_sec(base, decode_lead, long_lead, meta=None,
                            long_kinds=(), long_min_chars=60):
        return max(base, decode_lead)

    def frame_due_at(t0, start_step, frame_index, now):
        return now

AF = AudioFirstSettings.from_env() if AudioFirstSettings else None
AUDIO_FIRST = bool(AF and AF.enabled)
AV_TRACE = str(os.getenv('KUNYU_AV_TRACE', '0')).strip().lower() not in (
    '', '0', 'false', 'off', 'no')
AUDIO_FIRST_LOOKAHEAD = AF.lookahead_sec if AF else 0.25
AUDIO_FIRST_VIDEO = AF.video if AF else "drop"
AUDIO_FIRST_MAX_CHUNK = AF.max_chunk_sec if AF else 2.4
AUDIO_FIRST_STARTUP_RESERVE = AF.startup_reserve_sec if AF else 0.0
# Long scripted lines (opening/advance/...) have a larger render first cut and
# more TTS lookahead; a shorter reserve still covers the render while cutting
# audible onset. Short Q&A answers keep the full reserve to cover TTS chunk
# delivery jitter.
AUDIO_FIRST_STARTUP_RESERVE_LONG = float(os.getenv(
    "REMOTE_RENDER_AUDIO_FIRST_STARTUP_RESERVE_LONG", "0.65"))
AUDIO_FIRST_LONG_KINDS = ("opening", "closing", "advance", "time_check", "prompt")
# 首片渲染完成后再开音频时钟；这段 lead 覆盖 MP4 解码和首帧入队。
# 旧行为是 PCM 先入 pacer、/render 后发，短回答会“音频先出 0.5–1.8s、
# 口型在后面追”。见 2026-12-07 A/V 对齐修复。
AUDIO_FIRST_DECODE_LEAD = max(
    0.0, float(os.getenv("REMOTE_RENDER_AUDIO_FIRST_DECODE_LEAD", "0.20")))
# 长句（chat 90 字片段/开场等）第一片的 render 要到 1.0s 左右；音频若只等
# 0.2s 就起播，第 2/3 片会在音频已经走过片头后才解码，触发成串 resync
# drops（实测 35 帧/句）。长句多等 1.0s 让 render 先跑一片；短回答仍用
# 0.2s，避免把 final->audio 延迟推过 3.2s 门禁。
AUDIO_FIRST_LONG_DECODE_LEAD = max(
    0.0, float(os.getenv("REMOTE_RENDER_LONG_DECODE_LEAD", "1.0")))
AUDIO_FIRST_LONG_MIN_CHARS = max(
    1, int(os.getenv("REMOTE_RENDER_LONG_MIN_CHARS", "60")))
# 首帧之后允许提前 2 帧进入 WebRTC 视频队列，吸收 20ms 调度抖动；
# 0 = 严格到 due 才入队（旧行为，queue_depth 常年 1）。
VIDEO_QUEUE_LEAD = max(
    0.0, float(os.getenv("REMOTE_RENDER_VIDEO_QUEUE_LEAD", "0.066")))
# 渲染供给比（渲染墙钟秒 / 音频秒）的近期指数平均，只供 TTS 自适应渲染前瞻读，
# 不参与本文件的调度决策（2026-12-24）。
RENDER_SUPPLY_EMA_ALPHA = min(1.0, max(0.05, float(
    os.getenv("REMOTE_RENDER_SUPPLY_EMA_ALPHA", "0.4") or 0.4)))
RENDER_SUPPLY_RATIO_MAX = 2.0
# 音频优先模式下，视频帧晚到多少还能显示。默认 1 帧（40ms@25fps）会在
# 分片起点/解码抖动时丢帧，看起来像“跳帧”；放宽到 2 帧（80ms@25）只增加
# 最多 80ms 视频滞后，不改变音频时钟，明显更不容易出现跳帧。
VIDEO_DROP_TOLERANCE = max(
    1.0 / float(RENDER_FPS or 25),
    float(os.getenv("REMOTE_RENDER_VIDEO_DROP_TOLERANCE", "0.08")))
# delay 策略的“有界追帧”：已经出过画面后，落后音频时钟超过该阈值的帧直接
# 丢弃，让内容重新锚定到音频，而不是像纯 delay 那样把不同步一直累积下去。
# 首片/首句不受影响（播放开始前不丢帧），所以不会重演纯 drop 的“整句冻住”。
# 0 = 关闭（保留旧 delay 语义，供 A/B 对照）。
VIDEO_RESYNC_LAG_SEC = max(0.0, float(os.getenv(
    "REMOTE_RENDER_VIDEO_RESYNC_LAG_SEC", "0.25")))

# 推帧节拍按帧率算，不按毫秒写死：30fps 下一帧 33.3ms，20ms 固定等待会让
# 循环错过 due 时刻，表现为"停一下再跳"。任何空洞不得超过 1.15 帧；超时
# 就重推上一帧，保持稳定节奏。
VIDEO_STEP_SEC = 1.0 / float(RENDER_FPS or 25)
AF_STALL_AFTER = (float(os.getenv("REMOTE_RENDER_STALL_AFTER_FRAMES", "1.15"))
                  * VIDEO_STEP_SEC)
AF_IDLE_MIN_STEP = (float(os.getenv("REMOTE_RENDER_IDLE_MIN_FRAMES", "0.9"))
                    * VIDEO_STEP_SEC)
AF_SLICE_WAIT = min(0.005, VIDEO_STEP_SEC / 4.0)
# 发送队列里最多允许多少帧视频在排队（帧）。超过就不再补重复帧，
# 避免像 exp1 那样把视频堆成几秒、越播越落后。
AF_QUEUE_CAP = int(os.getenv("REMOTE_RENDER_VIDEO_QUEUE_CAP", "3"))
# 发送队列里常驻的目标帧数：2 帧在 30fps 下是 67ms，既够抗抖动又不会迟到。
AF_QUEUE_TARGET = max(1, int(os.getenv("REMOTE_RENDER_VIDEO_QUEUE_TARGET", "2")))
# 解码后的原始帧队列。旧值 8 帧（267ms@30fps）会把解码线程卡在播放速度上：
# 每片 MP4 解码到 8 帧就阻塞，后面的 /render 结果无法继续解码，fetch 线程
# 又被 _af_video_sources(4) 卡住，整条渲染管线退化成“跟着播放走”。
# 实测旧值 300 字 live TTS 会累计 500+ resync drops；64 帧（2.1s）留够
# 一片 render 的余量后 0 drops。放大后解码线程能一次把整片帧释放出来。
AF_RAW_QUEUE = max(8, int(os.getenv("REMOTE_RENDER_RAW_QUEUE", "64")))
AF_SOURCE_QUEUE = max(4, int(os.getenv("REMOTE_RENDER_SOURCE_QUEUE", "16")))


class _PlaybackTurn:
    """Compressed/PCM work awaiting its turn; never buffer decoded future images."""
    def __init__(self):
        self.jobs = deque()
        self.draining = False
        self.has_pcm = False
        self._render_tail = None
        self._af_fetch_clock = None
        self._af_fetch_steps = 0
        self._af_sentence_audio_first = False


class _SpeechClock(Event):
    """Pacer-owned origin and starvation offset, carried with every video chunk."""
    def __init__(self):
        super().__init__()
        self.origin = None
        self.shift = 0.0
        self.end_at = 0.0
        self.retire_at = float("inf")
        self.video_started = False


def _wav_bytes(samples: np.ndarray, sample_rate: int) -> bytes:
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class _LookaheadQueue(queue.Queue):
    """queue.Queue 增加非破坏性 peek，供预渲染读取队首而不预占队位。"""

    def peek(self):
        with self.mutex:
            return self.queue[0] if self.queue else None


@register("avatar", "remote_m150")
class RemoteMuseAvatar(BaseAvatar):
    def __init__(self, opt, model=None, avatar=None):
        super().__init__(opt)
        self.render_url = getattr(opt, "render_url", "").rstrip("/")
        if not self.render_url:
            raise ValueError("remote_m150 需要 render_url")
        self._sent_buf = []
        self._sent_samples = 0
        # Offset of _sent_buf[0] inside the current speech, in samples. It is
        # attached to every cut piece so start_frame survives queueing latency.
        self._sent_buf_offset = 0
        # Rolling tail of the current speech (and of the current generation)
        # for optional Whisper context; written by the single fetch thread.
        self._render_tail = None
        self._continuity_warned = False
        self._context_cfg_samples = int(CONTEXT_MS * 16000 / 1000.0)
        # 预取必须看到完整前文才能算 Whisper context；context 开启时退回串行。
        self._prefetch_context_ok = CONTEXT_MS <= 0
        # Last frame actually pushed to the video track; used as the stall
        # hold frame while a speech is active.
        self._last_video_frame = None
        self._sent_meta = {}
        self._sent_generation = 0
        self._active_generation = 0
        self._sent_open = False
        self._sent_first = True
        self._sent_owner = None
        self._sent_from_tts = False
        self._retired_owners = set()
        self._speech_seq = 0
        # Dict insertion order is the admission FIFO, including TTS before first PCM.
        self._turns = {}
        self._tts_tickets = deque()
        self._submit_lock = Lock()
        self._open_inputs = {}
        self._pending_ids = set()
        self._pending_sentences = 0
        self._tts_context = local()
        self._caption_meta = None
        self._buf_lock = Lock()
        self._put_lock = Lock()
        self._playback_lock = Lock()
        self._render_queue = _LookaheadQueue(maxsize=8)
        self._frame_queue = queue.Queue(maxsize=200)
        # 预渲染状态：id(piece) -> 已完成的 render 结果 / 正在进行的 Event。
        # 只保存 MP4 bytes（~0.1MB），不提前解码，内存有界。
        self._prefetch_lock = Lock()
        self._prefetch_ready = {}
        self._prefetch_inflight = {}
        self._prepared_start = None  # (TTS source token, first render-queue item) until PCM is released
        # 主 fetch 线程正在 POST 的片 id；预取只在它为空时启动，保证当前片先行。
        self._render_active = None
        # 队首观察窗口：新出现的队首先静置 100ms 才允许预取，确保 fetch
        # 线程从 get() 到认领渲染权之间不会被下一片抢先送渲。
        self._prefetch_seen_key = None
        self._prefetch_seen_at = 0.0
        # 请求被打断时不能中止服务端推理；最多允许两个仍在途的请求。
        self._request_slots = BoundedSemaphore(2)
        self._render_quit = None
        # 渲染健康状态：audio-only 兜底或 /render 失败时置位，正常出画面后清空。
        # 只做内存标志，供 runner.status() 的 render_audio_only/render_error 上报。
        self._audio_only = False
        self._render_error = None
        # These SDKs reuse mutable per-request callback state; late callbacks
        # cannot be reliably attributed after a new request has started.
        self._chunking_enabled = getattr(opt, "tts", "") not in ("qwentts", "azuretts")
        if not self._chunking_enabled:
            logger.warning("[RemoteM150] %s callback TTS: use sentence rendering; "
                           "late callback cancellation is not guaranteed", opt.tts)
        self._idle_frame = self._load_idle_frame(opt.avatar_id)
        # Fixed-line cache player (None unless HOST_FIXED_CACHE=1). A broken
        # cache must never stop the avatar, so construction is best-effort.
        self._fixed_cache = None
        self._fixed_cache_info = {"enabled": False, "voice": "", "voices": {},
                                  "voice_missing": False}
        if FIXED_CACHE_ENABLED:
            try:
                from avatars.fixed_cache_player import CachedClipPlayer
                from avatars.fixed_cache_store import ClipStore
                store = ClipStore(FIXED_CACHE_DIR)
                cache_voice = str(getattr(opt, "REF_FILE", "") or "")
                self._fixed_cache = CachedClipPlayer(
                    store,
                    avatar_id=str(getattr(opt, "avatar_id", "")),
                    voice=cache_voice,
                    tts_engine=str(getattr(opt, "tts", "omnitts")),
                    kinds=FIXED_CACHE_KINDS,
                )
                # Cache key 含音色：页面选了别的音色（/offer 的 refaudio）时
                # 旧 clip 全部 miss，固定话术会逐条实时合成（首声慢 1–3s）。
                # 这里显性化，运维不用再靠现象猜。
                voices = store.voices(str(getattr(opt, "avatar_id", "")))
                info = {"enabled": True, "voice": cache_voice, "voices": voices,
                        "voice_missing": bool(cache_voice and not voices.get(cache_voice))}
                self._fixed_cache_info = info
                logger.info("[RemoteM150] fixed cache %s kinds=%s voice=%s voices=%s",
                            FIXED_CACHE_DIR, ",".join(FIXED_CACHE_KINDS),
                            cache_voice or "-", voices)
                if info["voice_missing"]:
                    # 同一 avatar+voice 整个进程只报一次：状态接口/播放器共用
                    # 这个 warn-once 集合，避免每次建会话重复刷同一条告警（#346）。
                    from avatars.fixed_cache_admin import warn_nocache_once
                    if warn_nocache_once(str(getattr(opt, "avatar_id", "")), cache_voice):
                        logger.warning(
                            "[RemoteM150] fixed cache has no clips for voice=%r "
                            "(cached voices=%s); fixed lines will synthesize live "
                            "(+1-3s first sound). Rebuild: "
                            "POST /api/show/fixed-cache/prewarm (or "
                            "deploy/agent/deploy.sh prebuild-cache avatar=%s voice=%s)",
                            cache_voice, voices, getattr(opt, "avatar_id", ""), cache_voice)
            except Exception as exc:
                logger.warning("[RemoteM150] fixed cache disabled: %s", exc)
                self._fixed_cache = None
        # Audio-first state. Allocated unconditionally (cheap) so flush_talk
        # and status helpers never need getattr guards; threads only start
        # when AUDIO_FIRST is on.
        self._af_audio_queue = queue.Queue()
        self._video_queue = queue.Queue(maxsize=AF_RAW_QUEUE)
        self._af_video_sources = queue.Queue(maxsize=AF_SOURCE_QUEUE)
        self._af_pending_video = None
        self._af_t0 = None
        self._af_pushed_steps = 0
        self._af_playing_clock = self._af_fetch_clock = None
        self._af_fetch_steps = 0
        self._af_open = False
        self._af_sentence_audio_first = False
        self._af_video_frames = 0
        self._af_dropped_frames = 0
        self._af_resync_drops = 0
        self._af_video_started = False
        # 音频欠载（TTS 供给 <1x）时，音频内容实际比 t0 晚；视频 due 必须
        # 跟着同一个偏移一起后退，否则画面会在音频停顿期间继续前进，随后
        # 永久错位。偏移只增不减，下一句 start 时归零。
        self._af_anchor_shift = 0.0
        self._af_starve_started_at = None
        self._af_start_reserve = 0.0
        self._af_last_video_at = 0.0
        self._af_last_idle_at = 0.0
        self._af_next_push_at = 0.0
        # 追踪：当前句 trace id + 是否已记过首帧（跨 chunk 保持）
        self._af_trace_id = None
        self._af_turn_id = None
        self._af_video_marked = False
        # audio-only 缓存/兜底 20ms 帧直接交给 pacer 排程（2026-12-24）：
        # 与视频渲染循环解耦，避免视频帧开销叠进音频 20ms 槽。
        self._direct_audio_lock = Lock()
        self._direct_audio_clock = None
        self._direct_audio_steps = 0
        self._direct_audio_gen = None
        # 近期分片「渲染墙钟 / 音频秒」指数平均；None = 还没有实测样本。
        self._render_supply_ratio = None
        if AUDIO_FIRST:
            logger.info("[RemoteM150] audio-first on lookahead=%.2fs video=%s max_chunk=%.1fs "
                        "raw_q=%d source_q=%d trace=%s",
                        AUDIO_FIRST_LOOKAHEAD, AUDIO_FIRST_VIDEO, AUDIO_FIRST_MAX_CHUNK,
                        AF_RAW_QUEUE, AF_SOURCE_QUEUE, AV_TRACE)
        logger.info("[RemoteM150] render_url=%s idle_frame=%s continuity=%s context_ms=%.0f fps=%d",
                    self.render_url, "ok" if self._idle_frame is not None else "none",
                    "on" if CONTINUITY else "off", CONTEXT_MS, RENDER_FPS)

    @staticmethod
    def _load_idle_frame(avatar_id):
        import cv2
        import glob
        if not avatar_id:
            return None
        path = avatar_directory(data_root() / "avatars", avatar_id) / "full_imgs"
        files = sorted(glob.glob(os.path.join(path, "*.[jpJP][pnPN]*[gG]")),
                       key=lambda x: int(os.path.splitext(os.path.basename(x))[0]))
        return cv2.imread(files[0]) if files else None

    def _current(self, generation):
        return (generation == self._active_generation and
                (self._render_quit is None or not self._render_quit.is_set()))

    def set_custom_state(self, audiotype, reinit=True):
        """切换空闲动作（remote_m150 目前只使用动作帧，不播放动作音频）。

        audiotype=0 恢复正常待机；>1 时必须在 customvideo_config 里配置了
        对应 imgpath。动作帧只在两句之间/静音时显示，讲话画面仍由 MuseTalk
        渲染，不改变现有 TTS/render 链路。
        """
        try:
            audiotype = int(audiotype)
        except (TypeError, ValueError):
            return
        if audiotype <= 1:
            self.custom_audiotype = 0
            return
        if audiotype not in self.custom_img_cycle:
            return
        self.custom_audiotype = audiotype
        if reinit:
            self.custom_index[audiotype] = 0

    def _custom_idle_frame(self, advance=False):
        if self.custom_audiotype <= 1:
            return None
        frames = self.custom_img_cycle.get(self.custom_audiotype) or []
        if not frames:
            return None
        index = self.custom_index.get(self.custom_audiotype, 0)
        frame = frames[mirror_index(len(frames), index)]
        if advance:
            self.custom_index[self.custom_audiotype] = index + 1
        return frame

    def _stall_frame(self, advance=False):
        """Frame to show while the video queue is empty.

        Between sentences this is the neutral idle frame (material 0) or the
        selected idle action frame.  During an active speech it is the last
        pushed frame: the next chunk resumes at start_frame, so showing frame 0
        here would be a visible rewind.
        """
        if HOLD_FRAME and self.speaking and self._last_video_frame is not None:
            return self._last_video_frame
        if not self.speaking:
            frame = self._custom_idle_frame(advance=advance)
            if frame is not None:
                return frame
        return self._idle_frame

    def _push_stall_video_frame(self, now=None, min_gap=None):
        """Keep the WebRTC video track alive when audio plays without new pictures.

        Cached audio-only clips (procedural presenter) and audio-only render
        fallback put PCM into ``_frame_queue`` continuously.  The loop then
        never hits its empty-queue branch, so without this the video track
        stops for the whole line and the stage watchdog sees a 10 s video
        stall, rebuilds the receiver and flashes the standby cover.
        """
        now = time.perf_counter() if now is None else now
        gap = AF_STALL_AFTER if min_gap is None else min_gap
        if (now - self._af_last_video_at <= gap
                or now - self._af_last_idle_at < AF_IDLE_MIN_STEP
                or not self._video_queue.empty()
                or self._af_pending_video is not None
                or self._af_track_video_depth() >= AF_QUEUE_TARGET):
            return False
        frame = self._stall_frame(advance=True)
        if frame is None or self._af_track_video_depth() > AF_QUEUE_CAP:
            return False
        generation = self._active_generation
        if not self._current(generation):
            return False
        with self._playback_lock:
            if not self._current(generation):
                return False
            if self.output.push_video_frame(frame) is False:
                return False
            # An idle/held image is not the first speech frame.
            self._last_video_frame = frame
            # Audio-only clips never enter the render video path, but idle/held
            # frames are the actual stage picture: they must teach the recorder
            # the frame size and be part of any recording (#874).
            self.record_video_data(frame)
            self._af_last_idle_at = now
            self._af_next_push_at = max(now + AF_SLICE_WAIT,
                                        self._af_next_push_at + VIDEO_STEP_SEC)
        return True

    def _cut_position(self, samples, first, available=False, allow_short=False):
        """40ms 对齐，优先在 80ms 静音后切；长时间无静音则选最近低能量处。"""
        limit = (FIRST_CHUNK_SEC if first else CHUNK_SEC) if self._chunking_enabled else 0
        prefer_silence = limit > 0
        if not prefer_silence:
            limit = SENTENCE_MAX_SEC
        elif SENTENCE_MAX_SEC > 0:
            limit = min(limit, SENTENCE_MAX_SEC)
        if limit <= 0:
            return 0
        unit = self.chunk * 2  # 25fps，保持各段音画边界对齐
        max_samples = max(unit, int(limit * self.sample_rate / unit) * unit)
        min_sec = FIRST_CHUNK_MIN_SEC if first else CHUNK_MIN_SEC
        min_samples = (0 if min_sec <= 0 else
                       min(max_samples, int(min_sec * self.sample_rate / unit) * unit))
        count = samples.size // unit * unit
        if count == 0:
            return 0
        if count < min_samples:
            # The first pre-rendered cut leaves the rest of the prebuffer below
            # CHUNK_MIN.  Cut it as one piece at the residual threshold so the
            # pacer starts with the full prebuffer instead of waiting for the
            # next TTS block and creating a hole.
            short_min = int(getattr(self, "_short_tail_min", 0) or 0)
            if allow_short and count >= max(short_min,
                                            int(0.4 * self.sample_rate / unit) * unit):
                return count
            return 0
        if available:
            max_samples = min(max_samples, count)
        # 只在当前流末尾已经出现静音时提前切，避免过早为每个停顿单独渲染。
        window = int(0.08 * self.sample_rate)
        if prefer_silence and count >= window and np.sqrt(np.mean(samples[count-window:count] ** 2)) < SILENCE_RMS:
            return min(count, max_samples)
        if count < max_samples:
            return 0
        # 在末尾 200ms 的 40ms 网格内找最低能量边界，完整保留所有 PCM。
        lo = max(min_samples, max_samples - 5 * unit)
        candidates = range(lo, max_samples + 1, unit)
        return min(candidates, key=lambda pos: float(np.mean(samples[pos-unit:pos] ** 2)))

    def prerender_tts_start(self, blocks, sample_count, event):
        """Prepare one complete, aligned cut while OmniTTS is still filling its buffer."""
        generation = event.get("_remote_tts_generation")
        token = event.get("_remote_source_token")
        if (not token or not self._current(generation) or not PREFETCH_ENABLED
                or not self._prefetch_context_ok or not self._chunking_enabled
                or FIRST_CHUNK_SEC <= 0):
            return True
        minimum = min(FIRST_CHUNK_MIN_SEC or FIRST_CHUNK_SEC, FIRST_CHUNK_SEC)
        if sample_count < max(0.2, minimum) * self.sample_rate:
            return False
        samples = np.concatenate(blocks) if len(blocks) > 1 else blocks[0]
        cut = self._cut_position(samples, first=True, available=True)
        if not cut:
            return False
        prebuffer_samples = int(event.get("_remote_prebuffer_samples", 0) or 0)
        residual = max(int(0.4 * self.sample_rate), prebuffer_samples - cut)
        self._short_tail_min = residual
        # A list (not a tuple) so the end flag can be set in place without
        # changing the object identity that keys the prefetch result.
        piece = [samples[:cut].copy(), {"_remote_m150_start": True}, generation, False]
        with self._buf_lock:
            if self._prepared_start or not self._current(generation):
                return True
            with self._prefetch_lock:
                # The prior sentence's TTS has already ended (single TTS worker),
                # so an empty render queue means all its pictures are done and its
                # remaining frames are only draining on the playback clock.
                # Returning False (not True) keeps the preview retryable: True
                # tells OmniTTS this sentence's preview is finished and it stops
                # calling us, so a busy queue would permanently lose the prerender.
                if self._render_active is not None or self._prefetch_inflight or not self._render_queue.empty():
                    return False
                self._prepared_start = (token, piece)
                self._prefetch_inflight[id(piece)] = Event()
        try:
            Thread(target=self._run_prefetch, args=(piece,), name="remote-first-render", daemon=True).start()
        except RuntimeError:
            with self._buf_lock:
                if self._prepared_start and self._prepared_start[1] is piece:
                    self._discard_prepared_start()
        return True

    def _discard_prepared_start(self):
        """Called under _buf_lock when unplayed PCM was cancelled or replaced."""
        if self._prepared_start is None:
            return
        key = id(self._prepared_start[1])
        self._prepared_start = None
        with self._prefetch_lock:
            self._prefetch_ready.pop(key, None)
            waiting = self._prefetch_inflight.pop(key, None)
        if waiting is not None:
            waiting.set()

    def _reserve_turn_locked(self):
        self._speech_seq += 1
        seq = self._speech_seq
        self._turns[seq] = _PlaybackTurn()
        self._pending_ids.add(seq)
        self._pending_sentences = len(self._pending_ids)
        self.speaking = True
        return seq

    def _release_turn_locked(self, seq):
        self._turns.pop(seq, None)
        self._pending_ids.discard(seq)
        self._pending_sentences = len(self._pending_ids)
        self.speaking = bool(self._pending_ids)
        head = next(iter(self._turns), None)
        if head is not None:
            self._kick_turn_locked(head, background=True)

    def _kick_turn_locked(self, seq, background):
        turn = self._turns[seq]
        if not turn.jobs or turn.draining or next(iter(self._turns)) != seq:
            return False
        turn.draining = True
        if background:
            # notify() can run inside the transport lock. Never write media there.
            Thread(target=self._drain_turn, args=(seq, turn), daemon=True,
                   name="remote-playback").start()
            return False
        return True

    def _drain_turn(self, seq, turn):
        while True:
            with self._buf_lock:
                if self._turns.get(seq) is not turn or not turn.jobs:
                    turn.draining = False
                    return
                run, _ = turn.jobs.popleft()
            run()

    def _play_when_head(self, seq, generation, run):
        # Private direct _fetch_one() callers without an admission use its
        # original synchronous semantics. Production media always has a ticket.
        if seq is None:
            if self._current(generation):
                run()
            return
        with self._buf_lock:
            turn = self._turns.get(seq)
            if turn is None or not self._current(generation):
                return
            turn.jobs.append((run, None))
            drain = self._kick_turn_locked(seq, background=False)
        if drain:
            self._drain_turn(seq, turn)

    def _push_speech_audio(self, pcm, event):
        accepted = self.output.push_audio_frame(pcm, event)
        # Before the first video, RTMPOutput buffers raw PCM (no events).
        # A later line may supply the first video that drains it. Do not wait
        # for an impossible callback or fabricate a caption; the sink's FIFO
        # already owns every sample of this line. All other sinks use notify.
        if (accepted is not False and event and event.get("status") == "end"
                and getattr(self.opt, "transport", None) == "rtmp"
                and getattr(self.output, "_streamer", True) is None):
            seq = event.get("_remote_speech_id")
            with self._buf_lock:
                if seq is not None and seq == next(iter(self._turns), None):
                    self._release_turn_locked(seq)
        return accepted

    def _admit_cached_clip(self, generation, reserved_id, enqueue, close):
        with self._buf_lock:
            if self._current(generation) and (reserved_id is None or reserved_id in self._turns):
                seq = reserved_id if reserved_id is not None else self._reserve_turn_locked()
                self._turns[seq].jobs.append((lambda: enqueue(seq), close))
                self._kick_turn_locked(seq, background=True)
                return True
        # The explicit interrupt won during preload: do not resurrect it as live TTS.
        close()
        return True

    def _set_tts_generation(self, generation):
        self._tts_context.generation = generation
        with self._buf_lock:
            self._tts_context.ticket = (self._tts_tickets.popleft()
                                        if generation == self._active_generation and self._tts_tickets
                                        else None)

    def _finish_tts_generation(self, generation, token):
        # 兜底 TTS 异常退出时只收尾属于该次合成的句子。
        with self._buf_lock:
            if self._prepared_start and self._prepared_start[0] == token:
                self._discard_prepared_start()
            needs_end = (generation == self._active_generation and
                         ((self._sent_open and self._sent_from_tts and self._sent_owner == token)
                          or token in self._open_inputs))
            ticket = getattr(self._tts_context, "ticket", None)
            turn = self._turns.get(ticket)
            if generation == self._active_generation and turn is not None and not turn.has_pcm:
                # TTS returned (or failed) without ever producing a frame.
                self._release_turn_locked(ticket)
        if needs_end:
            self.put_audio_frame(np.zeros(self.chunk, dtype=np.float32),
                                 {"status": "end", "_remote_tts_generation": generation,
                                  "_remote_source_token": token})

    def render_supply_ratio(self):
        """近期分片「渲染墙钟秒 / 音频秒」的指数平均；None = 无实测样本。

        1.0 表示渲染刚好跟实时等速。TTS 侧据此决定要不要加渲染前瞻
        （见 tts/omnitts.effective_render_lead），这里只负责如实上报。
        """
        return self._render_supply_ratio

    def _note_render_supply(self, audio_sec: float, render_sec: float) -> None:
        if audio_sec <= 0 or render_sec <= 0:
            return
        ratio = min(RENDER_SUPPLY_RATIO_MAX, render_sec / audio_sec)
        prev = self._render_supply_ratio
        self._render_supply_ratio = ratio if prev is None else (
            prev * (1.0 - RENDER_SUPPLY_EMA_ALPHA)
            + ratio * RENDER_SUPPLY_EMA_ALPHA)

    def render_status(self):
        """渲染健康度快照：audio-only 降级标志与最近一次错误，供 runner.status() 上报。"""
        return {"audio_only": bool(self._audio_only), "error": self._render_error,
                "video_resync_drops": int(self._af_resync_drops),
                "fixed_cache": dict(self._fixed_cache_info or {})}

    def put_msg_txt(self, msg, datainfo=None):
        """Serve opening/closing from the fixed-line cache, else live TTS.

        With HOST_FIXED_CACHE unset this is exactly BaseAvatar.put_msg_txt.
        Any lookup/load/decode problem falls through to the live TTS path.
        """
        if not msg:
            return
        datainfo = dict(datainfo or {})
        kind = datainfo.get("kind")
        presenter = datainfo.pop("_stage_presenter", None)
        player = self._fixed_cache
        with self._buf_lock:
            generation = self._active_generation
            if not self._current(generation):
                return
            seq = self._reserve_turn_locked()
        datainfo["_remote_fifo_ticket"] = seq
        try:
            if player is not None and kind in player.kinds:
                try:
                    if player.maybe_play(self, msg, datainfo, presenter=presenter):
                        logger.info("[RemoteM150] cache hit kind=%s chars=%d",
                                    kind, len(msg or ""))
                        return
                except Exception:
                    logger.exception("[RemoteM150] fixed cache play failed; live TTS")
                if FIXED_CACHE_LOG:
                    logger.info("[RemoteM150] cache miss kind=%s chars=%d -> live TTS",
                                kind, len(msg or ""))
            # Pair queue submission with BaseTTS's existing per-worker generation
            # hooks, including a request that fails before its first PCM callback.
            with self._submit_lock:
                with self._buf_lock:
                    if seq not in self._turns or not self._current(generation):
                        return
                    if not hasattr(self, "tts"):
                        self._release_turn_locked(seq)
                        return
                    self._tts_tickets.append(seq)
                super().put_msg_txt(msg, datainfo)
        except BaseException:
            with self._buf_lock:
                if seq in self._tts_tickets:
                    self._tts_tickets.remove(seq)
                if seq in self._turns:
                    self._release_turn_locked(seq)
            raise

    def prewarm_fixed_line(self, text, kind):
        """Optional background cache build; never blocks or breaks the line.

        Not called automatically in this integration. The supported path is
        ``venv/bin/python -m avatars.fixed_cache_build`` from ACTIVATE.md.
        """
        player = getattr(self, "_fixed_cache", None)
        if player is None:
            return False
        try:
            import threading
            from avatars.fixed_cache_build import build_async
            threading.Thread(
                target=build_async, name="fixed-cache-warm", daemon=True,
                args=(player.store, text, kind,
                      str(getattr(self.opt, "avatar_id", "")),
                      str(getattr(self.opt, "REF_FILE", "")),
                      str(getattr(self.opt, "tts", "omnitts"))),
            ).start()
            return True
        except Exception:
            logger.exception("[RemoteM150] fixed cache warm failed")
            return False

    def capture_audio_context(self):
        with self._buf_lock:
            return {"_remote_generation": self._active_generation,
                    "_remote_source_token": uuid.uuid4().hex}

    def put_audio_file(self, filebyte, datainfo=None):
        context = self.capture_audio_context()
        context.update(datainfo or {})
        super().put_audio_file(filebyte, context)

    def put_audio_filepath(self, filepath, datainfo=None):
        context = self.capture_audio_context()
        context.update(datainfo or {})
        super().put_audio_filepath(filepath, context)

    def put_audio_frame(self, audio_chunk, datainfo=None):
        if audio_chunk is None or np.asarray(audio_chunk).size == 0:
            return
        meta = dict(datainfo or {})
        tts_generation = meta.pop("_remote_tts_generation", None)
        audio_generation = meta.pop("_remote_generation", None)
        source_token = meta.pop("_remote_source_token", None)
        ticket = meta.pop("_remote_fifo_ticket", None)
        status = meta.get("status")
        owner = source_token if source_token is not None else get_ident()
        thread_generation = getattr(self._tts_context, "generation", None)
        source_generation = (tts_generation if tts_generation is not None else
                             audio_generation if audio_generation is not None else thread_generation)
        from_tts = tts_generation is not None or thread_generation is not None
        # 串行化上游调用；队列背压不持有 _buf_lock，打断可立即执行。
        with self._put_lock:
            with self._buf_lock:
                if source_generation is not None and source_generation != self._active_generation:
                    return
                if source_token is not None and owner in self._retired_owners:
                    return
                if self._sent_generation != self._active_generation and status != "start":
                    return
                if ticket is not None and ticket not in self._turns:
                    return
                if owner in self._retired_owners and status != "start":
                    return
                # Independent upload/TTS sources may overlap in wall time. Keep
                # each assembler until its own end instead of sealing someone else's.
                if self._sent_open and self._sent_owner != owner:
                    if status != "start" and owner not in self._open_inputs:
                        return
                    self._open_inputs[self._sent_owner] = (
                        self._sent_buf, self._sent_samples, self._sent_buf_offset,
                        self._sent_meta, self._sent_first, self._sent_from_tts, self._short_tail)
                    self._sent_open = False
                saved = self._open_inputs.pop(owner, None)
                if saved is not None:
                    (self._sent_buf, self._sent_samples, self._sent_buf_offset, self._sent_meta,
                     self._sent_first, self._sent_from_tts, self._short_tail) = saved
                    self._sent_open = True
                    self._sent_owner = owner
                pieces = []
                if status == "start" and self._sent_open:
                    # 新句覆盖旧句前先封口，且旧来源的后续非 start 帧不混入新句。
                    previous = (np.concatenate(self._sent_buf) if self._sent_buf
                                else np.zeros(self.chunk, dtype=np.float32))
                    previous_meta = dict(self._sent_meta, _remote_m150_start=self._sent_first,
                                         _remote_sample_offset=self._sent_buf_offset)
                    pieces.append((previous, previous_meta, self._sent_generation, True))
                    if self._sent_owner != owner:
                        self._retired_owners.add(self._sent_owner)
                if status == "start" or not self._sent_open:
                    if status == "start":
                        self._retired_owners.discard(owner)
                    if status != "start" and self._sent_generation != self._active_generation:
                        return
                    self._sent_generation = self._active_generation
                    self._sent_buf = []
                    self._sent_samples = 0
                    self._sent_buf_offset = 0
                    seq = ticket if ticket is not None else self._reserve_turn_locked()
                    self._turns[seq].has_pcm = True
                    self._sent_meta = {k: v for k, v in meta.items() if k != "status"}
                    self._sent_meta["_remote_speech_id"] = seq
                    self._sent_open = True
                    self._sent_first = True
                    self._sent_owner = owner
                    self._short_tail = False
                    self._sent_from_tts = from_tts
                self._sent_buf.append(np.asarray(audio_chunk, dtype=np.float32).copy())
                self._sent_samples += np.asarray(audio_chunk).size
                generation = self._sent_generation
                samples = np.concatenate(self._sent_buf)
                while samples.size:
                    prepared = None
                    if self._sent_first and self._prepared_start and self._prepared_start[0] == owner:
                        first_piece = self._prepared_start[1]
                        size = first_piece[0].size
                        if samples.size < size:
                            if status != "end":
                                break
                            self._discard_prepared_start()
                        # Fallback TTS can reuse the same token with a different waveform.
                        elif np.array_equal(samples[:size], first_piece[0]):
                            prepared = first_piece
                            self._prepared_start = None
                            # The next frames are the remainder of the prebuffer;
                            # cut them as one short piece instead of waiting for
                            # CHUNK_MIN and leaving the pacer to starve.
                            self._short_tail = True
                        else:
                            self._discard_prepared_start()
                    if prepared is not None:
                        cut = prepared[0].size
                    else:
                        allow_short = bool(getattr(self, "_short_tail", False))
                        cut = samples.size if status == "end" else self._cut_position(
                            samples, self._sent_first, allow_short=allow_short)
                        if cut and allow_short:
                            self._short_tail = False
                    if not cut:
                        break
                    last = status == "end" and cut == samples.size
                    piece_meta = dict(self._sent_meta)
                    piece_meta["_remote_m150_start"] = self._sent_first
                    piece_meta["_remote_sample_offset"] = self._sent_buf_offset
                    if prepared is not None:
                        prepared[1].update(piece_meta)
                        prepared[3] = last
                        pieces.append(prepared)
                    else:
                        pieces.append((samples[:cut].copy(), piece_meta, generation, last))
                    self._sent_buf_offset += cut
                    self._sent_first = False
                    samples = samples[cut:]
                    if last:
                        break
                self._sent_buf = [samples.copy()] if samples.size else []
                self._sent_samples = samples.size
                if status == "end":
                    if source_token is not None:
                        if len(self._retired_owners) >= 1024:
                            self._retired_owners.pop()
                        self._retired_owners.add(owner)
                    self._sent_open = False
                    self._sent_owner = None
                    self._sent_from_tts = False
                    self._sent_meta = {}
            for piece in pieces:
                if not self._queue_put(self._render_queue, piece, piece[2]):
                    return

    def _queue_put(self, target, item, generation):
        while self._current(generation):
            try:
                target.put(item, timeout=0.05)
                return True
            except queue.Full:
                pass
        return False

    def is_speaking(self):
        # 合成中、分片间和音轨排队中都属于同一句。
        with self._buf_lock:
            return bool(self._pending_ids)

    def notify(self, eventpoint):
        # WebRTC 在音轨实际取走帧时调用，取消事件只针对真正出过 start 的句子。
        if eventpoint and eventpoint.get("status") in ("start", "end"):
            with self._buf_lock:
                speech_id = eventpoint.get("_remote_speech_id")
                if speech_id is not None:
                    if speech_id != next(iter(self._turns), None):
                        return  # cancelled, duplicate, or not the consuming owner
                    if eventpoint["status"] == "start":
                        if self._caption_meta is not None:
                            return
                        self._caption_meta = dict(eventpoint)
                    else:
                        turn = self._turns[speech_id]
                        if turn._af_fetch_clock is not None:
                            turn._af_fetch_clock.retire_at = time.perf_counter()
                        self._caption_meta = None
                        self._release_turn_locked(speech_id)
        super().notify(eventpoint)

    def render(self, quit_event):
        self.quit_event = quit_event
        self._render_quit = quit_event
        self.init_customindex()
        self.tts.render(quit_event)
        self.output.start()
        Thread(target=self._fetch_loop, name="remote-fetch", daemon=True).start()
        if PREFETCH_ENABLED and self._prefetch_context_ok:
            Thread(target=self._prefetch_loop, name="remote-prefetch", daemon=True).start()
        if AUDIO_FIRST:
            Thread(target=self._af_pacer_loop, name="remote-audio-pacer", daemon=True).start()
            Thread(target=self._af_video_loop, name="remote-video-decode", daemon=True).start()
            self._render_audio_first_loop(quit_event)
        else:
            self._render_legacy_loop(quit_event)

        # 会话关闭时同样撤销等待中的帧与未完成句子。
        self.flush_talk()
        self.output.stop()
        logger.info("[RemoteM150] render loop stop")

    def _render_legacy_loop(self, quit_event):
        """Send paired audio and video on a continuous 20 ms audio clock."""
        deadline = None
        # Real legacy video frames live in _frame_queue (not _video_queue), so
        # only treat a >=0.5s gap as a missing-picture payload, never as jitter
        # between adjacent real frames.
        legacy_gap = 0.5
        while not quit_event.is_set():
            try:
                item = self._frame_queue.get(timeout=0.04)
            except queue.Empty:
                self._push_stall_video_frame(min_gap=legacy_gap)
                continue
            kind, payload, eventpoint, generation = item
            if kind == "audio":
                # 音轨满时施加可打断背压，不能丢最后的 end 事件。
                while self._current(generation):
                    with self._playback_lock:
                        if not self._current(generation):
                            break
                        accepted = self._push_speech_audio(payload, eventpoint)
                        if accepted is not False:
                            self.record_audio_data(payload)
                            break
                    quit_event.wait(0.01)
                now = time.monotonic()
                frame_sec = np.asarray(payload).size / self.sample_rate
                # Queue/scheduling overhead belongs inside this frame's slot.
                # After starvation, start a new clock instead of bursting overdue audio.
                if deadline is None or now - deadline >= frame_sec:
                    deadline = now
                deadline += frame_sec
                quit_event.wait(max(0.0, deadline - now))
                # Audio-only cache/fallback keeps this queue busy; keep a hold
                # picture on the wire so the stage's 10s stall watchdog stays quiet.
                self._push_stall_video_frame(min_gap=legacy_gap)
            elif kind == "video":
                with self._playback_lock:
                    if self._current(generation):
                        self.output.push_video_frame(payload)
                        self._last_video_frame = payload
                        self._af_last_video_at = time.perf_counter()
                        self.record_video_data(payload)
            # sentence_end 只是队列标记；真正结束由音轨消费 end 后 notify。

    def _render_audio_first_loop(self, quit_event):
        """Audio is pushed by the pacer; this loop drains paced video + marks."""
        _trace_next = time.perf_counter() + 1.0
        deadline = None
        while not quit_event.is_set():
            if AV_TRACE and time.perf_counter() >= _trace_next:
                _trace_next += 1.0
                try:
                    aq, vq = self.output.queue_depths()
                except Exception:
                    aq = vq = None
                logger.info(
                    "[AVTRACE] aq=%s vq=%s t0=%s steps=%s fq=%s vfq=%s "
                    "afq=%s rq=%s srcq=%s shift=%.3f",
                    aq, vq,
                    ('%.3f' % (time.perf_counter() - self._af_t0)) if self._af_t0 else '-',
                    self._af_pushed_steps, self._frame_queue.qsize(),
                    self._video_queue.qsize(),
                    self._af_audio_queue.qsize(), self._render_queue.qsize(),
                    self._af_video_sources.qsize(), self._af_anchor_shift)
            # At most one due video frame per iteration keeps 25 fps pacing.
            if self._af_push_due_video(quit_event):
                continue
            self._push_stall_video_frame()
            try:
                item = self._frame_queue.get(timeout=AF_SLICE_WAIT)
            except queue.Empty:
                continue
            kind, payload, eventpoint, generation = item
            if kind == "audio":
                # Cache video clips and non-direct fallback chunks still use this path.
                while self._current(generation):
                    with self._playback_lock:
                        if not self._current(generation):
                            break
                        accepted = self._push_speech_audio(payload, eventpoint)
                        if accepted is not False:
                            self.record_audio_data(payload)
                            break
                    quit_event.wait(0.01)
                now = time.monotonic()
                frame_sec = np.asarray(payload).size / self.sample_rate
                if deadline is None or now - deadline >= frame_sec:
                    deadline = now
                deadline += frame_sec
                quit_event.wait(max(0.0, deadline - now))
            elif kind == "video":
                with self._playback_lock:
                    if self._current(generation):
                        self.output.push_video_frame(payload)
                        self._last_video_frame = payload
                        self.record_video_data(payload)

    def _af_push_due_video(self, quit_event):
        """Pop one video frame; wait until its audio timestamp, drop only gaps."""
        now = time.perf_counter()
        # 深度伺服：发送队列里保留 AF_QUEUE_TARGET 帧。低于目标就立刻补
        # （真实帧优先，没有就重复上一帧），达到目标后只在帧网格上推。
        # 既不堆成几秒（exp1 的病），也不把队列抽干（cadence2 的病）。
        depth = self._af_track_video_depth()
        if depth >= AF_QUEUE_TARGET and now < self._af_next_push_at:
            quit_event.wait(min(AF_SLICE_WAIT, self._af_next_push_at - now))
            return True
        item = self._af_pending_video
        if item is None:
            try:
                item = self._video_queue.get_nowait()
            except queue.Empty:
                return False
        img, generation, due_at = item[:3]
        clock = item[3] if len(item) > 3 else None
        # A refused frame is eligible only until the next picture is due.
        # Don't replay old lips when the transport finally drains.
        if ((len(item) > 4 and now >= item[4]) or not self._current(generation)
                or (clock and now >= clock.retire_at)):
            self._af_pending_video = None
            return True
        now = time.perf_counter()
        effective_due = due_at + (clock.shift if clock else self._af_anchor_shift)
        if effective_due > now:
            # 首帧严格等 due，保证不会早于音频；后续帧允许提前 2 帧入队，
            # 让 WebRTC 视频队列有 2 帧余量，减少 30fps 下的调度空档。
            started = clock.video_started if clock else self._af_video_started
            lead = VIDEO_QUEUE_LEAD if started else 0.0
            if effective_due - now > lead:
                self._af_pending_video = item
                # Short wait so audio/frame_queue marks stay responsive.
                quit_event.wait(min(0.020, effective_due - now))
                return True
        with self._playback_lock:
            if not self._current(generation):
                self._af_pending_video = None
                return True
            accepted_at = time.perf_counter()
            if ((len(item) > 4 and accepted_at >= item[4])
                    or (clock and accepted_at >= clock.retire_at)):
                self._af_pending_video = None
                return True
            if self.output.push_video_frame(img) is not False:  # legacy sinks return None
                if clock:
                    clock.video_started = True
                self._last_video_frame = img
                self.record_video_data(img)
                self._af_last_video_at = time.perf_counter()
                self._af_video_started = True
                self._af_next_push_at = max(
                    self._af_last_video_at + AF_SLICE_WAIT,
                    self._af_next_push_at + VIDEO_STEP_SEC)
                if self._af_trace_id and not self._af_video_marked:
                    # Sender accepted this image, not proof of receiver presentation.
                    trace.event("render_first_video", trace_id=self._af_trace_id,
                                turn_id=self._af_turn_id)
                    self._af_video_marked = True
                self._af_pending_video = None
                return True
            until = effective_due + VIDEO_STEP_SEC
            self._af_pending_video = ((img, generation, due_at, clock, until)
                                      if time.perf_counter() < until else None)
        # Never hold the playback lock while waiting for space: audio/interrupts
        # must remain independent. At most one due picture is held for retry.
        quit_event.wait(AF_SLICE_WAIT)
        return True

    def _af_track_video_depth(self):
        """发送队列里还没上网络的视频帧数；读不到就当 0（不阻塞节拍）。"""
        try:
            depths = self.output.queue_depths()
            return int(depths[1] or 0)
        except Exception:
            return 0

    def _af_track_audio_depth(self):
        """音轨里还没发出去的 20ms 帧数；用于区分“欠载”和“已提前缓冲”。"""
        try:
            depths = self.output.queue_depths()
            return int(depths[0] or 0)
        except Exception:
            return 0

    def _af_played_step(self):
        if self._af_t0 is None:
            return 0
        return min(self._af_pushed_steps,
                   int((time.perf_counter() - self._af_t0) / AUDIO_STEP))

    def _af_due_at(self, start_step, frame_index):
        return frame_due_at(self._af_t0, start_step, frame_index,
                            time.perf_counter(), fps=RENDER_FPS)

    def _af_pacer_loop(self):
        """Push 20 ms PCM at realtime, one continuous clock across chunks.

        The pacer keeps ``AUDIO_FIRST_LOOKAHEAD`` seconds queued ahead of the
        WebRTC track, so a scheduler hiccup cannot underrun. It never inserts
        silence: a missing chunk simply waits, like the live path does.
        """
        while not self._render_quit.is_set():
            try:
                samples, meta, generation, is_start, is_end, start_step, clock_evt = \
                    self._af_audio_queue.get(timeout=0.02)
                meta = dict(meta)
                direct_audio = bool(meta.pop("_af_direct_audio", False))
            except queue.Empty:
                # 源音频欠载，且音轨里也没有余量时才计入“真实停顿”。
                # 只看 target 是否过期会被正常 lookahead 误伤。
                if (self._af_t0 is not None and self._af_open
                        and self._af_track_audio_depth() <= 1
                        and self._af_starve_started_at is None):
                    self._af_starve_started_at = time.perf_counter()
                continue
            if not self._current(generation):
                continue
            if self._af_starve_started_at is not None:
                gap = time.perf_counter() - self._af_starve_started_at
                self._af_starve_started_at = None
                if gap > AUDIO_STEP:
                    # 音频实际停顿了 gap 秒；把视频时钟同步后移，画面跟音频
                    # 一起冻结/恢复，而不是在音频空档里继续动。
                    # 累计而不是取 max：多次停顿的总延迟都要叠加。音频
                    # pacer 的目标时间也加同一个 shift，避免停顿后一次性
                    # 补发整段音频（那会让 audio 冲到 video 前面）。
                    self._af_anchor_shift += gap
                    if not is_start and clock_evt is not None:
                        clock_evt.shift = self._af_anchor_shift
                    logger.info("[RemoteM150] audio starvation %.2fs -> "
                                "clock shift %.2fs", gap, self._af_anchor_shift)
            if is_start:
                # 新句从新的 t0 重新计时，上一句的欠载偏移不带入。
                self._af_anchor_shift = 0.0
                self._af_starve_started_at = None
                self._af_trace_id = meta.get("_trace_id")
                self._af_turn_id = meta.get("_turn_id")
                self._af_video_marked = self._af_video_started = False
                self._af_resync_drops = 0
                # 首片已经 render 完成（或音频兜底）才会走到这里；decode lead
                # 覆盖 MP4 解码/首帧入队。音频首帧不早于 t0，视频首帧也在 t0。
                # audio-only 缓存/兜底帧没有待渲染视频，不需要首帧保留。
                if direct_audio:
                    reserve = 0.0
                else:
                    reserve = startup_reserve_sec(
                        AUDIO_FIRST_STARTUP_RESERVE, AUDIO_FIRST_DECODE_LEAD,
                        AUDIO_FIRST_LONG_DECODE_LEAD, meta,
                        AUDIO_FIRST_LONG_KINDS, AUDIO_FIRST_LONG_MIN_CHARS)
                self._af_start_reserve = reserve
                previous = self._af_playing_clock
                self._af_t0 = max(time.perf_counter() + reserve,
                                  previous.end_at if previous else 0.0)
                if previous is not None:
                    previous.retire_at = self._af_t0
                self._af_playing_clock = clock_evt
                self._af_pushed_steps = 0
                self._af_open = True
                if clock_evt is not None:
                    clock_evt.origin = self._af_t0
                    clock_evt.set()
                if self._af_trace_id:
                    trace.set_current_line(self._af_trace_id, self._af_turn_id)
                    trace.event("audio_pacer_start", trace_id=self._af_trace_id,
                                turn_id=self._af_turn_id)
            elif self._af_t0 is None:
                self._af_t0 = time.perf_counter()
                self._af_pushed_steps = start_step
                self._af_open = True
            steps = int(-(-samples.size // self.chunk))
            # Mirror paired playback: one 20 ms source packet cannot carry
            # both events. Its separate silent end must reach the consuming track.
            single = is_start and is_end and steps == 1
            if single:
                steps += 1
            stale = False
            for step in range(steps):
                target = (self._af_t0 + self._af_anchor_shift
                          + (start_step + step) * AUDIO_STEP
                          - AUDIO_FIRST_LOOKAHEAD)
                if is_start:
                    # lookahead 会把首帧目标推到 t0 之前；起点保留期间不能
                    # 让首句音频提前越过 t0，否则视频仍会落后。
                    target = max(self._af_t0, target)
                while time.perf_counter() < target:
                    if self._render_quit.is_set():
                        return
                    if not self._current(generation):
                        stale = True
                        break
                    self._render_quit.wait(min(0.005, max(0.001, target - time.perf_counter())))
                if stale or not self._current(generation):
                    stale = True
                    break
                seg = samples[step * self.chunk:(step + 1) * self.chunk]
                if seg.size < self.chunk:
                    seg = np.pad(seg, (0, self.chunk - seg.size))
                ep = dict(meta)
                if step == 0 and is_start:
                    ep["status"] = "start"
                elif step == steps - 1 and is_end:
                    ep["status"] = "end"
                pcm = (np.clip(seg, -1, 1) * 32767.0).astype(np.int16)
                backpressure_at = None
                backpressure_timeout = False
                while self._current(generation):
                    with self._playback_lock:
                        if not self._current(generation):
                            break
                        if self._push_speech_audio(pcm, ep) is not False:
                            if backpressure_at is not None:
                                gap = time.perf_counter() - backpressure_at
                                if gap > AUDIO_STEP:
                                    self._af_anchor_shift += gap
                                    if clock_evt is not None:
                                        clock_evt.shift = self._af_anchor_shift
                                    logger.info(
                                        "[RemoteM150] audio backpressure %.2fs -> "
                                        "clock shift %.2fs", gap, self._af_anchor_shift)
                            self.record_audio_data(pcm)
                            self._af_pushed_steps = start_step + step + 1
                            break
                    if backpressure_at is None:
                        backpressure_at = time.perf_counter()
                    elif time.perf_counter() - backpressure_at > 2.0:
                        # No live track / persistent backpressure: never spin here
                        # forever or let video keep advancing against stale audio.
                        logger.warning("[RemoteM150] audio backpressure timeout; dropping rest of line")
                        backpressure_timeout = True
                        stale = True
                        break
                    self._render_quit.wait(0.005)
                if backpressure_timeout:
                    self._queue_put(self._frame_queue,
                                    ("sentence_end", None, None, generation), generation)
                    self._af_open = False
                if not self._current(generation):
                    stale = True
                    break
            if stale:
                continue
            if is_end:
                if clock_evt is not None:
                    clock_evt.end_at = (clock_evt.origin + clock_evt.shift
                                        + (start_step + steps) * AUDIO_STEP)
                self._queue_put(self._frame_queue,
                                ("sentence_end", None, None, generation), generation)
                self._af_open = False

    def _af_video_loop(self):
        """Decode one render response at a time; never blocks the fetch loop."""
        while not self._render_quit.is_set():
            try:
                item = self._af_video_sources.get(timeout=0.1)
            except queue.Empty:
                continue
            if len(item) >= 4:
                mp4, generation, start_step, clock_evt = item[:4]
            else:
                mp4, generation, start_step = item
                clock_evt = None
            if not self._current(generation):
                continue
            sample_count = item[4] if len(item) > 4 else None
            ok = self._af_feed_video(mp4, generation, start_step, clock_evt, sample_count)
            if not self._current(generation):
                continue
            if ok:
                self._audio_only = False
                self._render_error = None
            else:
                self._audio_only = True
                if not self._render_error:
                    self._render_error = "render decode failed (audio-first)"

    def _af_feed_video(self, mp4, generation, start_step, clock_evt=None, sample_count=None):
        """Decode frames; drop leading ones whose audio time already passed.

        Frame j starts at j / RENDER_FPS on the chunk's audio clock. The
        render service requires at least 200 ms of PCM; never enqueue the
        video tail corresponding only to synthetic zeros sent to that service.
        """
        if pyav is None:
            return False
        self._af_video_frames = 0
        self._af_dropped_frames = 0
        if clock_evt is not None:
            # 首片必须等 pacer 设好 t0；否则 due 会退化成“现在”，帧会
            # 在音频时钟启动前就被推出去。
            while not clock_evt.wait(0.05):
                if not self._current(generation):
                    return False
            if time.perf_counter() >= clock_evt.retire_at:
                return True  # obsolete speech, not a renderer failure
        try:
            container = pyav.open(io.BytesIO(mp4))
            frames_seen = 0
            if AV_TRACE:
                due0 = self._af_due_at(start_step, 0)
                logger.info(
                    "[AVTRACE] decode start_step=%s due0=%+.3fs shift=%.3fs "
                    "vfq=%d srcq=%d t0=%s steps=%s",
                    start_step, due0 + self._af_anchor_shift - time.perf_counter(),
                    self._af_anchor_shift, self._video_queue.qsize(),
                    self._af_video_sources.qsize(),
                    ('%.3f' % (time.perf_counter() - self._af_t0)) if self._af_t0 else '-',
                    self._af_pushed_steps)
            try:
                stream = container.streams.video[0]
                for frame in container.decode(stream):
                    if not self._current(generation):
                        return False
                    if (sample_count is not None
                            and frames_seen * self.sample_rate >= sample_count * RENDER_FPS):
                        break
                    if clock_evt and time.perf_counter() >= clock_evt.retire_at:
                        return True
                    img = frame.to_ndarray(format="bgr24")
                    origin = clock_evt.origin if clock_evt else self._af_t0
                    due = frame_due_at(origin, start_step, frames_seen, time.perf_counter(),
                                       fps=RENDER_FPS)
                    frames_seen += 1
                    self._af_video_frames += 1
                    now = time.perf_counter()
                    effective_due = due + (clock_evt.shift if clock_evt else self._af_anchor_shift)
                    if should_drop_due(effective_due, now, AUDIO_FIRST_VIDEO,
                                       tolerance_sec=VIDEO_DROP_TOLERANCE):
                        self._af_dropped_frames += 1
                        continue  # too late: never show stale lips
                    started = clock_evt.video_started if clock_evt else self._af_video_started
                    if should_resync_due(effective_due, now, started,
                                         VIDEO_RESYNC_LAG_SEC):
                        # delay 策略的有界追帧：画面已经起播后，落后音频超过
                        # 阈值的帧直接丢，避免“永不丢帧”把声画错位一直累积。
                        self._af_resync_drops += 1
                        continue
                    if not self._queue_put(self._video_queue,
                                           (img, generation, due, clock_evt), generation):
                        return False
            finally:
                container.close()
            if self._af_dropped_frames:
                logger.info("[RemoteM150] video frame drops=%d/%d tolerance=%.3fs",
                            self._af_dropped_frames, self._af_video_frames,
                            VIDEO_DROP_TOLERANCE)
            if self._af_resync_drops:
                logger.info(
                    "[RemoteM150] video resync drops=%d/%d lag>%.0fms "
                    "(policy=%s; shift=%.3fs; re-anchored to audio clock)",
                    self._af_resync_drops, self._af_video_frames,
                    VIDEO_RESYNC_LAG_SEC * 1000.0, AUDIO_FIRST_VIDEO,
                    self._af_anchor_shift)
            return frames_seen > 0
        except Exception:
            logger.exception("[RemoteM150] audio-first mp4 decode failed")
            return False

    def _fetch_loop(self):
        while not self._render_quit.is_set():
            try:
                item = self._render_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            # 取片后立刻在锁内认领结果/占住渲染权；预取侧另有 50ms 队首
            # 静置窗口，保证本片请求先于下一片发往服务端。
            try:
                claim_result, claim_wait = self._claim_prefetch(item)
                self._fetch_one(item, claim_result, claim_wait)
            except Exception:
                logger.exception("[RemoteM150] fetch loop item failed; continuing")
                self._release_render(id(item))
                self._queue_put(self._frame_queue,
                                ("sentence_end", None, None, item[2]), item[2])

    def _peek_render_queue(self):
        """非破坏性读取队首；队列被替换成普通 Queue 时安全降级。"""
        peek = getattr(self._render_queue, "peek", None)
        if peek is None:
            return None
        try:
            return peek()
        except Exception:
            return None

    def _claim_prefetch(self, item):
        """原子地取本片预渲染结果或占住渲染权，避免下一片抢先送渲。

        返回 (result, waiting_event)。result 非空表示可直接消费；waiting
        表示同片正在预取（可能先拿到结果，也可能预取放弃后由本线程自渲）。
        未拿到 result 时 _render_active 已置为本片 id，直到本片请求结束。
        """
        key = id(item)
        if not (PREFETCH_ENABLED and self._prefetch_context_ok):
            with self._prefetch_lock:
                self._render_active = key
            return None, None
        with self._prefetch_lock:
            if key in self._prefetch_ready:
                return self._prefetch_ready.pop(key), None
            waiting = self._prefetch_inflight.get(key)
            # 即使正等待同片预取，也先占住渲染权：预取线程不能越过本片
            # 去发下一片，否则服务端串行时可能让本片请求排在后面。
            self._render_active = key
            return None, waiting

    def _release_render(self, key):
        with self._prefetch_lock:
            if self._render_active == key:
                self._render_active = None

    def _prefetch_loop(self):
        """播放当前片期间，提前渲染队列头的下一片（最多领先一片）。"""
        while not self._render_quit.is_set():
            item = self._peek_render_queue()
            now = time.monotonic()
            claimed = False
            if item is not None:
                key = id(item)
                if key != self._prefetch_seen_key:
                    self._prefetch_seen_key = key
                    self._prefetch_seen_at = now
                elif (now - self._prefetch_seen_at >= 0.1
                        and self._prefetch_context_ok):
                    with self._prefetch_lock:
                        if (self._render_active is None
                                and key not in self._prefetch_ready
                                and key not in self._prefetch_inflight):
                            # 占位后立刻释放锁；HTTP 请求期间不持锁，flush 照常执行。
                            self._prefetch_inflight[key] = Event()
                            claimed = True
            else:
                self._prefetch_seen_key = None
            if not claimed:
                self._render_quit.wait(0.02)
                continue
            self._run_prefetch(item)

    def _run_prefetch(self, item):
        try:
            self._prefetch_one(item)
        except Exception:
            # 预渲染异常不能让 _fetch_one 永远等 Event；释放占位后按需重试。
            logger.exception("[RemoteM150] prefetch failed")
            with self._prefetch_lock:
                event = self._prefetch_inflight.pop(id(item), None)
            if event is not None:
                event.set()

    def _prefetch_one(self, item):
        samples, raw_meta, generation, is_end = item
        key = id(item)
        started = time.perf_counter()
        if not self._current(generation):
            with self._prefetch_lock:
                event = self._prefetch_inflight.pop(key, None)
            if event is not None:
                event.set()
            return
        # context 需要顺序前文；开启时 pre 取被禁用，这里再兜底一次。
        if not self._prefetch_context_ok:
            with self._prefetch_lock:
                event = self._prefetch_inflight.pop(key, None)
            if event is not None:
                event.set()
            return
        # 槽位不足时不抢请求，交回 _fetch_one 按原逻辑处理（含 audio-only 兜底）。
        if not self._request_slots.acquire(blocking=False):
            with self._prefetch_lock:
                event = self._prefetch_inflight.pop(key, None)
            if event is not None:
                event.set()
            return
        is_start = raw_meta.get("_remote_m150_start", True)
        sample_offset = int(raw_meta.get("_remote_sample_offset", 0) or 0)
        start_frame = (0 if is_start else
                       max(0, sample_offset * SOURCE_FPS // self.sample_rate))
        headers = {"Content-Type": "application/octet-stream"}
        if CONTINUITY:
            headers["X-Render-Start-Frame"] = str(start_frame)
        render_samples = samples
        minimum = int(0.2 * self.sample_rate)
        if samples.size < minimum:
            render_samples = np.pad(samples, (0, minimum - samples.size))
        result = self._render_http(
            render_samples, headers,
            timeout_read=REMOTE_TIMEOUT_READ_FIRST if is_start else None,
            retry=is_start, generation=generation,
        )
        with self._prefetch_lock:
            # 请求期间可能已 flush；过期结果丢掉，避免下一句误用。
            event = self._prefetch_inflight.pop(key, None)
            if event is not None and self._current(generation):
                self._prefetch_ready[key] = result
        if event is not None:
            event.set()
        logger.info("[RemoteM150] prefetch audio=%.2fs render=%.2fs start=%s end=%s start_frame=%d",
                    samples.size / self.sample_rate, time.perf_counter() - started,
                    is_start, is_end, start_frame)

    def _render_http(self, render_samples, headers, timeout_read=None, *,
                     retry=False, generation=None):
        """POST 一片 WAV；调用方先 acquire _request_slots，这里负责 release。

        retry=True 时对首片的瞬时失败（超时/连接错误/HTTP 5xx/429）重试一次，
        重试仍受 generation 取消约束；4xx 和其他异常不重试。
        """
        result = {}
        started = time.perf_counter()
        first_timeout = (timeout_read if timeout_read is not None
                         else REMOTE_TIMEOUT_READ)
        attempts = 2 if retry else 1
        try:
            body = _wav_bytes(render_samples, self.sample_rate)
            for attempt in range(attempts):
                if attempt and generation is not None and not self._current(generation):
                    break
                attempt_timeout = first_timeout if attempt == 0 else REMOTE_TIMEOUT_READ_RETRY
                transient = False
                result = {}
                try:
                    res = requests.post(
                        f"{self.render_url}/render", data=body,
                        headers=headers,
                        timeout=(REMOTE_TIMEOUT_CONNECT, attempt_timeout),
                    )
                    if res.status_code == 200 and res.content:
                        result["mp4"] = res.content
                        if CONTINUITY and not (getattr(res, "headers", None) or {}).get("X-Start-Frame"):
                            if not self._continuity_warned:
                                self._continuity_warned = True
                                logger.warning("[RemoteM150] render server lacks start_frame "
                                               "support; material restarts each chunk")
                    else:
                        logger.warning("[RemoteM150] render HTTP %s", res.status_code)
                        result["err"] = f"render HTTP {res.status_code}"
                        transient = res.status_code == 429 or res.status_code >= 500
                except Exception as exc:
                    logger.warning("[RemoteM150] render failed: %s", exc)
                    result["err"] = f"render failed: {exc}"
                    transient = isinstance(
                        exc, (requests.exceptions.Timeout,
                              requests.exceptions.ConnectionError, ConnectionError))
                if not transient or attempt + 1 >= attempts:
                    break
                if generation is not None and not self._current(generation):
                    break
                logger.warning("[RemoteM150] render transient failure (%s); retrying once",
                               result.get("err"))
        finally:
            self._request_slots.release()
        result["_elapsed"] = time.perf_counter() - started
        return result

    def _fetch_one(self, item, claim_result=_UNSET, claim_wait=None):
        samples, meta, generation, is_end = item
        if not self._current(generation):
            return
        key = id(item)
        if claim_result is _UNSET:
            # 直接调用（测试/兜底）时自行认领。
            claim_result, claim_wait = self._claim_prefetch(item)
        if not self._current(generation):
            if claim_result is None:
                self._release_render(key)
            return
        is_start = meta.get("_remote_m150_start", True)
        sample_offset = int(meta.get("_remote_sample_offset", 0) or 0)
        meta = {k: v for k, v in meta.items()
                if k not in ("_remote_m150_start", "_remote_sample_offset",
                             "_remote_prebuffer_samples")}
        seq = meta.get("_remote_speech_id")
        with self._buf_lock:
            state = self._turns.get(seq, self)
        # Material frame for this chunk's first frame.  The chunk's samples are
        # a contiguous slice [sample_offset, sample_offset+N) of the sentence,
        # so this is the audio-derived cursor; it equals the number of frames
        # already fed for 40 ms aligned cuts (see design.md).
        start_frame = (0 if is_start else
                       max(0, sample_offset * SOURCE_FPS // self.sample_rate))
        context_samples = 0
        context_prefix = None
        if getattr(self, "_context_cfg_samples", 0) >= self.chunk * 2:
            unit = self.chunk * 2
            # Server contract: 0..4000 ms.  Cap client-side so a typo in the
            # env var cannot turn every chunk into a 400 -> audio-only.
            context_samples = min((self._context_cfg_samples // unit) * unit,
                                  4000 * self.sample_rate // 1000)
            prev = None if is_start else state._render_tail
            if prev is not None and prev.size:
                usable = (min(prev.size, context_samples) // unit) * unit
                if usable:
                    context_prefix = prev[-usable:].copy()
            base = prev if prev is not None else np.zeros(0, dtype=np.float32)
            state._render_tail = np.concatenate([base, samples])[-context_samples:].copy()
        elif getattr(state, "_render_tail", None) is not None:
            state._render_tail = None
        # Decide per sentence: audio-first only if the first cut fits the
        # safety cap (sentence-rendering TTS sends whole long lines -> old path).
        audio_first_chunk = False
        af_start_step = 0
        pending_start_audio = None
        start_clock = None
        if AUDIO_FIRST:
            limit = (int(AUDIO_FIRST_MAX_CHUNK * self.sample_rate)
                     if AUDIO_FIRST_MAX_CHUNK > 0 else 0)
            if is_start:
                af_ok = (not limit or samples.size <= limit)
                state._af_fetch_clock = _SpeechClock() if af_ok else None
                state._af_sentence_audio_first = af_ok
                state._af_fetch_steps = 0
            else:
                af_ok = state._af_sentence_audio_first
            if af_ok:
                start_clock = state._af_fetch_clock
                steps = int(-(-samples.size // self.chunk))
                af_start_step = state._af_fetch_steps
                state._af_fetch_steps += steps
                item = (samples, meta, generation, is_start, is_end, af_start_step)
                if is_start:
                    # 首片必须先有画面（或明确降级为纯音频）才让 pacer
                    # 开时钟；否则短回答会出现音频先跑、嘴型追 0.5–1.8s。
                    pending_start_audio = item
                else:
                    self._play_when_head(seq, generation, lambda item=item: self._af_audio_queue.put(item + (start_clock,)))
                audio_first_chunk = True
                if is_end:
                    state._af_sentence_audio_first = False
        result = claim_result
        prefetched = result is not None
        if result is None and claim_wait is not None:
            # 同片正在预取：这里只等视频/渲染结果；首片音频在结果出来后
            # 才交给 pacer，保证开口第一帧已经有对应画面。
            while self._current(generation) and not claim_wait.wait(0.05):
                pass
            if not self._current(generation):
                self._release_render(key)
                return
            with self._prefetch_lock:
                result = self._prefetch_ready.pop(key, None)
                if result is not None and self._render_active == key:
                    self._render_active = None
            prefetched = result is not None
        started = time.perf_counter()
        if result is None:
            prefetched = False
            result = {}
            try:
                if not self._current(generation):
                    return
                # 服务端拒绝 <0.2s；只对送渲 WAV 补零，播放仍用原始 PCM。
                render_samples = samples
                minimum = int(0.2 * self.sample_rate)
                if samples.size < minimum:
                    render_samples = np.pad(samples, (0, minimum - samples.size))
                headers = {"Content-Type": "application/octet-stream"}
                if CONTINUITY:
                    headers["X-Render-Start-Frame"] = str(start_frame)
                if context_prefix is not None and context_prefix.size:
                    headers["X-Render-Audio-Offset-Ms"] = str(
                        context_prefix.size * 1000 // self.sample_rate)
                    render_samples = np.concatenate([context_prefix, render_samples])
                done = Event()

                def request_render():
                    try:
                        result.update(self._render_http(
                            render_samples, headers,
                            timeout_read=REMOTE_TIMEOUT_READ_FIRST if is_start else None,
                            retry=is_start, generation=generation,
                        ))
                    except Exception as exc:
                        result["err"] = f"render failed: {exc}"
                    finally:
                        done.set()

                if self._request_slots.acquire(blocking=False):
                    Thread(target=request_render, name="remote-request", daemon=True).start()
                    while self._current(generation) and not done.wait(0.05):
                        pass
                    if not self._current(generation):
                        # Let an immediately-failing aborted request release its
                        # render slot before the caller (and tests) observes it.
                        done.wait(0.5)
                        return
                else:
                    logger.warning("[RemoteM150] prior render requests still in flight; audio-only fallback")
                    result["err"] = "render queue congested"
            finally:
                self._release_render(key)
        render_elapsed = result.pop("_elapsed", time.perf_counter() - started)
        chunk_audio_sec = samples.size / self.sample_rate
        if not result.get("err"):
            self._note_render_supply(chunk_audio_sec, render_elapsed)
        logger.info("[RemoteM150] chunk audio=%.2fs render=%.2fs start=%s end=%s "
                    "start_frame=%d ctx=%dms prefetched=%s",
                    chunk_audio_sec, render_elapsed,
                    is_start, is_end, start_frame,
                    (context_prefix.size * 1000 // self.sample_rate)
                    if context_prefix is not None and context_prefix.size else 0,
                    prefetched)
        # Keep rendering/prefetching other lines. Only the current consumed
        # owner may hand PCM/MP4 to either of the two playback writers.
        self._play_when_head(seq, generation, lambda: self._deliver_rendered(
            samples, meta, generation, is_start, is_end, result, audio_first_chunk,
            pending_start_audio, af_start_step, start_clock))

    def _deliver_rendered(self, samples, meta, generation, is_start, is_end, result,
                          audio_first_chunk, pending_start_audio, af_start_step, start_clock):
        if not self._current(generation):
            return
        mp4 = result.get("mp4")
        if audio_first_chunk:
            # 首片音频在 render 返回后才交给 pacer；video 线程等 pacer 开
            # 时钟后再解码，保证首帧 due=t0 而不是“解码时 t0 还是 None”。
            if not self._current(generation):
                return
            if pending_start_audio is not None:
                self._af_audio_queue.put(pending_start_audio + (start_clock,))
            if mp4:
                # Decode in the dedicated video thread so the next chunk's
                # audio can be queued while this video drains at 25 fps.
                self._queue_put(self._af_video_sources,
                                (mp4, generation, af_start_step, start_clock, samples.size),
                                generation)
            else:
                self._audio_only = True
                if result.get("err"):
                    self._render_error = result["err"]
                elif not AUDIO_ONLY_FALLBACK:
                    self._render_error = "render unavailable"
            return
        decoded = False
        if mp4:
            decoded = self._decode_and_feed(mp4, meta, generation, samples, is_start, is_end)
            if not decoded and not result.get("err"):
                result["err"] = "render decode failed"
        if not decoded and self._current(generation):
            # 记录本次走了 audio-only：页面据此显示“人物画面降级”。
            self._audio_only = True
            if result.get("err"):
                self._render_error = result["err"]
            elif not AUDIO_ONLY_FALLBACK:
                self._render_error = "render unavailable"
        elif decoded:
            # 正常出画面即视为恢复，清空降级标志。
            self._audio_only = False
            self._render_error = None
        if not decoded and self._current(generation):
            if AUDIO_ONLY_FALLBACK:
                self._feed_audio_only(samples, meta, is_end, generation, is_start)
            elif is_end:
                # 即使禁用音频兜底，也要让终态经过音轨消费，释放 pending。
                self._feed_audio_only(np.zeros(self.chunk, dtype=np.float32),
                                      meta, True, generation, is_start)

    def _decode_and_feed(self, mp4, meta, generation, samples=None, is_start=True, is_end=True):
        if pyav is None:
            return False
        try:
            container = pyav.open(io.BytesIO(mp4))
            video = []
            decoded_audio = []
            try:
                for frame in container.decode():
                    if not self._current(generation):
                        return False
                    if isinstance(frame, pyav.video.frame.VideoFrame):
                        # Decode the complete segment before enqueueing any frame;
                        # a corrupt MP4 can then safely fall back without replay.
                        video.append(frame.to_ndarray(format="bgr24"))
                    elif samples is None and isinstance(frame, pyav.audio.frame.AudioFrame):
                        arr = frame.to_ndarray().reshape(-1).astype(np.float32)
                        if frame.sample_rate != self.sample_rate:
                            import resampy
                            arr = resampy.resample(arr, frame.sample_rate, self.sample_rate)
                        decoded_audio.append(arr)
            finally:
                container.close()
            if not video:
                return False
            if samples is None:
                samples = np.concatenate(decoded_audio) if decoded_audio else np.zeros(0, dtype=np.float32)
            return self._feed_frames(samples, meta, generation, is_start, is_end, video)
        except Exception:
            logger.exception("[RemoteM150] mp4 decode failed")
            return False

    def enqueue_audio_only_pcm(self, pcm, meta, generation):
        """接收一帧 audio-only 20ms PCM（int16）；返回 False 表示已过期。

        audio-first 下送入专用 pacer 按墙钟排程并预缓冲；关闭时保持旧队列。
        """
        if not self._current(generation):
            return False
        meta = dict(meta or {})
        if not AUDIO_FIRST:
            return self._queue_put(
                self._frame_queue, ("audio", pcm, meta, generation), generation)
        status = meta.pop("status", "")
        is_start = status == "start"
        is_end = status == "end"
        samples = np.asarray(pcm, dtype=np.float32).reshape(-1) / 32768.0
        if not samples.size:
            return True
        with self._direct_audio_lock:
            if (is_start or self._direct_audio_clock is None
                    or self._direct_audio_gen != generation):
                self._direct_audio_clock = _SpeechClock()
                self._direct_audio_steps = 0
                self._direct_audio_gen = generation
            clock = self._direct_audio_clock
            steps = self._direct_audio_steps
            meta["_af_direct_audio"] = True
            self._af_audio_queue.put((
                samples, meta, generation, is_start, is_end, steps, clock))
            self._direct_audio_steps = steps + int(
                -(-samples.size // self.chunk))
            if is_end:
                self._direct_audio_clock = None
        return True

    def _feed_audio_only(self, samples, meta, is_end, generation=None, is_start=True):
        if generation is None:
            generation = self._active_generation
        return self._feed_frames(samples, meta, generation, is_start, is_end, [])

    def _feed_frames(self, samples, meta, generation, is_start, is_end, video):
        steps = int(np.ceil(samples.size / self.chunk))
        next_video = 0
        for step in range(steps):
            if not self._current(generation):
                return False
            # Enqueue each output picture in the 20 ms PCM slot containing
            # its timestamp. Integer sample arithmetic also excludes frames
            # from the padding added solely to satisfy the render service.
            slot_end = min((step + 1) * self.chunk, samples.size)
            while (next_video < len(video)
                    and next_video * self.sample_rate < slot_end * RENDER_FPS):
                img = video[next_video]
                next_video += 1
                if not self._queue_put(self._frame_queue, ("video", img, None, generation), generation):
                    return False
            seg = samples[step*self.chunk:(step+1)*self.chunk]
            if seg.size < self.chunk:
                seg = np.pad(seg, (0, self.chunk - seg.size))
            ep = dict(meta)
            if step == 0 and is_start:
                ep["status"] = "start"
            elif step == steps - 1 and is_end:
                ep["status"] = "end"
            pcm = (np.clip(seg, -1, 1) * 32767.0).astype(np.int16)
            if not self._queue_put(self._frame_queue, ("audio", pcm, ep, generation), generation):
                return False
        if is_start and is_end and steps == 1:
            ep = dict(meta, status="end")
            if not self._queue_put(self._frame_queue, ("audio", np.zeros(self.chunk, dtype=np.int16), ep, generation), generation):
                return False
        if is_end:
            self._queue_put(self._frame_queue, ("sentence_end", None, None, generation), generation)
        return True

    def flush_talk(self):
        with self._submit_lock, self._playback_lock:
            with self._buf_lock:
                self._active_generation += 1
                self._discard_prepared_start()
                self._sent_buf = []
                self._sent_samples = 0
                self._sent_buf_offset = 0
                self._render_tail = None
                self._last_video_frame = None
                self._sent_meta = {}
                self._sent_open = False
                self._sent_owner = None
                self._retired_owners.clear()
                self._open_inputs.clear()
                self._tts_tickets.clear()
                pending_close = [close for turn in self._turns.values()
                                 for _, close in turn.jobs if close is not None]
                self._turns.clear()
                self._pending_ids.clear()
                self._pending_sentences = 0
                self.speaking = False
            # 空闲动作是用户选择的状态，应跨句子保留；BaseAvatar.flush_talk
            # 会把它清成 0（那是为了中断一次性动作音频），这里恢复选择。
            for close in pending_close:
                close()
            idle_state = self.custom_audiotype
            super().flush_talk()
            if idle_state > 1 and idle_state in self.custom_img_cycle:
                self.custom_audiotype = idle_state
            # 已完成的预渲染结果属于旧句，直接丢弃；在途请求无法取消，
            # 完成时会因 generation 不匹配自行丢弃。
            with self._prefetch_lock:
                self._prefetch_ready.clear()
            queues = [self._render_queue, self._frame_queue]
            for name in ("_af_audio_queue", "_video_queue", "_af_video_sources"):
                q = getattr(self, name, None)
                if q is not None:
                    queues.append(q)
            for q in queues:
                while True:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        break
            self._af_pending_video = None
            self._af_open = False
            self._af_sentence_audio_first = False
            self._af_fetch_steps = 0
            self._af_t0 = None
            self._af_playing_clock = self._af_fetch_clock = None
            self._af_pushed_steps = 0
            self._af_anchor_shift = 0.0
            self._af_starve_started_at = None
            if hasattr(self.output, "flush_pending"):
                self.output.flush_pending()
            # start 可能已通过 data channel；按原事件发送一个兼容旧页面的取消终态。
            if self._caption_meta and self._caption_meta.get("text"):
                event = dict(self._caption_meta, status="end", cancelled=True)
                super().notify(event)
            self._caption_meta = None

    def inference_batch(self, index, audiofeat_batch):
        return None

    def get_avatar_length(self):
        return 1


def load_model():
    return None


def load_avatar(avatar_id):
    return None


def warm_up(batch_size, model):
    logger.info("[RemoteM150] warm_up skipped (no local GPU)")
