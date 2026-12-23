"""Cached fixed-line playback for RemoteMuseAvatar.

Adapted from ``optimization/architecture/cache_player.py`` for the shipped app.
The production avatar keeps a thin ``put_msg_txt`` override plus this feeder.
It reuses the avatar's existing ``_frame_queue`` / ``render()`` loop, so
``_pending``, ``sentence_end``, ``_speech_seq``, ``notify()`` and interruption
(``flush_talk``) keep working unchanged.

Design notes
------------
* Load happens synchronously in ``play()`` (audio ~1 ms + first video frame
  ~10 ms) BEFORE claiming a speech id, so a failed load can still fall back to
  live TTS without leaving a dangling pending id.
* The feeder thread interleaves ``video`` every 40 ms (1 frame per 2 audio
  steps) exactly like ``_feed_frames``, but decodes one frame at a time instead
  of buffering the whole clip (306 frames @1280x698 would be ~820 MB).
* Backpressure comes from the existing bounded ``_frame_queue`` (200) and the
  WebRTC audio track (100): the feeder blocks, playback paces itself.
* ``flush_talk`` bumps ``_active_generation`` and drains the queue; every put
  goes through ``_queue_put`` which re-checks ``_current(generation)``, so an
  interrupt stops the clip within ~50 ms. A newer sentence claimed by
  ``put_audio_frame`` also stops this feeder (speech-id check).
"""
from __future__ import annotations

import os
import threading
import time
from typing import Optional

import numpy as np

try:
    from utils import trace
except Exception:  # 直接脚本导入时允许缺少包
    trace = None

try:  # imported as ``avatars.fixed_cache_player`` in the app
    from avatars.fixed_cache_store import (
        CachedClip, ClipStore, CHUNK, segment_texts,
    )
except ImportError:  # direct script/test import from the avatars directory
    from fixed_cache_store import (  # type: ignore[no-redef]
        CachedClip, ClipStore, CHUNK, segment_texts,
    )


# The procedural Xiaotai stage paints its own canvas over the WebRTC video;
# only the audio track is visible to the audience. Audio-only cache clips are
# therefore safe (and 10-20s faster to build) for this presenter only.
AUDIO_ONLY_PRESENTERS = frozenset({"a924-glide-b"})
CACHE_KINDS_DEFAULT = "opening,closing"
try:
    SEGMENT_WAIT_SEC = max(0.0, float(os.getenv(
        "HOST_FIXED_CACHE_SEGMENT_WAIT_SEC", "90")))
except (TypeError, ValueError):
    SEGMENT_WAIT_SEC = 90.0
# 缓存视频仍是 25 fps；播放时钟可到 30 fps，用重复帧保持时长和音画同步。
_OUTPUT_FPS_RAW = os.getenv("KUNYU_RENDER_FPS",
                            os.getenv("REMOTE_RENDER_FPS", "25"))
try:
    OUTPUT_FPS = int(_OUTPUT_FPS_RAW)
except (TypeError, ValueError):
    OUTPUT_FPS = 25
SOURCE_FPS = 25
if OUTPUT_FPS not in (25, 30):
    OUTPUT_FPS = 25
# 缓存播放也提前 3 帧入队，避免 20ms 音频步进把视频轨饿出空档。
try:
    CACHE_VIDEO_LEAD_FRAMES = max(0, int(os.getenv(
        "HOST_FIXED_CACHE_VIDEO_LEAD_FRAMES", "3")))
except (TypeError, ValueError):
    CACHE_VIDEO_LEAD_FRAMES = 3


def cache_kinds() -> tuple[str, ...]:
    raw = os.getenv("HOST_FIXED_CACHE_KINDS", CACHE_KINDS_DEFAULT)
    return tuple(k.strip() for k in raw.split(",") if k.strip())


def plan_clip(steps: int, frames: int, fps: int = 25) -> list[tuple[int, Optional[int]]]:
    """Return [(audio_step, video_index|None)] for one clip.

    ``fps=25`` keeps the historical 2 audio steps per frame. At 30 fps a
    frame is due every 1.667 audio steps; the extra frames reuse the last
    decoded picture, so duration and A/V stay aligned without rebuilding
    the 25 fps cache.
    """
    fps = fps or 25
    limit = frames if fps == SOURCE_FPS else int(round(frames * fps / SOURCE_FPS))
    plan = []
    last = -1
    for step in range(steps):
        out_idx = 0 if step == 0 else int(step * fps / 50.0)
        if out_idx != last and out_idx < limit:
            plan.append((step, out_idx))
            last = out_idx
        else:
            plan.append((step, None))
    return plan


def clip_steps(audio: np.ndarray, chunk: int = CHUNK) -> int:
    return int(np.ceil(audio.size / chunk))


class CachedClipPlayer:
    def __init__(self, store: ClipStore, *, avatar_id: str, voice: str,
                 tts_engine: str = "omnitts",
                 kinds: Optional[tuple[str, ...]] = None,
                 require_kind: bool = True):
        self.store = store
        self.avatar_id = avatar_id
        self.voice = voice
        self.tts_engine = tts_engine
        self.kinds = kinds or cache_kinds()
        self.require_kind = require_kind
        self.SEGMENT_WAIT_SEC = SEGMENT_WAIT_SEC

    # ── lookup ───────────────────────────────────────────────
    def _warn_missing_voice(self, voice: str) -> None:
        """缓存 key 含音色：某音色一个 clip 都没有时显性告警（整个进程只报一次）。

        warn-once 集合在 ``fixed_cache_admin`` 里按 ``(avatar, voice)`` 共享，
        第一次建会话的告警与这里只留一条，且状态接口调用过就不再重复。
        """
        if not voice:
            return
        try:
            voices = self.store.voices(self.avatar_id)
        except Exception:
            return
        if voices.get(voice):
            return
        from avatars.fixed_cache_admin import warn_nocache_once
        if not warn_nocache_once(self.avatar_id, voice):
            return
        try:
            from utils.logger import logger
            logger.warning(
                "[FixedCache] no clips for voice=%r (cached=%s, avatar=%s); "
                "this voice always synthesizes live (+1-3s on fixed lines)",
                voice, voices, self.avatar_id)
        except Exception:
            pass

    def _voice_for(self, datainfo: dict) -> str:
        """Per-message voice override must match the clip or it is a miss."""
        tts = (datainfo or {}).get("tts")
        if isinstance(tts, dict):
            ref = tts.get("ref_file")
            if ref:
                return str(ref)
        return self.voice

    def maybe_play(self, avatar, text: str, datainfo: dict,
                   presenter: Optional[str] = None) -> bool:
        kind = (datainfo or {}).get("kind")
        if not kind:
            return False
        if self.require_kind and kind not in self.kinds:
            return False
        voice = self._voice_for(datainfo)
        if presenter is None:
            presenter = (datainfo or {}).get("_stage_presenter")
        prefer_audio_only = str(presenter or "").strip() in AUDIO_ONLY_PRESENTERS
        lookup_preferred = getattr(self.store, "lookup_preferred", None)
        if lookup_preferred is not None:
            clip = lookup_preferred(
                prefer_audio_only=prefer_audio_only, kind=kind, text=text,
                avatar_id=self.avatar_id, voice=voice,
                tts_engine=self.tts_engine, check_video=False)
        else:
            clip = self.store.lookup(
                kind=kind, text=text, avatar_id=self.avatar_id, voice=voice,
                tts_engine=self.tts_engine, check_video=False)
        if clip is None and prefer_audio_only:
            segments = segment_texts(text)
            if segments:
                first = self._segment_clip(kind, segments[0], voice)
                if first is not None:
                    return self.play_segments(
                        avatar, text, kind, datainfo, segments, voice, first)
        if clip is None:
            self._warn_missing_voice(voice)
            return False
        return self.play(avatar, clip, text, kind, datainfo,
                         audio_only_play=prefer_audio_only)

    def _segment_clip(self, kind: str, seg_text: str, voice: str):
        try:
            return self.store.lookup(
                kind=kind, text=seg_text, avatar_id=self.avatar_id,
                voice=voice, tts_engine=self.tts_engine, check_video=False,
                audio_only=True, segment=True)
        except Exception:
            return None

    def play_segments(self, avatar, text: str, kind: str, datainfo: dict,
                      segments: list[str], voice: str, first_clip) -> bool:
        """Play sentence children as one speech id, waiting for late children."""
        generation = avatar._active_generation
        try:
            first_audio = first_clip.read_audio()
        except Exception:
            return False
        if first_audio.size < CHUNK:
            return False
        meta = {"text": text, "_display_text": text, "kind": kind}
        for key in ("_trace_id", "_turn_id"):
            value = (datainfo or {}).get(key)
            if value is not None:
                meta[key] = value
        admit = getattr(avatar, "_admit_cached_clip", None)
        close = lambda: None  # noqa: E731
        if admit is not None:
            def enqueue(seq):
                meta["_remote_speech_id"] = seq
                self._run_segments_audio_only(
                    avatar, segments, first_audio, meta, generation, seq,
                    kind=kind, voice=voice, fifo=True)

            return admit(generation, (datainfo or {}).get("_remote_fifo_ticket"),
                         enqueue, close)
        with avatar._buf_lock:
            if not avatar._current(generation):
                return False
            avatar._speech_seq += 1
            seq = avatar._speech_seq
            meta["_remote_speech_id"] = seq
            avatar._sent_generation = generation
            avatar._sent_buf = []
            avatar._sent_samples = 0
            avatar._sent_meta = dict(meta)
            avatar._sent_open = True
            avatar._sent_first = False
            avatar._sent_owner = None
            avatar._sent_from_tts = False
            avatar._pending_ids.add(seq)
            avatar._pending_sentences = len(avatar._pending_ids)
            avatar.speaking = True
        t = threading.Thread(
            target=self._run_segments_audio_only, name="cache-clip-segments",
            daemon=True,
            args=(avatar, segments, first_audio, meta, generation, seq),
            kwargs={"kind": kind, "voice": voice, "fifo": False})
        t.start()
        return True

    def _wait_segment_audio(self, avatar, generation, seq, seg_text: str, *,
                            kind: str, voice: str, fifo: bool = False):
        deadline = time.monotonic() + max(0.0, float(self.SEGMENT_WAIT_SEC))
        while True:
            if not avatar._current(generation) or (
                    not fifo and not self._still_current(avatar, generation, seq)):
                return None
            clip = self._segment_clip(kind, seg_text, voice)
            if clip is not None:
                try:
                    audio = clip.read_audio()
                    if audio.size >= CHUNK:
                        return audio
                except Exception:
                    pass
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.05)

    def _run_segments_audio_only(self, avatar, segments, first_audio, meta,
                                 generation, seq, *, kind: str = "",
                                 voice: str = "", fifo: bool = False):
        """Feed sentence clips as one continuous line; wait briefly for fill-in."""
        started = False
        ended = False
        last_idx = len(segments) - 1
        for idx, seg_text in enumerate(segments):
            if not avatar._current(generation) or (
                    not fifo and not self._still_current(avatar, generation, seq)):
                return
            audio = first_audio if idx == 0 else self._wait_segment_audio(
                avatar, generation, seq, seg_text, kind=kind, voice=voice,
                fifo=fifo)
            if audio is None:
                break
            steps = clip_steps(audio)
            padded = np.zeros(steps * CHUNK, dtype=np.float32)
            padded[:audio.size] = audio
            for step in range(steps):
                if not avatar._current(generation) or (
                        not fifo and not self._still_current(avatar, generation, seq)):
                    return
                seg = padded[step * CHUNK:(step + 1) * CHUNK]
                ep = dict(meta)
                is_first = not started
                is_final = idx == last_idx and step == steps - 1
                if is_first:
                    ep["status"] = "start"
                    started = True
                elif is_final:
                    ep["status"] = "end"
                    ended = True
                pcm = (np.clip(seg, -1.0, 1.0) * 32767.0).astype(np.int16)
                if not avatar._queue_put(
                        avatar._frame_queue, ("audio", pcm, ep, generation),
                        generation):
                    return
        if started and not ended and avatar._current(generation):
            if not avatar._queue_put(
                    avatar._frame_queue,
                    ("audio", np.zeros(CHUNK, dtype=np.int16),
                     dict(meta, status="end"), generation), generation):
                return
            ended = True
        if started:
            avatar._queue_put(avatar._frame_queue,
                              ("sentence_end", None, None, generation),
                              generation)
        with avatar._buf_lock:
            if not fifo and generation == avatar._active_generation:
                avatar._sent_open = False
                avatar._sent_owner = None
                avatar._sent_meta = {}

    # ── playback ─────────────────────────────────────────────
    def play(self, avatar, clip: CachedClip, text: str, kind: str,
             datainfo: Optional[dict] = None,
             audio_only_play: bool = False) -> bool:
        # Preload BEFORE claiming the speech id: failure => live fallback.
        generation = avatar._active_generation
        container = None
        audio_only = bool(getattr(clip.meta, "audio_only", False)
                          or audio_only_play)
        vgen = None
        first = None
        try:
            audio = clip.read_audio()
            if not audio_only:
                container = clip.open_video()
                vstream = container.streams.video[0]
                vgen = container.decode(vstream)
                first = next(vgen).to_ndarray(format="bgr24")
        except Exception:
            if container is not None:
                try:
                    container.close()
                except Exception:
                    pass
            return False
        if audio.size < CHUNK:
            if container is not None:
                container.close()
            return False

        meta = {"text": text, "_display_text": text, "kind": kind}
        # 缓存播放也要携带会议追踪上下文，否则 cached opening/closing
        # 在 SLI 里没有首音频/首帧时间点。
        for key in ("_trace_id", "_turn_id"):
            value = (datainfo or {}).get(key)
            if value is not None:
                meta[key] = value
        admit = getattr(avatar, "_admit_cached_clip", None)
        close = container.close if container is not None else (lambda: None)
        if admit is not None:
            def enqueue(seq):
                meta["_remote_speech_id"] = seq
                self._run(avatar, audio, container, vgen, first, meta,
                          generation, seq, clip.meta.fps, fifo=True,
                          audio_only=audio_only)

            return admit(generation, (datainfo or {}).get("_remote_fifo_ticket"),
                         enqueue, close)

        # Older duck-typed avatars keep their original ownership contract.
        with avatar._buf_lock:
            if not avatar._current(generation):
                close()
                return False
            avatar._speech_seq += 1
            seq = avatar._speech_seq
            meta["_remote_speech_id"] = seq
            avatar._sent_generation = generation
            avatar._sent_buf = []
            avatar._sent_samples = 0
            avatar._sent_meta = dict(meta)
            avatar._sent_open = True
            avatar._sent_first = False
            avatar._sent_owner = None
            avatar._sent_from_tts = False
            avatar._pending_ids.add(seq)
            avatar._pending_sentences = len(avatar._pending_ids)
            avatar.speaking = True
        t = threading.Thread(target=self._run, name="cache-clip", daemon=True,
                             args=(avatar, audio, container, vgen, first, meta,
                                   generation, seq, clip.meta.fps, False,
                                   audio_only))
        t.start()
        return True

    @staticmethod
    def _still_current(avatar, generation, seq) -> bool:
        """False once interrupted or a newer sentence claimed the line."""
        if not avatar._current(generation):
            return False
        meta = getattr(avatar, "_sent_meta", None)
        if isinstance(meta, dict) and meta.get("_remote_speech_id") != seq:
            return False
        return True

    def _run(self, avatar, audio, container, vgen, first_frame, meta,
             generation, seq, src_fps=SOURCE_FPS, fifo=False,
             audio_only=False):
        if audio_only:
            self._run_audio_only(avatar, audio, meta, generation, seq, fifo)
            return
        steps = clip_steps(audio)
        out_fps = OUTPUT_FPS
        src_fps = src_fps or SOURCE_FPS
        out_total = max(1, int(round(steps * CHUNK / 16000.0 * out_fps)))
        last_frame = first_frame
        queued_out = -1
        last_src = 0                 # first_frame == source frame 0
        video_exhausted = False
        padded = np.zeros(steps * CHUNK, dtype=np.float32)
        padded[:audio.size] = audio
        try:
            for step in range(steps):
                if not avatar._current(generation) or (not fifo and not self._still_current(avatar, generation, seq)):
                    return
                out_idx = 0 if step == 0 else int(step * out_fps / 50.0)
                desired = min(out_total - 1, out_idx + CACHE_VIDEO_LEAD_FRAMES)
                while queued_out < desired:
                    queued_out += 1
                    target_src = int(queued_out * src_fps / out_fps)
                    if not video_exhausted:
                        while last_src < target_src:
                            try:
                                last_frame = next(vgen).to_ndarray(format="bgr24")
                                last_src += 1
                            except StopIteration:
                                video_exhausted = True
                                break
                            except Exception:
                                video_exhausted = True
                                break
                    if last_frame is not None:
                        if not avatar._queue_put(
                                avatar._frame_queue,
                                ("video", last_frame, None, generation), generation):
                            return
                        if queued_out == 0 and trace is not None:
                            trace.event("render_first_video",
                                        trace_id=meta.get("_trace_id"),
                                        turn_id=meta.get("_turn_id"),
                                        kind=meta.get("kind"))
                seg = padded[step * CHUNK:(step + 1) * CHUNK]
                ep = dict(meta)
                if step == 0 and steps > 1:
                    ep["status"] = "start"
                elif step == steps - 1 or steps == 1:
                    if step == 0:
                        ep["status"] = "start"
                    else:
                        ep["status"] = "end"
                pcm = (np.clip(seg, -1.0, 1.0) * 32767.0).astype(np.int16)
                if not avatar._queue_put(
                        avatar._frame_queue, ("audio", pcm, ep, generation),
                        generation):
                    return
            if steps == 1:
                # A one-frame clip still needs a consumed end event to clear
                # _pending_ids; mirrors _feed_frames' extra zero end frame.
                if not avatar._queue_put(
                        avatar._frame_queue,
                        ("audio", np.zeros(CHUNK, dtype=np.int16),
                         dict(meta, status="end"), generation), generation):
                    return
            avatar._queue_put(avatar._frame_queue,
                              ("sentence_end", None, None, generation),
                              generation)
            with avatar._buf_lock:
                if not fifo and generation == avatar._active_generation:
                    avatar._sent_open = False
                    avatar._sent_owner = None
                    avatar._sent_meta = {}
        finally:
            container.close()

    def _run_audio_only(self, avatar, audio, meta, generation, seq, fifo=False):
        """Feed PCM only; the procedural presenter supplies its own motion."""
        steps = clip_steps(audio)
        padded = np.zeros(steps * CHUNK, dtype=np.float32)
        padded[:audio.size] = audio
        for step in range(steps):
            if not avatar._current(generation) or (
                    not fifo and not self._still_current(avatar, generation, seq)):
                return
            seg = padded[step * CHUNK:(step + 1) * CHUNK]
            ep = dict(meta)
            if step == 0 and steps > 1:
                ep["status"] = "start"
            elif step == steps - 1 or steps == 1:
                if step == 0:
                    ep["status"] = "start"
                else:
                    ep["status"] = "end"
            pcm = (np.clip(seg, -1.0, 1.0) * 32767.0).astype(np.int16)
            if not avatar._queue_put(
                    avatar._frame_queue, ("audio", pcm, ep, generation),
                    generation):
                return
        if steps == 1:
            if not avatar._queue_put(
                    avatar._frame_queue,
                    ("audio", np.zeros(CHUNK, dtype=np.int16),
                     dict(meta, status="end"), generation), generation):
                return
        avatar._queue_put(avatar._frame_queue,
                          ("sentence_end", None, None, generation),
                          generation)
        with avatar._buf_lock:
            if not fifo and generation == avatar._active_generation:
                avatar._sent_open = False
                avatar._sent_owner = None
                avatar._sent_meta = {}
