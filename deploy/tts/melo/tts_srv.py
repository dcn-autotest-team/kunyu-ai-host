"""独立 TTS 压测服务（18802），基于 MeloTTS（VITS int8）
- 单进程 + 线程池并行
- 文本预处理（全角标点归一化，避开 OOV 陷阱）
"""
import asyncio
import math
import os
import re
import time
import io
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import numpy as np
import sherpa_onnx
import soundfile as sf
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

TTS_DIR = "/root/tts-bench/vits-melo-tts-zh_en"
POOL = ThreadPoolExecutor(max_workers=8)
_tts = None

# 全角标点 → 逗号（实测 OOV 会让首包涨 3 倍）
_PUNCT = {ord("："): "，", ord("；"): "，", ord("—"): "，", ord("…"): "，",
          ord("、"): "，", ord("。"): "。", ord("！"): "，", ord("？"): "，"}


def norm_text(t: str) -> str:
    t = t.translate(_PUNCT)
    return re.sub(r"[，]{2,}", "，", t)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _tts
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                model=f"{TTS_DIR}/model.onnx",
                tokens=f"{TTS_DIR}/tokens.txt",
                lexicon=f"{TTS_DIR}/lexicon.txt",
            ),
            num_threads=4,
            provider="cpu",
        ),
        max_num_sentences=1,
    )
    _tts = sherpa_onnx.OfflineTts(cfg)
    _tts.generate("预热。", sid=0, speed=1.0)
    yield


app = FastAPI(lifespan=lifespan)


class TTSReq(BaseModel):
    text: str
    speed: float = 1.0
    sid: int = 0


def validate_request(text: str, speed: float) -> str:
    """Normalize text or reject; shared by /tts and /tts/wav."""
    text = norm_text(str(text or "").strip())
    if not text or not re.search(r"\w", text, re.UNICODE):
        raise ValueError("text is required")
    if not math.isfinite(float(speed)) or float(speed) <= 0:
        raise ValueError("speed must be a positive finite number")
    return text


def _synth(text: str, speed: float, sid: int):
    st = {"first": None}
    t0 = time.perf_counter()

    def cb(chunk, progress=0.0):
        if st["first"] is None:
            st["first"] = time.perf_counter() - t0
        return True

    audio = _tts.generate(text, sid=sid, speed=speed, callback=cb)
    total = time.perf_counter() - t0
    return audio, st["first"], total


@app.get("/healthz")
def healthz():
    return {"ok": True, "loaded": _tts is not None, "sr": _tts.sample_rate if _tts else None}


@app.post("/tts")
async def tts(req: TTSReq):
    try:
        text = validate_request(req.text, req.speed)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    loop = asyncio.get_running_loop()
    audio, first, total = await loop.run_in_executor(POOL, _synth, text, req.speed, req.sid)
    samples = np.array(audio.samples, dtype=np.float32)
    peak = float(np.max(np.abs(samples))) if samples.size else 1.0
    if peak > 1.0:
        samples = samples / peak
    return JSONResponse({
        "text": text,
        "sample_rate": audio.sample_rate,
        "audio_sec": round(len(samples) / audio.sample_rate, 3),
        "first_ms": round((first or 0) * 1000, 1),
        "total_ms": round(total * 1000, 1),
        "rtf": round(total / (len(samples) / audio.sample_rate), 4) if samples.size else None,
        "chars": len(text),
    })


@app.post("/tts/wav")
async def tts_wav(req: TTSReq):
    try:
        text = validate_request(req.text, req.speed)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    loop = asyncio.get_running_loop()
    audio, first, total = await loop.run_in_executor(POOL, _synth, text, req.speed, req.sid)
    samples = np.array(audio.samples, dtype=np.float32)
    peak = float(np.max(np.abs(samples))) if samples.size else 1.0
    if peak > 1.0:
        samples = samples / peak
    buf = io.BytesIO()
    sf.write(buf, samples, audio.sample_rate, format="WAV")
    return Response(content=buf.getvalue(), media_type="audio/wav")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.environ.get("TTS_HOST", "127.0.0.1"),
                port=int(os.environ.get("TTS_PORT", "18802")),
                log_level="warning")
