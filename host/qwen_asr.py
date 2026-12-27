"""Qwen3-ASR backend: same VAD/split as KuntaiASR, OpenAI-style HTTP inference.

The host's KuntaiASR owns utterance segmentation and the 18s overlap fix. This
class only swaps the batch transcription call to the local Qwen3-ASR vLLM
service on 8001. It is opt-in via HOST_ASR_BACKEND=qwen3 so the current
SenseVoice path remains the default.

Experimental fallback candidate (not production):
- one segmented Qwen worker stays alive across a failed utterance;
- that exact failed WAV (including the split overlap) is retried once on local
  SenseVoice with a bounded timeout;
- the recovered final is delivered before any cross-backend promotion, so a
  Qwen failure no longer silently loses the utterance;
- shutdown is stop-safe and never joins the worker from its own callback.
Remaining gap: already queued utterances are still retired with the Qwen
worker when promotion happens; this candidate only preserves the in-flight one.
"""
import os
import threading
import time

import requests

from host import vocab
from host.kuntai_asr import ASR_URL, KuntaiASR, _fix_name, _trim_overlap
from utils.logger import logger

QWEN_ASR_URL = os.getenv("HOST_QWEN_ASR_URL", "http://127.0.0.1:8001").rstrip("/")
QWEN_ASR_MODEL = os.getenv("HOST_QWEN_ASR_MODEL", "qwen3-asr")
QWEN_ASR_LANGUAGE = os.getenv("HOST_QWEN_ASR_LANGUAGE", "zh")
QWEN_ASR_TIMEOUT = float(os.getenv("HOST_QWEN_ASR_TIMEOUT", "10") or 10)
# Candidate knob: bounded local retry of the exact failed utterance. Read at
# call time so tests and a future rollout can override without reloading.
SENSEVOICE_RETRY_TIMEOUT = 5.0


class QwenASR(KuntaiASR):
    def __init__(self, on_final, on_delta=None, on_error=None):
        super().__init__(on_final=on_final, on_delta=on_delta, on_error=on_error)
        self.name = "ASR-Qwen3"
        self.backend = "qwen3"
        # Recovery counters used by status/diagnostics. They describe what
        # actually produced the last transcript, not just the preferred backend.
        self.qwen_errors = 0
        self.sensevoice_recoveries = 0
        self.sensevoice_empty = 0
        self.sensevoice_retry_errors = 0
        self.last_transcript_backend = None
        self.last_transcript_recovered = False
        self._diag_lock = threading.Lock()

    def start(self):
        if self._closing or self._stop.is_set():
            self.connected = False
            self.error = self.error or "Qwen3 ASR closed"
            self._ready.set()
            return
        try:
            resp = requests.get(f"{QWEN_ASR_URL}/v1/models", timeout=5)
            data = resp.json()
            ok = resp.status_code == 200 and bool(data.get("data"))
        except Exception as e:
            self.error = f"Qwen3 ASR unreachable: {e}"
            ok = False
            logger.warning(self.error)
        if not ok:
            if not self.error:
                self.error = "Qwen3 ASR health check failed"
            self.connected = False
            self._ready.set()
            return
        with self._deliver_lock:
            if self._closing or self._stop.is_set():
                self.connected = False
                self.error = self.error or "Qwen3 ASR closed"
                self._ready.set()
                return
            self.connected = True
            self.error = None
            self._worker = threading.Thread(target=self._run, name="qwen3-asr", daemon=True)
            self._worker.start()
            self._ready.set()
        logger.info("Qwen3 ASR connected: %s model=%s", QWEN_ASR_URL, QWEN_ASR_MODEL)

    def _transcribe(self, wav: bytes) -> str:
        started = time.perf_counter()
        mode = vocab.hotwords_mode()
        hotwords = vocab.hotwords_param() if mode != "off" else ""
        payload = {
            "model": QWEN_ASR_MODEL,
            "language": QWEN_ASR_LANGUAGE,
            "response_format": "json",
        }
        # #417：8001 的 qwen3-asr 不消费 hotwords；prompt 模式改走 OpenAI
        # 转写字段 prompt（vLLM 映射为 stt_params.request_prompt 的 system turn）。
        if hotwords and mode == "field":
            # 只有词表非空才加字段：空词表时请求体与改动前逐字节一致。
            payload["hotwords"] = hotwords
        elif hotwords and mode == "prompt":
            payload["prompt"] = hotwords
        resp = requests.post(
            f"{QWEN_ASR_URL}/v1/audio/transcriptions",
            files={"file": ("utterance.wav", wav, "audio/wav")},
            data=payload,
            timeout=(2, QWEN_ASR_TIMEOUT),
        )
        status = getattr(resp, "status_code", 200)
        if status != 200:
            detail = ""
            try:
                detail = str(getattr(resp, "text", "") or "")[:160]
            except Exception:
                detail = ""
            suffix = f": {detail}" if detail else ""
            raise RuntimeError(f"Qwen3 HTTP {status}{suffix}")
        try:
            data = resp.json()
        except ValueError as e:
            raise RuntimeError("Qwen3 returned non-JSON") from e
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise RuntimeError("Qwen3 response missing string text")
        raw_text = data["text"].strip()
        if mode == "prompt" and hotwords and vocab.is_hotword_echo(raw_text):
            logger.warning(
                "[%s] dropped prompt-hotword echo on non-speech audio (chars=%d)",
                self.name, len(raw_text),
            )
            return ""
        text = _fix_name(raw_text)
        logger.info(
            "[%s] qwen3 inference %.3fs chars=%d",
            self.name, time.perf_counter() - started, len(text),
        )
        return text

    def _retry_sensevoice(self, wav: bytes) -> str:
        """Resubmit the exact failed WAV to local SenseVoice, bounded in time.

        Only a validated text result (including a valid empty string) is
        returned. HTTP/JSON/shape failures raise so the caller can report the
        original Qwen failure without pretending the retry worked.
        """
        # 18800 /asr 只收 file（+lang 查询参数），没有 hotwords/prompt 通道；
        # prompt/off 模式下不携带任何词表字段。
        mode = vocab.hotwords_mode()
        hotwords = vocab.hotwords_param() if mode == "field" else ""
        resp = requests.post(
            f"{ASR_URL}/asr",
            files={"file": ("utterance.wav", wav, "audio/wav")},
            # 只有词表非空才带 data：空词表时请求体与改动前一致。
            data={"hotwords": hotwords} if hotwords else None,
            timeout=(2, float(SENSEVOICE_RETRY_TIMEOUT)),
        )
        if resp.status_code != 200:
            raise RuntimeError(f"SenseVoice retry HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError as e:
            raise RuntimeError("SenseVoice retry returned non-JSON") from e
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise RuntimeError("SenseVoice retry response missing string text")
        return _fix_name(data["text"].strip())

    def _record(self, **fields):
        with self._diag_lock:
            for key, delta in fields.items():
                setattr(self, key, getattr(self, key) + delta)

    def diagnostics(self):
        with self._diag_lock:
            return {
                "preferred_backend": self.backend,
                "last_transcript_backend": self.last_transcript_backend,
                "last_transcript_recovered": self.last_transcript_recovered,
                "qwen_errors": self.qwen_errors,
                "sensevoice_recoveries": self.sensevoice_recoveries,
                "sensevoice_empty": self.sensevoice_empty,
                "sensevoice_retry_errors": self.sensevoice_retry_errors,
                "worker_alive": bool(self._worker and self._worker.is_alive()),
                "connected": self.connected,
            }

    def _run(self):
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                wav, audio_sec, overlap = item
                t0 = time.perf_counter()
                qwen_error = None
                retry_error = None
                recovered = False
                self.last_transcript_recovered = False
                try:
                    text = self._transcribe(wav)
                    self.last_transcript_backend = "qwen3"
                except Exception as e:
                    qwen_error = e
                    self._record(qwen_errors=1)
                    text = None
                    logger.warning("[%s] qwen3 request failed: %s", self.name, e)
                    try:
                        text = self._retry_sensevoice(wav)
                        if text:
                            recovered = True
                            self.last_transcript_backend = "sensevoice"
                            self._record(sensevoice_recoveries=1)
                            logger.warning(
                                "[%s] recovered in-flight utterance on SenseVoice "
                                "(audio=%.1fs)", self.name, audio_sec,
                            )
                        else:
                            self.last_transcript_backend = "sensevoice"
                            self._record(sensevoice_empty=1)
                            logger.info(
                                "[%s] SenseVoice retry returned empty audio=%.1fs",
                                self.name, audio_sec,
                            )
                    except Exception as retry_exc:
                        retry_error = retry_exc
                        self._record(sensevoice_retry_errors=1)
                        logger.warning(
                            "[%s] SenseVoice retry failed: %s", self.name, retry_exc,
                        )
                if overlap and self._last_text and text is not None:
                    # Same 18s split-overlap de-duplication as the live path.
                    text = _trim_overlap(self._last_text, text)
                self.last_transcript_recovered = bool(recovered and text)
                if text:
                    logger.info(
                        "[%s] %.3fs audio=%.1fs text=%s backend=%s recovered=%s",
                        self.name, time.perf_counter() - t0, audio_sec, text,
                        self.last_transcript_backend, self.last_transcript_recovered,
                    )
                    self._last_text = text
                    # Deliver before reporting the Qwen error so promotion
                    # cannot close this worker before the recovered final.
                    self._deliver(text)
                elif text == "":
                    logger.info("[%s] empty transcript audio=%.1fs", self.name, audio_sec)
                if qwen_error is not None:
                    message = str(qwen_error)
                    if retry_error is not None:
                        message = f"{message}; SenseVoice retry: {retry_error}"
                    self._notify_error(message)
            finally:
                self._queue.task_done()
