"""会议主持 · ASR 服务（150 机器，SenseVoice-Small int8，CPU）
用途：把「说完一段话 → 拿到文本」的延迟做成可调用的 HTTP 接口
启动：/root/asr-venv/bin/python /root/asr-service/server.py
端口：18800（回环 only）
"""
import io
import os
import json
import time
import wave
from contextlib import asynccontextmanager

import numpy as np
import sherpa_onnx
import soundfile as sf
from fastapi import FastAPI, File, UploadFile, Query, HTTPException
from fastapi.responses import JSONResponse

MODEL = os.environ.get(
    "ASR_MODEL_DIR",
    "/root/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17",
)
# 抗噪实测：auto 在 babble 下语言判定会错，中文 10dB 时 auto 24.21% vs 强制 zh 18.38%
# 5dB 时 37.39% vs 26.37%。干净音频 auto 只优 0.37 点。故默认强制 zh。
LANG_DEFAULT = os.environ.get("ASR_LANG", "zh")

_rec = None
_rec_lang = [LANG_DEFAULT]


def _reload(lang):
    global _rec
    _rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=f"{MODEL}/model.int8.onnx", tokens=f"{MODEL}/tokens.txt",
        num_threads=4, use_itn=True, language=lang,
    )
    _rec_lang[0] = lang


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _rec
    _rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=f"{MODEL}/model.int8.onnx",
        tokens=f"{MODEL}/tokens.txt",
        num_threads=4,
        use_itn=True,
        language=LANG_DEFAULT,
    )
    yield


app = FastAPI(lifespan=lifespan)


def _decode(y: np.ndarray, sr: int):
    s = _rec.create_stream()
    s.accept_waveform(sr, y)
    _rec.decode_stream(s)
    return s.result.text


def _load_audio(raw: bytes):
    """Decode an upload or raise ValueError; both routes share this boundary."""
    if not raw:
        raise ValueError("empty audio file")
    try:
        y, sr = sf.read(io.BytesIO(raw), dtype="float32")
    except Exception:
        try:
            with wave.open(io.BytesIO(raw)) as w:
                sr = w.getframerate()
                y = (np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
                     .astype(np.float32) / 32768.0)
        except Exception as exc:  # noqa: BLE001
            raise ValueError("audio cannot be decoded") from exc
    if y.ndim > 1:
        y = y.mean(axis=1)
    if not sr or sr <= 0 or y.size == 0:
        raise ValueError("audio is empty")
    return y, sr


@app.get("/healthz")
def healthz():
    return {"ok": True, "model": "sensevoice-small-int8", "device": "cpu",
            "threads": 4, "loaded": _rec is not None, "lang": _rec_lang[0]}


@app.post("/asr")
async def asr(file: UploadFile = File(...), warm: bool = Query(False), lang: str = Query("")):
    raw = await file.read()
    try:
        y, sr = _load_audio(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    use_lang = (lang or LANG_DEFAULT).strip()
    if use_lang != _rec_lang[0]:
        _reload(use_lang)

    if warm:
        _decode(y, sr)  # 预热，不计时

    t0 = time.perf_counter()
    text = _decode(y, sr)
    infer_ms = round((time.perf_counter() - t0) * 1000, 1)
    dur = round(len(y) / sr, 3)
    return JSONResponse({
        "text": text,
        "audio_sec": dur,
        "infer_ms": infer_ms,
        "rtf": round(infer_ms / 1000 / dur, 4) if dur else None,
        "chars": len(text),
        "chars_per_sec": round(len(text) / dur, 2) if dur else None,
    })


@app.post("/asr/chunked")
async def asr_chunked(file: UploadFile = File(...), chunk_sec: float = Query(2.0)):
    """把长音频按 chunk_sec 切开逐段识别，模拟"边说边识别"的增量延迟"""
    raw = await file.read()
    try:
        y, sr = _load_audio(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not (chunk_sec > 0) or chunk_sec != chunk_sec or chunk_sec == float("inf"):
        raise HTTPException(status_code=400, detail="chunk_sec must be a positive finite number")
    total = round(len(y) / sr, 3)

    n = int(sr * chunk_sec)
    segs = []
    t_all = time.perf_counter()
    for i in range(0, len(y), n):
        seg = y[i:i + n]
        if len(seg) < int(sr * 0.2):
            continue
        t0 = time.perf_counter()
        txt = _decode(seg, sr)
        segs.append({
            "start_sec": round(i / sr, 2),
            "audio_sec": round(len(seg) / sr, 2),
            "infer_ms": round((time.perf_counter() - t0) * 1000, 1),
            "text": txt,
        })
    wall = round(time.perf_counter() - t_all, 3)
    return JSONResponse({
        "total_audio_sec": total,
        "chunk_sec": chunk_sec,
        "segments": segs,
        "wall_sec": wall,
        "realtime_factor": round(total / wall, 2) if wall else None,
        "max_seg_infer_ms": max(s["infer_ms"] for s in segs) if segs else None,
        "avg_seg_infer_ms": round(sum(s["infer_ms"] for s in segs) / len(segs), 1) if segs else None,
    })


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.environ.get("ASR_HOST", "127.0.0.1"),
                port=int(os.environ.get("ASR_PORT", "18800")), log_level="warning")
