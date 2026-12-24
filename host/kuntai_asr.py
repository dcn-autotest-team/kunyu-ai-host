"""KunTai 150 ASR client: local energy VAD + HTTP /asr (sensevoice-int8).

The 150 service is batch (POST /asr with a WAV file), so this client segments
the 16 kHz PCM stream on silence and sends one utterance per request. The
public interface matches host.sensetime_asr.RealtimeASR so HostRunner can
switch backends with HOST_ASR_BACKEND.
"""
import io
import os
import queue
import re
import threading
import time
import wave

import numpy as np
import requests

from host import vocab
from utils.logger import logger
from utils.presenter_identity import KUNYU_WAKE_ALIASES, WAKE_WORD_FOLLOWERS

ASR_URL = os.getenv("HOST_ASR_URL", "http://127.0.0.1:18800").rstrip("/")
SAMPLE_RATE = 16000
FRAME_BYTES = SAMPLE_RATE * 2 // 10  # 100 ms, 3200 bytes
VAD_RMS = float(os.getenv("HOST_ASR_VAD_RMS", "0.008"))
PRE_ROLL_FRAMES = 3
SILENCE_FRAMES = 6          # 600 ms
MIN_SPEECH_FRAMES = 3       # 300 ms
MAX_SPEECH_FRAMES = 180     # 18 s
# 连续说话触发 18s 硬切时，下一段保留尾部一小段音频，避免切点丢字。
# 0 表示保持旧的硬切行为；默认 0.5s，只影响“说满 18s 仍没有 600ms 停顿”的长句。
SPLIT_OVERLAP_FRAMES = max(0, int(round(float(os.getenv("HOST_ASR_SPLIT_OVERLAP_SEC", "0.5") or 0.5) * 10)))

# Smart Turn v3.2 sentence-end check. On by default since 2026-12-21: a
# pause only ends the utterance if the model says the turn is complete.
# Set HOST_SMART_TURN=0 to fall back to the plain silence split.
# Missing onnxruntime / model fails open (is_complete -> True), so the old
# behavior is kept on hosts without the model.
# Short utterances (<2 s, e.g. “下一项/散会”) never call the detector.
SMART_TURN_MIN_SPEECH_FRAMES = 20   # >2 s
SMART_TURN_EXTRA_SILENCE_FRAMES = 12  # wait at most 1.2 s more

_SMART_TURN_OFF = ("0", "false", "no", "off", "none")


def _smart_turn_enabled() -> bool:
    value = os.getenv("HOST_SMART_TURN", "").strip().lower()
    return value not in _SMART_TURN_OFF


# SenseVoice / Qwen3-ASR frequently write the host name as a kun-yu homophone.
# Keep the transcript readable and make the brain's wake-word match deterministic.
_NAME_FIXES = KUNYU_WAKE_ALIASES
# Whole-token replacement only: never turn a longer word (e.g. 困雨伞) into the
# host name. A wake-word follower (e.g. 困雨请问) still normalizes, matching the
# follower set used by host/brain.py ADDRESS.
_NAME_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(map(re.escape, _NAME_FIXES)) + r")"
    r"(?=$|[^\w]|" + "|".join(map(re.escape, WAKE_WORD_FOLLOWERS)) + r")"
)


def _fix_name(text: str) -> str:
    if not text:
        return text
    return _NAME_RE.sub("鲲语", text)


def _norm_with_map(text: str):
    """Return (normalized chars, raw index of each normalized char)."""
    chars, indexes = [], []
    for i, ch in enumerate(text or ""):
        if ch.isalnum():
            chars.append(ch.lower())
            indexes.append(i)
    return "".join(chars), indexes


def _trim_overlap(previous: str, current: str) -> str:
    """Remove an exact text overlap at a forced split boundary.

    The ASR may transcribe the carried 0.5s audio at the start of the next
    utterance; if it exactly repeats the previous tail, trim it so the joined
    transcript does not duplicate words. Min 2 chars avoids trimming a single
    accidental character.
    """
    prev_norm, _ = _norm_with_map(previous)
    cur_norm, cur_indexes = _norm_with_map(current)
    limit = min(len(prev_norm), len(cur_norm), 20)
    for size in range(limit, 1, -1):
        if prev_norm[-size:] == cur_norm[:size]:
            raw_end = cur_indexes[size - 1] + 1
            return current[raw_end:].lstrip("，。！？、；：,.!?;: \t\r\n")
    return current


def _wav_bytes(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def _rms(frame: bytes) -> float:
    samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples * samples)))


class KuntaiASR:
    """Runs segmentation and HTTP ASR in dedicated threads; callbacks fire there."""

    def __init__(self, on_final, on_delta=None, on_error=None):
        self.name = "ASR-150"
        self.on_final = on_final
        self.on_delta = on_delta
        self.on_error = on_error
        self.connected = False
        self.error = None
        self.sent = 0
        self.dropped = 0
        self._stop = threading.Event()
        self._ready = threading.Event()
        # Candidate: stop-safe intake/delivery. A worker final requested
        # while an HTTP call is still unwinding must not reach the brain
        # after the runner stopped.
        self._closing = False
        self._deliver_lock = threading.RLock()
        self._sentinel_sent = False
        self._stop_grace = float(os.getenv("HOST_ASR_STOP_GRACE", "10") or 10)
        self._lock = threading.Lock()
        self._queue = queue.Queue()
        self._worker = None
        self._pre = []
        self._pre_limit = max(PRE_ROLL_FRAMES, SPLIT_OVERLAP_FRAMES)
        self._frames = []
        self._speech = False
        self._silence_frames = 0
        self._speech_frames = 0
        self._last_text = ""
        self._pending_overlap = False
        self._smart_turn = None
        self._smart_turn_waiting = False
        if _smart_turn_enabled():
            # Lazy inside TurnDetector: no ONNX/model load until first pause.
            from host.turn_detector import TurnDetector

            self._smart_turn = TurnDetector()

    def start(self):
        if self._closing or self._stop.is_set():
            self.connected = False
            self.error = self.error or "150 ASR closed"
            self._ready.set()
            return
        try:
            resp = requests.get(f"{ASR_URL}/healthz", timeout=5)
            data = resp.json()
            ok = resp.status_code == 200 and bool(data.get("ok"))
        except Exception as e:
            self.error = f"150 ASR unreachable: {e}"
            ok = False
            logger.warning(self.error)
        if not ok:
            if not self.error:
                self.error = "150 ASR health check failed"
            self.connected = False
            self._ready.set()
            return
        with self._deliver_lock:
            if self._closing or self._stop.is_set():
                self.connected = False
                self.error = self.error or "150 ASR closed"
                self._ready.set()
                return
            self.connected = True
            self.error = None
            self._worker = threading.Thread(target=self._run, name="kuntai-asr", daemon=True)
            self._worker.start()
            self._ready.set()
        logger.info("KunTai 150 ASR connected: %s", ASR_URL)

    def send_pcm(self, pcm: bytes):
        if not self.connected or self._closing:
            self.dropped += 1
            return
        with self._lock:
            # Re-check under the same lock close() uses: an already admitted
            # frame must not enqueue an utterance after the stop sentinel.
            if self._closing:
                self.dropped += 1
                return
            for off in range(0, len(pcm), FRAME_BYTES):
                frame = pcm[off:off + FRAME_BYTES]
                if len(frame) < FRAME_BYTES:
                    frame = frame.ljust(FRAME_BYTES, b"\x00")
                self._pre.append(frame)
                if len(self._pre) > self._pre_limit:
                    self._pre.pop(0)
                rms = _rms(frame)
                if rms >= VAD_RMS:
                    if not self._speech:
                        self._speech = True
                        self._frames = list(self._pre)
                        self._speech_frames = 1
                        self._silence_frames = 0
                        self._smart_turn_waiting = False
                    else:
                        self._frames.append(frame)
                        self._speech_frames += 1
                        self._silence_frames = 0
                        # Speech resumed while waiting for Smart Turn: keep going.
                        self._smart_turn_waiting = False
                    if self._speech_frames >= MAX_SPEECH_FRAMES:
                        # 硬切不是句末：给下一段带一点尾部音频，避免把切点
                        # 上的字（如“我们”）丢掉；正常静音 flush 不重叠。
                        self._flush_locked(overlap=True)
                elif self._speech:
                    self._frames.append(frame)
                    self._silence_frames += 1
                    if self._smart_turn_waiting:
                        if self._silence_frames >= SILENCE_FRAMES + SMART_TURN_EXTRA_SILENCE_FRAMES:
                            self._flush_locked()
                    elif self._silence_frames >= SILENCE_FRAMES:
                        if (self._smart_turn is not None
                                and self._speech_frames >= SMART_TURN_MIN_SPEECH_FRAMES):
                            self._smart_turn_waiting = self._turn_incomplete()
                        if not self._smart_turn_waiting:
                            self._flush_locked()

    def _turn_incomplete(self) -> bool:
        """Ask Smart Turn whether the utterance continues; called under _lock."""
        pcm = b"".join(self._frames)
        complete = self._smart_turn.is_complete(pcm, SAMPLE_RATE)
        prob = self._smart_turn.last_probability
        prob_text = f"{prob:.3f}" if prob is not None else "n/a"
        ms = self._smart_turn.last_inference_ms
        ms_text = f"{ms:.1f}ms" if ms is not None else "n/a"
        logger.info(
            "[%s] smart turn prob=%s (%s) -> %s; silence=%d/%d",
            self.name, prob_text, ms_text,
            "complete" if complete else "incomplete",
            self._silence_frames, SILENCE_FRAMES + SMART_TURN_EXTRA_SILENCE_FRAMES,
        )
        return not complete

    def _flush_locked(self, overlap=False):
        self._smart_turn_waiting = False
        if not self._speech:
            return
        frames = self._frames
        speech_frames = self._speech_frames
        pending_overlap = self._pending_overlap
        carry = (frames[-SPLIT_OVERLAP_FRAMES:]
                 if overlap and SPLIT_OVERLAP_FRAMES else [])
        self._pending_overlap = bool(overlap and SPLIT_OVERLAP_FRAMES)
        self._frames = []
        self._pre = list(carry)
        self._speech = False
        self._silence_frames = 0
        self._speech_frames = 0
        if speech_frames < MIN_SPEECH_FRAMES:
            logger.info("[%s] discard short noise %.2fs", self.name, speech_frames / 10.0)
            return
        pcm = b"".join(frames)
        wav = _wav_bytes(pcm)
        self.sent += 1
        self._queue.put((wav, len(pcm) / 2 / SAMPLE_RATE, pending_overlap))
        logger.info(
            "[%s] utterance queued: speech=%.1fs audio=%.1fs overlap=%.1fs",
            self.name, speech_frames / 10.0, len(pcm) / 2 / SAMPLE_RATE,
            len(carry) / 10.0,
        )

    def _transcribe(self, wav: bytes) -> str:
        # 18800 /asr 只收 file（+lang 查询参数），没有 hotwords/prompt 通道；
        # prompt/off 模式下不携带任何词表字段。
        mode = vocab.hotwords_mode()
        hotwords = vocab.hotwords_param() if mode == "field" else ""
        resp = requests.post(
            f"{ASR_URL}/asr",
            files={"file": ("utterance.wav", wav, "audio/wav")},
            # 只有词表非空才带 data：空词表时请求体与改动前一致。
            data={"hotwords": hotwords} if hotwords else None,
            timeout=(2, 10),
        )
        status = getattr(resp, "status_code", 200)
        if status != 200:
            try:
                detail = str(getattr(resp, "text", "") or "")[:160]
            except Exception:
                detail = ""
            raise RuntimeError(f"ASR HTTP {status}: {detail}")
        try:
            data = resp.json()
        except Exception as exc:
            raise RuntimeError(f"ASR invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise RuntimeError("ASR invalid payload")
        error = data.get("error")
        if error:
            raise RuntimeError(f"ASR error: {error}")
        text = data.get("text")
        if not isinstance(text, str):
            raise RuntimeError("ASR invalid payload: missing string text")
        return _fix_name(text.strip())

    def _deliver(self, text: str) -> bool:
        # No callback after stop: close() settles in-progress callbacks and
        # any later worker final is dropped instead of reaching the brain.
        with self._deliver_lock:
            if self._closing:
                logger.info("[%s] dropped final after close: %s", self.name, text[:60])
                return False
            if self.on_final:
                try:
                    self.on_final(text)
                except Exception:
                    logger.exception("[%s] on_final failed:", self.name)
            return True

    def _notify_error(self, message: str):
        self.error = message
        with self._deliver_lock:
            if self._closing:
                logger.info("[%s] suppressed error after close: %s", self.name, message)
                return
            if self.on_error:
                try:
                    self.on_error(message)
                except Exception:
                    pass

    def _run(self):
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                wav, audio_sec, overlap = item
                t0 = time.perf_counter()
                text = self._transcribe(wav)
                if overlap and self._last_text:
                    # The carried tail is transcribed again at the next split;
                    # remove the exact duplicate prefix before joining.
                    text = _trim_overlap(self._last_text, text)
                if text:
                    logger.info(
                        "[%s] %.3fs audio=%.1fs text=%s",
                        self.name, time.perf_counter() - t0, audio_sec, text,
                    )
                    self._last_text = text
                    self._deliver(text)
                else:
                    logger.info("[%s] empty transcript audio=%.1fs", self.name, audio_sec)
            except Exception as e:
                logger.warning("[%s] request failed: %s", self.name, e)
                self._notify_error(str(e))
            finally:
                self._queue.task_done()

    def finish(self):
        with self._lock:
            if self._speech:
                self._flush_locked()
        deadline = time.time() + 10
        while self._queue.unfinished_tasks and time.time() < deadline:
            time.sleep(0.1)

    def close(self):
        self._stop.set()
        # Setting _closing under the delivery lock waits out an in-progress
        # callback, so no callback can start after close() returns.
        with self._deliver_lock:
            with self._lock:
                self._closing = True
                if self._speech:
                    self._flush_locked()
            if self._worker is not None and not self._sentinel_sent:
                self._sentinel_sent = True
                self._queue.put(None)
        # Never join the worker from its own callback thread: RuntimeError
        # would otherwise leave the retired worker alive and reporting a
        # connected backend while all later PCM is dropped.
        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=self._stop_grace)
        self.connected = False
