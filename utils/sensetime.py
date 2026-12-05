"""SenseTime token-plan TTS/ASR client with local encrypted-credential support.

The production key lives in fde_v2's `fde_training.db` (`ai_service_configs` id=1),
encrypted with AES-256-GCM; the master key is in fde_v2's `.env`
(`AI_CONFIG_ENCRYPTION_KEY`). This module decrypts it in-process and never logs it.

For deployments outside this workstation, set `SENSETIME_API_KEY` directly.
"""
import base64
import os
import os
import sqlite3
import subprocess
import tempfile
import threading

import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from utils.logger import logger

BASE_URL = os.getenv("SENSETIME_BASE_URL", "https://token.sensetime.com/api").rstrip("/")
MODEL_TTS = "seed-tts-2.0"
MODEL_ASR = "seed-asr-2.0"
DEFAULT_VOICE = "zh_female_lingling_uranus_bigtts"

# Voices verified on 2026-12-03 against the production token plan.
VOICES = [
    "zh_female_lingling_uranus_bigtts",
    "zh_female_xiaohe_uranus_bigtts",
    "zh_female_vv_uranus_bigtts",
    "saturn_zh_female_keainvsheng_tob",
    "saturn_zh_female_tiaopigongzhu_tob",
    "saturn_zh_male_shuanglangshaonian_tob",
]

DEFAULT_KEY_DB = os.getenv("SENSETIME_KEY_DB", "")
DEFAULT_KEY_ENV = os.getenv("SENSETIME_KEY_ENV", "")

_KEY = None
_LOCK = threading.Lock()


class SenseTimeError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _env_value(path: str, name: str):
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if line.startswith(name + "="):
                    value = line.split("=", 1)[1].strip()
                    return value.strip('"').strip("'")
    except OSError:
        return None
    return None


def _decrypt_from_db(db_path: str, env_path: str) -> str:
    if not db_path or not env_path:
        raise RuntimeError("SENSETIME_KEY_DB / SENSETIME_KEY_ENV not configured")
    master_b64 = os.getenv("AI_CONFIG_ENCRYPTION_KEY") or _env_value(env_path, "AI_CONFIG_ENCRYPTION_KEY")
    if not master_b64:
        raise RuntimeError("AI_CONFIG_ENCRYPTION_KEY not available")
    master = base64.b64decode(master_b64)
    if len(master) != 32:
        raise RuntimeError("master key is not 32 bytes")

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(ai_service_configs)")]
    row = conn.execute("SELECT * FROM ai_service_configs WHERE id=1").fetchone()
    if not row:
        raise RuntimeError("ai_service_configs id=1 not found")
    record = dict(zip(cols, row))
    nonce = base64.b64decode(record["nonce"])
    tag = base64.b64decode(record["auth_tag"])
    ciphertext = base64.b64decode(record["encrypted_key"])
    return AESGCM(master).decrypt(nonce, ciphertext + tag, None).decode("utf-8")


def get_api_key() -> str:
    """Resolve the production key without writing or logging it."""
    global _KEY
    if _KEY:
        return _KEY
    with _LOCK:
        if _KEY:
            return _KEY
        key = os.getenv("SENSETIME_API_KEY")
        if not key:
            try:
                key = _decrypt_from_db(DEFAULT_KEY_DB, DEFAULT_KEY_ENV)
                logger.info("SenseTime key loaded from encrypted fde_v2 DB")
            except Exception as e:
                logger.warning("SenseTime DB key unavailable: %s", e)
        if not key:
            key = os.getenv("SENSEAUDIO_API_KEY")
            if key:
                logger.warning("Using SENSEAUDIO_API_KEY fallback; it may be a non-production key")
        if not key:
            raise RuntimeError("SenseTime API key is not configured")
        _KEY = key
        return _KEY


def _clamp(value, low, high):
    return max(low, min(high, value))


def tts_bytes(text: str, voice: str = DEFAULT_VOICE, response_format: str = "wav",
              sample_rate: int = 16000, speed: float = 1.0, volume: float = 1.0,
              pitch: int = 0, timeout: float = 30.0):
    """Return (audio_bytes, content_type) from POST /v1/audio/speech."""
    payload = {
        "model": MODEL_TTS,
        "input": text,
        "voice": voice or DEFAULT_VOICE,
        "response_format": response_format or "wav",
        "sample_rate": int(sample_rate or 16000),
        "speed": _clamp(float(speed or 1.0), 0.5, 2.0),
        "volume": _clamp(float(volume or 1.0), 0.1, 10.0),
        "pitch": _clamp(int(pitch or 0), -12, 12),
    }
    r = requests.post(
        f"{BASE_URL}/v1/audio/speech",
        headers={"Authorization": f"Bearer {get_api_key()}"},
        json=payload,
        timeout=timeout,
    )
    if r.status_code != 200:
        raise SenseTimeError(r.status_code, r.text[:300])
    return r.content, r.headers.get("content-type", "audio/wav")


def _normalize_wav(file_bytes: bytes) -> bytes:
    """Convert any input audio to 16k mono PCM16 WAV via temp files.

    Writing WAV to a pipe leaves a non-seekable header that SenseTime ASR
    rejects; a real temp file produces a standard header (verified 2026-12-03).
    """
    in_path = out_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".input", delete=False) as fin:
            fin.write(file_bytes)
            in_path = fin.name
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as fout:
            out_path = fout.name
        proc = subprocess.run(
            ["ffmpeg", "-y", "-i", in_path, "-ar", "16000", "-ac", "1",
             "-c:a", "pcm_s16le", "-f", "wav", out_path],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20,
        )
        if proc.returncode == 0 and os.path.getsize(out_path) > 0:
            with open(out_path, "rb") as f:
                return f.read()
    except Exception:
        pass
    finally:
        for p in (in_path, out_path):
            if p:
                try:
                    os.unlink(p)
                except OSError:
                    pass
    return file_bytes


def tts_stream(text: str, voice: str = DEFAULT_VOICE, sample_rate: int = 16000,
               speed: float = 1.0, volume: float = 1.0, pitch: int = 0,
               timeout: float = 60.0):
    """Return a streaming requests response of raw PCM s16le audio."""
    payload = {
        "model": MODEL_TTS,
        "input": text,
        "voice": voice or DEFAULT_VOICE,
        "response_format": "pcm",
        "sample_rate": int(sample_rate or 16000),
        "speed": _clamp(float(speed or 1.0), 0.5, 2.0),
        "volume": _clamp(float(volume or 1.0), 0.1, 10.0),
        "pitch": _clamp(int(pitch or 0), -12, 12),
        "stream": True,
    }
    return requests.post(
        f"{BASE_URL}/v1/audio/speech",
        headers={"Authorization": f"Bearer {get_api_key()}"},
        json=payload,
        stream=True,
        timeout=timeout,
    )


def asr_bytes(file_bytes: bytes, filename: str = "audio.wav", model: str = MODEL_ASR,
              response_format: str = "json", timeout: float = 60.0):
    """Return (body_bytes, content_type) from POST /v1/audio/transcriptions.

    Do not send `language=zh`: the production gateway returns 400
    `invalid audio request` when it is present (verified 2026-12-03).
    """
    file_bytes = _normalize_wav(file_bytes)
    r = requests.post(
        f"{BASE_URL}/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {get_api_key()}"},
        data={"model": model or MODEL_ASR, "response_format": response_format or "json"},
        files={"file": (filename or "audio.wav", file_bytes, "audio/wav")},
        timeout=timeout,
    )
    if r.status_code != 200:
        raise SenseTimeError(r.status_code, r.text[:300])
    ctype = "text/plain" if (response_format or "json") == "text" else "application/json"
    return r.content, ctype
