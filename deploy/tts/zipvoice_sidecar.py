#!/usr/bin/env python3
"""ZipVoice CPU sidecar for the live TTS slow-supply fallback.

Runs one warm ZipVoice model on CPU and exposes:
  GET  /health      loaded model / prompt / threads
  POST /synthesize  {"text": "..."} -> 16 kHz mono WAV

The client (``tts/zipvoice.py``) splits lines into sentences and calls this
endpoint sentence by sentence, streaming frames into the avatar player.

Assets are expected on 150 under ``/root/dhsv/agents/zipvoice`` by default;
override every path with ``KUNYU_ZIPVOICE_*`` env vars.  Start with the
sherpa-onnx environment::

  /root/asr-venv/bin/python deploy/tts/zipvoice_sidecar.py \
      --host 127.0.0.1 --port 18920

Prompt WAV/text must be the current host voice so this fallback keeps the
same speaker.  Requires ``sherpa_onnx`` and ``ffmpeg`` on PATH.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

ASSET_DIR = os.getenv("KUNYU_ZIPVOICE_ASSET_DIR", "/root/dhsv/agents/zipvoice")
MODEL_DIR = os.getenv(
    "KUNYU_ZIPVOICE_MODEL_DIR",
    os.path.join(ASSET_DIR, "sherpa-onnx-zipvoice-distill-int8-zh-en-emilia"),
)
VOCODER = os.getenv(
    "KUNYU_ZIPVOICE_VOCODER", os.path.join(ASSET_DIR, "vocos_24khz.onnx"))
_DEFAULT_LEXICON = os.path.join(ASSET_DIR, "lexicon-ext.txt")
if not os.path.exists(_DEFAULT_LEXICON):
    _DEFAULT_LEXICON = os.path.join(ASSET_DIR, "lexicon.txt")
LEXICON = os.getenv("KUNYU_ZIPVOICE_LEXICON", _DEFAULT_LEXICON)
PROMPT_WAV = os.getenv("KUNYU_ZIPVOICE_PROMPT_WAV", "")
PROMPT_TEXT = os.getenv("KUNYU_ZIPVOICE_PROMPT_TEXT", "")
THREADS = int(os.getenv("KUNYU_ZIPVOICE_THREADS", "16") or 16)
MAX_TEXT = int(os.getenv("KUNYU_ZIPVOICE_MAX_TEXT", "4000") or 4000)
WARMUP_TEXT = os.getenv("KUNYU_ZIPVOICE_WARMUP_TEXT", "好")


def _model_file(name: str) -> str:
    int8 = os.path.join(MODEL_DIR, name.replace(".onnx", ".int8.onnx"))
    return int8 if name.endswith(".onnx") and os.path.exists(int8) else os.path.join(MODEL_DIR, name)


ENCODER = os.getenv("KUNYU_ZIPVOICE_ENCODER", _model_file("encoder.onnx"))
DECODER = os.getenv("KUNYU_ZIPVOICE_DECODER", _model_file("decoder.onnx"))

_LOCK = threading.Lock()
_TTS = None
_PROMPT_AUDIO = None
_PROMPT_SR = 0
_LOAD_ERROR = ""
_LOAD_MS = 0.0
_WARMUP_MS = 0.0


def _to_16k_wav(samples: np.ndarray, sample_rate: int) -> bytes:
    """Resample raw mono float samples to 16 kHz mono WAV via ffmpeg."""
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype("<i2")
    fd, path = tempfile.mkstemp(prefix="zipvoice-", suffix=".wav")
    os.close(fd)
    try:
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(int(sample_rate))
            wf.writeframes(pcm.tobytes())
        proc = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "wav", "-i", path,
             "-ar", "16000", "-ac", "1", "-f", "wav", "pipe:1"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if proc.returncode != 0 or len(proc.stdout) <= 44:
            raise RuntimeError(
                "ffmpeg 16k resample failed: "
                + proc.stderr.decode("utf-8", "replace")[:200])
        return proc.stdout
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _load():
    global _TTS, _PROMPT_AUDIO, _PROMPT_SR, _LOAD_ERROR, _LOAD_MS
    t0 = time.perf_counter()
    try:
        import sherpa_onnx
        config = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                zipvoice=sherpa_onnx.OfflineTtsZipvoiceModelConfig(
                    tokens=os.path.join(MODEL_DIR, "tokens.txt"),
                    encoder=ENCODER,
                    decoder=DECODER,
                    vocoder=VOCODER,
                    data_dir=os.path.join(MODEL_DIR, "espeak-ng-data"),
                    lexicon=LEXICON,
                ),
                num_threads=THREADS,
                provider="cpu",
            ),
            max_num_sentences=1,
        )
        _TTS = sherpa_onnx.OfflineTts(config)
        _LOAD_ERROR = ""
        if PROMPT_WAV and os.path.exists(PROMPT_WAV):
            import soundfile as sf
            prompt, sr = sf.read(PROMPT_WAV, dtype="float32")
            if getattr(prompt, "ndim", 1) > 1:
                prompt = prompt[:, 0]
            _PROMPT_AUDIO = np.asarray(prompt, dtype=np.float32)
            _PROMPT_SR = int(sr)
        else:
            _PROMPT_AUDIO = None
            _PROMPT_SR = 0
    except Exception as exc:  # noqa: BLE001
        _TTS = None
        _PROMPT_AUDIO = None
        _PROMPT_SR = 0
        _LOAD_ERROR = f"{type(exc).__name__}: {exc}"
    _LOAD_MS = (time.perf_counter() - t0) * 1000.0


def _ready() -> tuple[bool, str]:
    if _TTS is None:
        return False, f"model not loaded: {_LOAD_ERROR or 'unknown error'}"
    if _PROMPT_AUDIO is None or not PROMPT_WAV or not os.path.exists(PROMPT_WAV):
        return False, f"prompt wav missing: {PROMPT_WAV!r}"
    if not PROMPT_TEXT.strip():
        return False, "prompt text empty (KUNYU_ZIPVOICE_PROMPT_TEXT)"
    return True, ""


def _generate(text: str):
    return _TTS.generate(
        text, PROMPT_TEXT, _PROMPT_AUDIO, _PROMPT_SR,
        speed=1.0, num_steps=4,
    )


def _warmup() -> None:
    global _WARMUP_MS
    ok, _ = _ready()
    if not ok:
        return
    t0 = time.perf_counter()
    try:
        with _LOCK:
            _generate(WARMUP_TEXT)
    except Exception as exc:  # noqa: BLE001
        print(f"[zipvoice-sidecar] warmup failed: {exc}", flush=True)
    _WARMUP_MS = (time.perf_counter() - t0) * 1000.0


def _synthesize(text: str) -> tuple[bytes, float]:
    ok, reason = _ready()
    if not ok:
        raise RuntimeError(reason)
    t0 = time.perf_counter()
    with _LOCK:
        audio = _generate(text)
    elapsed = time.perf_counter() - t0
    if audio is None or len(audio.samples) == 0:
        raise RuntimeError("model returned empty audio")
    samples = np.asarray(audio.samples, dtype=np.float32)
    wav = _to_16k_wav(samples, int(audio.sample_rate))
    return wav, elapsed


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: D401 - compact server log
        print("[zipvoice-sidecar] " + (fmt % args), flush=True)

    def _json(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        if self.path != "/health":
            self._json(404, {"error": "not found"})
            return
        ok, reason = _ready()
        self._json(200 if ok else 503, {
            "ok": ok,
            "error": reason,
            "model_dir": MODEL_DIR,
            "prompt_wav": PROMPT_WAV,
            "threads": THREADS,
            "load_ms": round(_LOAD_MS, 1),
            "warmup_ms": round(_WARMUP_MS, 1),
        })

    def do_POST(self):  # noqa: N802
        if self.path != "/synthesize":
            self._json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0 or length > 1024 * 1024:
                raise ValueError("invalid Content-Length")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            text = str(payload.get("text") or "").strip()
            if not text:
                raise ValueError("empty text")
            if len(text) > MAX_TEXT:
                raise ValueError(f"text too long ({len(text)} > {MAX_TEXT})")
            wav, elapsed = _synthesize(text)
        except Exception as exc:  # noqa: BLE001
            self._json(503 if "not loaded" in str(exc) or "prompt" in str(exc) else 400,
                       {"error": str(exc)})
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(wav)))
        self.send_header("X-Gen-Seconds", f"{elapsed:.3f}")
        self.send_header("X-Sample-Rate", "16000")
        self.end_headers()
        self.wfile.write(wav)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ZipVoice CPU sidecar")
    ap.add_argument("--host", default=os.getenv("KUNYU_ZIPVOICE_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.getenv("KUNYU_ZIPVOICE_PORT", "18920") or 18920))
    ap.add_argument("--no-warmup", action="store_true")
    args = ap.parse_args(argv)
    print(
        f"[zipvoice-sidecar] loading model={MODEL_DIR} threads={THREADS} "
        f"prompt_wav={PROMPT_WAV!r}",
        flush=True,
    )
    _load()
    if not args.no_warmup:
        _warmup()
    print(
        f"[zipvoice-sidecar] load={_LOAD_MS:.0f}ms warmup={_WARMUP_MS:.0f}ms "
        f"listening on {args.host}:{args.port}",
        flush=True,
    )
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
