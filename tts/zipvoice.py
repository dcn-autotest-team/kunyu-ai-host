"""ZipVoice CPU sidecar fallback for the live TTS chain.

ZipVoice is an open-source Chinese/English zero-shot TTS model.  On 150 it runs
as a local sidecar (``deploy/tts/zipvoice_sidecar.py``) on CPU, using the host
voice prompt.  It is only tried after 8002 has already been judged too slow to
keep playback fed and before the cloud fallback (which changes voice and needs
operator approval).  Because ZipVoice uses the same host voice prompt, it does
not cross the voice-switch gate.

The sidecar synthesizes one sentence per HTTP request; this client splits the
line, requests sentences in order, and feeds each sentence into the avatar
player as soon as it returns.  That reproduces the measured sentence-streaming
behaviour (first sentence ~1.5 s, supply > real time) without requiring a
chunked HTTP protocol.

Configuration:
  KUNYU_TTS_ZIPVOICE_URL           e.g. http://127.0.0.1:18920; empty = off
  KUNYU_TTS_ZIPVOICE_TIMEOUT       per-sentence read timeout (default 45 s)
  KUNYU_TTS_ZIPVOICE_ALLOW_ENGLISH 1 to allow mixed Latin text (default 0;
                                   mixed text goes to the cloud fallback)
"""

from __future__ import annotations

import io
import os
import re

from .base_tts import caption_text
from utils.logger import logger

DEFAULT_TIMEOUT = 45.0
MAX_SENTENCE_CHARS = 80
MIN_SENTENCE_CHARS = 8
_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])|(?<=[，,、：:])(?!…)")


def sidecar_url() -> str:
    raw = (os.getenv("KUNYU_TTS_ZIPVOICE_URL", "") or "").strip()
    if raw.lower() in ("0", "off", "false", "no", "none"):
        return ""
    return raw.rstrip("/")


def allow_english() -> bool:
    return os.getenv("KUNYU_TTS_ZIPVOICE_ALLOW_ENGLISH", "0").strip().lower() in (
        "1", "true", "yes", "on",
    )


def can_handle(text: str) -> bool:
    if not (text or "").strip():
        return False
    return allow_english() or not re.search(r"[A-Za-z]", text)


def _split_long(piece: str, max_chars: int = MAX_SENTENCE_CHARS) -> list[str]:
    """Break a punctuation-less long sentence at a comma/space or hard limit."""
    out: list[str] = []
    rest = piece
    while len(rest) > max_chars:
        cut = -1
        for sep in ("，", ",", "、", "：", ":", " "):
            pos = rest.rfind(sep, 0, max_chars + 1)
            if pos > max_chars // 3:
                cut = pos + 1
                break
        if cut <= 0:
            cut = max_chars
        out.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        out.append(rest)
    return out


def split_sentences(text: str, *, min_chars: int = MIN_SENTENCE_CHARS,
                    max_chars: int = MAX_SENTENCE_CHARS) -> list[str]:
    """Split Chinese meeting lines into playable sentence chunks.

    Short clauses are merged with the following clause so a tiny ``大家好，``
    request does not cost a full extra generation round-trip.  Very long
    punctuation-less clauses are bounded by ``max_chars``.
    """
    raw = (text or "").strip()
    if not raw:
        return []
    pieces = [p.strip() for p in _SPLIT_RE.split(raw) if p and p.strip()]
    if not pieces:
        pieces = [raw]
    merged: list[str] = []
    for piece in pieces:
        if merged and len(merged[-1]) < min_chars:
            merged[-1] = merged[-1] + piece
        else:
            merged.append(piece)
    result: list[str] = []
    for piece in merged:
        result.extend(_split_long(piece, max_chars))
    return result


def _fetch_sentence(url: str, text: str, timeout: float):
    """Request one sentence WAV from the sidecar and return 16 kHz float32."""
    import numpy as np
    import requests
    import soundfile as sf

    resp = requests.post(
        f"{url}/synthesize",
        json={"text": text},
        timeout=(2.0, timeout),
    )
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:160]}")
    data = resp.content
    if not data:
        raise RuntimeError("empty audio response")
    samples, sr = sf.read(io.BytesIO(data), dtype="float32", always_2d=False)
    samples = np.asarray(samples, dtype=np.float32)
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    if int(sr) != 16000:
        import resampy
        samples = resampy.resample(samples, sr_orig=int(sr), sr_new=16000)
        samples = np.asarray(samples, dtype=np.float32)
    if samples.size == 0 or float(np.max(np.abs(samples))) < 1e-5:
        raise RuntimeError("silent/empty audio")
    return samples


def _event(text: str, textevent: dict, status: str) -> dict:
    ep = {"status": status, "text": caption_text(text, textevent or {})}
    ep.update(textevent or {})
    return ep


def speak(
    parent,
    msg: tuple[str, dict],
    *,
    state_ok,
    chunk: int = 320,
    sample_rate: int = 16000,
    url: str | None = None,
    timeout: float | None = None,
) -> str:
    """Try the ZipVoice sidecar and stream sentence audio into ``parent``.

    Returns:
      ``done``        all sentences were played and the end event was sent
      ``partial``     some audio was sent, then a later sentence failed
      ``interrupted`` interrupted before/while playing; nothing more to do
      ``unavailable`` no audio was sent; caller may use the cloud fallback
    """
    url = (url or sidecar_url()).strip().rstrip("/")
    if not url:
        return "unavailable"
    text, textevent = msg
    text = (text or "").strip()
    if not can_handle(text):
        return "unavailable"
    parts = split_sentences(text)
    if not parts:
        return "unavailable"
    if timeout is None:
        try:
            timeout = float(os.getenv("KUNYU_TTS_ZIPVOICE_TIMEOUT", str(DEFAULT_TIMEOUT)))
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT

    import numpy as np

    chunk = max(1, int(chunk))
    pending = np.zeros(0, dtype=np.float32)
    started = False
    sent_any = False
    start_ep = _event(text, textevent, "start")

    def emit(frame) -> None:
        nonlocal started, sent_any
        frame = np.asarray(frame, dtype=np.float32)
        if frame.shape[0] != chunk:
            frame = np.pad(frame, (0, chunk - frame.shape[0]))[:chunk]
        parent.put_audio_frame(frame, start_ep if not started else (textevent or {}))
        started = True
        sent_any = True

    def emit_end() -> None:
        parent.put_audio_frame(
            np.zeros(chunk, dtype=np.float32),
            _event(text, textevent, "end"),
        )

    for part in parts:
        if not state_ok():
            return "interrupted" if sent_any else "unavailable"
        try:
            samples = _fetch_sentence(url, part, timeout)
        except Exception as exc:  # noqa: BLE001 - fallback boundary
            logger.warning("ZipVoice fallback sentence failed: %s", exc)
            if not sent_any:
                return "unavailable"
            if state_ok():
                emit_end()
            return "partial"
        if sample_rate != 16000:
            # The sidecar standardizes at 16 kHz; BaseTTS uses 16 kHz too.
            import resampy
            samples = resampy.resample(
                samples, sr_orig=16000, sr_new=int(sample_rate))
            samples = np.asarray(samples, dtype=np.float32)
        pending = np.concatenate((pending, samples)) if pending.size else samples
        while pending.size >= chunk:
            if not state_ok():
                return "interrupted"
            emit(pending[:chunk])
            pending = pending[chunk:]
    if not sent_any:
        return "unavailable"
    if pending.size:
        if not state_ok():
            return "interrupted"
        emit(pending)
    if state_ok():
        emit_end()
        return "done"
    return "interrupted"
