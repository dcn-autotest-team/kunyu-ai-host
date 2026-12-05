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
from typing import Optional

import numpy as np

try:
    from utils import trace
except Exception:  # 直接脚本导入时允许缺少包
    trace = None

try:  # imported as ``avatars.fixed_cache_player`` in the app
    from avatars.fixed_cache_store import CachedClip, ClipStore, CHUNK
except ImportError:  # direct script/test import from the avatars directory
    from fixed_cache_store import CachedClip, ClipStore, CHUNK  # type: ignore[no-redef]

CACHE_KINDS_DEFAULT = "opening,closing"


def cache_kinds() -> tuple[str, ...]:
    raw = os.getenv("HOST_FIXED_CACHE_KINDS", CACHE_KINDS_DEFAULT)
    return tuple(k.strip() for k in raw.split(",") if k.strip())


def plan_clip(steps: int, frames: int) -> list[tuple[int, Optional[int]]]:
    """Return [(audio_step, video_index|None)] for one clip.

    Video is emitted before the audio step it belongs to (2 audio steps =
    1 frame @25 fps). Missing video frames become None (hold last frame).
    """
    plan = []
    for step in range(steps):
        vid = step // 2 if step % 2 == 0 and step // 2 < frames else None
        plan.append((step, vid))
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

    # ── lookup ───────────────────────────────────────────────
    def _voice_for(self, datainfo: dict) -> str:
        """Per-message voice override must match the clip or it is a miss."""
        tts = (datainfo or {}).get("tts")
        if isinstance(tts, dict):
            ref = tts.get("ref_file")
            if ref:
                return str(ref)
        return self.voice

    def maybe_play(self, avatar, text: str, datainfo: dict) -> bool:
        kind = (datainfo or {}).get("kind")
        if not kind:
            return False
        if self.require_kind and kind not in self.kinds:
            return False
        clip = self.store.lookup(kind=kind, text=text, avatar_id=self.avatar_id,
                                 voice=self._voice_for(datainfo),
                                 tts_engine=self.tts_engine,
                                 check_video=False)
        if clip is None:
            return False
        return self.play(avatar, clip, text, kind, datainfo)

    # ── playback ─────────────────────────────────────────────
    def play(self, avatar, clip: CachedClip, text: str, kind: str,
             datainfo: Optional[dict] = None) -> bool:
        # Preload BEFORE claiming the speech id: failure => live fallback.
        container = None
        try:
            audio = clip.read_audio()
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
            container.close()
            return False

        generation = avatar._active_generation
        meta = {"text": text, "_display_text": text, "kind": kind}
        # 缓存播放也要携带会议追踪上下文，否则 cached opening/closing
        # 在 SLI 里没有首音频/首帧时间点。
        for key in ("_trace_id", "_turn_id"):
            value = (datainfo or {}).get(key)
            if value is not None:
                meta[key] = value
        with avatar._buf_lock:
            if not avatar._current(generation):
                container.close()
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
                                   generation, seq))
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
             generation, seq):
        steps = clip_steps(audio)
        last_frame = first_frame
        padded = np.zeros(steps * CHUNK, dtype=np.float32)
        padded[:audio.size] = audio
        try:
            for step in range(steps):
                if not self._still_current(avatar, generation, seq):
                    return
                if step % 2 == 0:
                    if step == 0:
                        vid = first_frame
                    else:
                        try:
                            vid = next(vgen).to_ndarray(format="bgr24")
                        except StopIteration:
                            vid = last_frame  # hold last frame, never stall audio
                        except Exception:
                            vid = last_frame
                    if vid is not None:
                        last_frame = vid
                        if not avatar._queue_put(
                                avatar._frame_queue,
                                ("video", vid, None, generation), generation):
                            return
                        if step == 0 and trace is not None:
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
                if generation == avatar._active_generation:
                    avatar._sent_open = False
                    avatar._sent_owner = None
                    avatar._sent_meta = {}
        finally:
            container.close()
