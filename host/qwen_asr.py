"""Qwen3-ASR backend: same VAD/split as KuntaiASR, OpenAI-style HTTP inference.

The host's KuntaiASR owns utterance segmentation and the 18s overlap fix. This
class only swaps the batch transcription call to the local Qwen3-ASR vLLM
service on 8001. It is opt-in via HOST_ASR_BACKEND=qwen3 so the current
SenseVoice path remains the default.
"""
import os
import threading
import time

import requests

from host.kuntai_asr import KuntaiASR, _fix_name
from utils.logger import logger

QWEN_ASR_URL = os.getenv("HOST_QWEN_ASR_URL", "http://127.0.0.1:8001").rstrip("/")
QWEN_ASR_MODEL = os.getenv("HOST_QWEN_ASR_MODEL", "qwen3-asr")
QWEN_ASR_LANGUAGE = os.getenv("HOST_QWEN_ASR_LANGUAGE", "zh")
QWEN_ASR_TIMEOUT = float(os.getenv("HOST_QWEN_ASR_TIMEOUT", "10") or 10)


class QwenASR(KuntaiASR):
    def __init__(self, on_final, on_delta=None, on_error=None):
        super().__init__(on_final=on_final, on_delta=on_delta, on_error=on_error)
        self.name = "ASR-Qwen3"
        self.backend = "qwen3"

    def start(self):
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
        self.connected = True
        self.error = None
        self._worker = threading.Thread(target=self._run, name="qwen3-asr", daemon=True)
        self._worker.start()
        self._ready.set()
        logger.info("Qwen3 ASR connected: %s model=%s", QWEN_ASR_URL, QWEN_ASR_MODEL)

    def _transcribe(self, wav: bytes) -> str:
        started = time.perf_counter()
        resp = requests.post(
            f"{QWEN_ASR_URL}/v1/audio/transcriptions",
            files={"file": ("utterance.wav", wav, "audio/wav")},
            data={
                "model": QWEN_ASR_MODEL,
                "language": QWEN_ASR_LANGUAGE,
                "response_format": "json",
            },
            timeout=(2, QWEN_ASR_TIMEOUT),
        )
        resp.raise_for_status()
        data = resp.json()
        text = _fix_name((data.get("text") or "").strip())
        logger.info(
            "[%s] qwen3 inference %.3fs chars=%d",
            self.name, time.perf_counter() - started, len(text),
        )
        return text
