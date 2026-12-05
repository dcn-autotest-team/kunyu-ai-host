#!/usr/bin/env python3
"""Seed the 8002 Qwen3-TTS voice library from the local FLEURS cmn_hans_cn test split.

What it does
------------
1. Reads the FLEURS parquet in batches (audio bytes are never all kept in memory).
2. Computes 3D-Speaker CAM++ (zh-cn, 16 kHz) speaker embeddings for every clip and
   agglomerates them into speaker clusters.
3. Picks one reference clip per real speaker (2 female + 2 male in this parquet),
   trimming edge silence and peak-normalising to 0.95, and writes 16 kHz mono
   PCM-16 WAVs under <data-dir>/refs/.
4. Writes <data-dir>/seeds.json (name, gender, duration, transcript, description,
   source id/path, sha256).
5. Registers the voices through POST /v1/audio/voices (multipart). Re-running uses
   the same names, and the server replaces the old sample for that name; this
   script NEVER calls DELETE and never touches zh_female_ref1 / zh_test_low.
6. Optionally synthesises one preview per voice (sequential, one call at a time,
   never more than the 2-call limit) and checks duration/HTTP status/TTFB.
7. Writes <data-dir>/preview_results.json and <data-dir>/duplicate_report.json.

Idempotency
-----------
If <data-dir>/seeds.json already exists it is reused unless --reselect is passed,
so repeated runs re-register the same four names and samples. --no-register /
--no-preview allow a selection-only dry run.

Licensing
---------
FLEURS is CC-BY-4.0 research data (Google FLEURS, https://huggingface.co/datasets/google/fleurs).
These four timbres are used only for the internal demo voice library; keep the
attribution and do not redistribute the reference WAVs as a standalone pack.

Example
-------
/root/asr-venv/bin/python -I scripts/seed_fleurs_voices.py \
  --parquet /root/fleurs/parquet-data/cmn_hans_cn/test-00000-of-00001.parquet \
  --data-dir /root/kunyu-app/data/voice-seeds
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import time
from pathlib import Path
from typing import Any

import librosa
import numpy as np
import onnxruntime as ort
import pyarrow.parquet as pq
import requests
import soundfile as sf
import torch
import torchaudio.compliance.kaldi as kaldi
from sklearn.cluster import AgglomerativeClustering
from sklearn.preprocessing import normalize

SR = 16000
TOP_DB = 30.0                 # edge-silence trim; only trims leading/trailing silence
MIN_SRC_DUR = 3.5             # candidate source clip duration window
MAX_SRC_DUR = 9.5             # allow longer sources whose edge silence trims below 7 s
MIN_REF_DUR = 4.5             # final reference duration window (task window is 3.5-7 s)
MAX_REF_DUR = 7.0
MIN_SPEECH_FRAC = 0.85        # fraction of frames above -40 dB re peak inside trimmed clip
MIN_RATE = 4.0                # chars/sec
MAX_RATE = 7.0
N_CLUSTERS = 5                # 2F + 2M + 1 short outlier in this parquet
MIN_CLUSTER_SIZE = 10
PEAK_TARGET = 0.95
PREVIEW_TEXT = "大家好，欢迎参加今天的会议，我们现在开始。"
PROTECTED = {"zh_female_ref1", "zh_test_low"}
DEFAULT_MODEL = ("/root/asr-models/speaker-embedding-models/"
                 "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx")

# Fixed labels, assigned by descending mean F0 within each gender.
LABELS = {
    "female": [("f01", "FLEURS 女声 01 · 清亮"), ("f02", "FLEURS 女声 02 · 温润")],
    "male": [("m01", "FLEURS 男声 01 · 清朗"), ("m02", "FLEURS 男声 02 · 沉稳")],
}


def norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def has_ascii_alnum(text: str) -> bool:
    return bool(re.search(r"[A-Za-z0-9]", text))


def fbank(y: np.ndarray) -> np.ndarray:
    wav = torch.from_numpy(np.ascontiguousarray(y, dtype=np.float32)).unsqueeze(0)
    fb = kaldi.fbank(
        wav, num_mel_bins=80, frame_length=25, frame_shift=10,
        sample_frequency=SR, dither=0.0, energy_floor=0.0, window_type="hamming",
    )
    return fb.numpy()


def clip_metrics(y: np.ndarray, text: str) -> dict[str, Any]:
    """Trim edge silence and return duration / speech fraction / rate / peak."""
    trimmed, _ = librosa.effects.trim(y, top_db=TOP_DB)
    trim_dur = len(trimmed) / SR
    rms = librosa.feature.rms(y=trimmed, frame_length=400, hop_length=160)[0]
    if rms.size == 0 or float(rms.max()) <= 0:
        speech_frac = 0.0
    else:
        speech_frac = float((rms > float(rms.max()) * 10 ** (-40 / 20)).mean())
    chars = len(re.sub(r"\s", "", text))
    return {
        "trim_dur": round(float(trim_dur), 4),
        "speech_frac": round(speech_frac, 4),
        "rate": round(chars / trim_dur, 3) if trim_dur > 0 else 0.0,
        "peak": round(float(np.max(np.abs(trimmed))) if len(trimmed) else 0.0, 4),
        "trimmed": trimmed,
    }


def load_corpus(parquet: str, model: str) -> tuple[list[dict[str, Any]], np.ndarray, dict[int, dict[str, Any]]]:
    """One pass: metadata + CAM++ embedding + candidate trim metrics (no bulk bytes kept)."""
    sess = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
    pf = pq.ParquetFile(parquet)
    metas: list[dict[str, Any]] = []
    embs: list[np.ndarray] = []
    metrics: dict[int, dict[str, Any]] = {}

    for batch in pf.iter_batches(
        batch_size=40,
        columns=["id", "num_samples", "gender", "path", "raw_transcription",
                 "transcription", "audio"],
    ):
        for r in batch.to_pylist():
            y, sr = sf.read(io.BytesIO(r["audio"]["bytes"]), dtype="float32")
            if y.ndim > 1:
                y = y.mean(axis=1)
            if sr != SR:
                y = librosa.resample(y, orig_sr=sr, target_sr=SR)
            text = norm_text(r.get("raw_transcription") or r.get("transcription") or "")
            dur = float(r["num_samples"]) / SR
            emb = sess.run(None, {"x": fbank(y)[None, ...]})[0].reshape(-1)
            f0 = librosa.yin(y, fmin=60, fmax=400, sr=SR, frame_length=1024, hop_length=160)
            f0v = f0[(f0 > 60) & (f0 < 400)]

            idx = len(metas)
            metas.append({
                "id": int(r["id"]),
                "gender": "male" if int(r["gender"]) == 0 else "female",
                "gender_code": int(r["gender"]),
                "duration": round(dur, 3),
                "path": r["path"],
                "audio_path": r["audio"]["path"],
                "raw_transcription": text,
                "f0_med": round(float(np.median(f0v)), 1) if len(f0v) else 0.0,
            })
            embs.append(emb.astype(np.float32))
            if MIN_SRC_DUR <= dur <= MAX_SRC_DUR and text:
                m = clip_metrics(y, text)
                m.pop("trimmed", None)
                metrics[idx] = m
        print(f"  loaded {len(metas)} clips", flush=True)

    return metas, np.vstack(embs), metrics


def cluster_speakers(embs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    e = normalize(np.asarray(embs, dtype=np.float64))
    labels = AgglomerativeClustering(
        n_clusters=N_CLUSTERS, metric="cosine", linkage="average").fit_predict(e)
    return e, labels


def pick_clip(cluster_idx: np.ndarray, e: np.ndarray, metas: list[dict[str, Any]],
              metrics: dict[int, dict[str, Any]]) -> dict[str, Any]:
    centroid = e[cluster_idx].mean(axis=0)
    centroid /= np.linalg.norm(centroid)
    scores = e[cluster_idx] @ centroid

    for min_sp in (MIN_SPEECH_FRAC, 0.75, 0.60):
        best = None
        for score, i in zip(scores, cluster_idx):
            m = metrics.get(int(i))
            if not m:
                continue
            if not (MIN_REF_DUR <= m["trim_dur"] <= MAX_REF_DUR):
                continue
            if m["speech_frac"] < min_sp or not (MIN_RATE <= m["rate"] <= MAX_RATE):
                continue
            if m["peak"] >= 0.99 or has_ascii_alnum(metas[int(i)]["raw_transcription"]):
                continue
            key = (float(score), m["trim_dur"])
            if best is None or key > best[0]:
                best = (key, int(i), m)
        if best is not None:
            _, i, m = best
            return {"index": i, "score": round(best[0][0], 4), **m}
    raise RuntimeError("no clip in cluster satisfies the reference-quality filters")


def select_voices(metas: list[dict[str, Any]], metrics: dict[int, dict[str, Any]],
                  e: np.ndarray, labels: np.ndarray) -> list[dict[str, Any]]:
    groups: dict[str, list[tuple[int, int, float]]] = {"female": [], "male": []}
    for c in sorted(set(labels.tolist())):
        idx = np.where(labels == c)[0]
        if len(idx) < MIN_CLUSTER_SIZE:
            continue
        female = sum(metas[int(i)]["gender"] == "female" for i in idx)
        gender = "female" if female >= len(idx) - female else "male"
        f0mean = float(np.mean([metas[int(i)]["f0_med"] for i in idx]))
        groups[gender].append((c, len(idx), f0mean))
    if not groups["female"] or not groups["male"]:
        raise RuntimeError("speaker clustering did not find both genders; check the parquet/model")

    selected = []
    for gender in ("female", "male"):
        # Highest-pitch cluster gets 01, next gets 02; keep the two largest clusters.
        candidates = sorted(groups[gender], key=lambda x: (x[2], x[1]), reverse=True)
        top = sorted(candidates[:2], key=lambda x: x[2], reverse=True)
        if len(top) < 2:
            raise RuntimeError(f"need 2 {gender} speaker clusters, found {len(top)}")
        for (name, desc), (c, _, f0mean) in zip(LABELS[gender], top):
            idx = np.where(labels == c)[0]
            picked = pick_clip(idx, e, metas, metrics)
            m = metas[picked["index"]]
            selected.append({
                "name": f"zh_fleurs_{name}",
                "gender": gender,
                "description": desc,
                "cluster": int(c),
                "cluster_size": int(len(idx)),
                "cluster_f0_mean": round(f0mean, 1),
                "f0_median": m["f0_med"],
                "score": picked["score"],
                "trim_dur": picked["trim_dur"],
                "speech_frac": picked["speech_frac"],
                "rate": picked["rate"],
                "audio_path": m["audio_path"],
                "source": {
                    "dataset": "google/fleurs",
                    "config": "cmn_hans_cn",
                    "split": "test",
                    "id": m["id"],
                    "path": m["path"],
                    "audio_path": m["audio_path"],
                    "original_duration": m["duration"],
                    "speaker_cluster": int(c),
                },
                "transcript": m["raw_transcription"],
            })
    return selected


def regenerate_refs(parquet: str, data_dir: Path, selected: list[dict[str, Any]]) -> None:
    """Second pass: write trimmed + peak-normalised PCM-16 reference WAVs."""
    wanted = {v["audio_path"]: v for v in selected}
    refs = data_dir / "refs"
    refs.mkdir(parents=True, exist_ok=True)
    pf = pq.ParquetFile(parquet)
    for batch in pf.iter_batches(batch_size=40, columns=["audio"]):
        for r in batch.to_pylist():
            ap = r["audio"]["path"]
            if ap not in wanted:
                continue
            y, sr = sf.read(io.BytesIO(r["audio"]["bytes"]), dtype="float32")
            if y.ndim > 1:
                y = y.mean(axis=1)
            if sr != SR:
                y = librosa.resample(y, orig_sr=sr, target_sr=SR)
            trimmed, _ = librosa.effects.trim(y, top_db=TOP_DB)
            peak = float(np.max(np.abs(trimmed))) if len(trimmed) else 0.0
            if peak <= 0:
                raise RuntimeError(f"silent reference clip: {ap}")
            out_wav = trimmed * (PEAK_TARGET / peak)
            out_wav = np.clip(out_wav, -1.0, 1.0)
            path = refs / f"{wanted[ap]['name']}.wav"
            sf.write(path, (out_wav * 32767).astype(np.int16), SR, subtype="PCM_16")
            wanted[ap]["duration"] = round(len(out_wav) / SR, 3)
            wanted[ap]["ref_wav"] = f"refs/{path.name}"
            wanted[ap]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            wanted[ap]["peak_after_norm"] = round(float(np.max(np.abs(out_wav))), 4)
            print(f"  wrote {path} ({len(out_wav) / SR:.3f}s)", flush=True)


def write_seeds(data_dir: Path, parquet: str, api_url: str, consent: str,
                selected: list[dict[str, Any]]) -> dict[str, Any]:
    seeds = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "api_url": api_url,
        "consent": consent,
        "source": {
            "dataset": "google/fleurs",
            "config": "cmn_hans_cn",
            "split": "test",
            "parquet": parquet,
            "license": "CC-BY-4.0 (research data; internal demo use)",
            "speaker_count": 4,
            "note": ("Only 4 distinct speakers exist in this parquet (2F/2M); verified with "
                     "CAM++ embeddings + F0. Names zh_fleurs_f01/f02/m01/m02."),
        },
        "selection": {
            "clusters": N_CLUSTERS, "min_ref_dur": MIN_REF_DUR, "max_ref_dur": MAX_REF_DUR,
            "min_speech_frac": MIN_SPEECH_FRAC, "min_rate": MIN_RATE, "max_rate": MAX_RATE,
            "trim_top_db": TOP_DB, "peak_target": PEAK_TARGET,
        },
        "voices": selected,
    }
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "seeds.json").write_text(
        json.dumps(seeds, ensure_ascii=False, indent=2), encoding="utf-8")
    return seeds


def get_voices(api_url: str) -> dict[str, Any]:
    r = requests.get(f"{api_url}/v1/audio/voices", timeout=15)
    r.raise_for_status()
    return r.json()


def register(api_url: str, seeds: dict[str, Any], data_dir: Path) -> list[dict[str, Any]]:
    before = {v["name"] for v in get_voices(api_url).get("uploaded_voices", [])}
    print(f"voices before: {sorted(before)}")
    out = []
    for v in seeds["voices"]:
        audio = data_dir / v["ref_wav"]
        with audio.open("rb") as fh:
            r = requests.post(
                f"{api_url}/v1/audio/voices",
                files={"audio_sample": (audio.name, fh, "audio/wav")},
                data={
                    "consent": seeds["consent"],
                    "name": v["name"],
                    "ref_text": v["transcript"],
                    "speaker_description": v["description"],
                },
                timeout=90,
            )
        ok = r.status_code == 200 and r.json().get("success") is True
        out.append({"name": v["name"], "http_status": r.status_code, "ok": ok,
                    "response": r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text[:300]})
        print(f"  registered {v['name']}: HTTP {r.status_code} ok={ok}", flush=True)
    after = {v["name"] for v in get_voices(api_url).get("uploaded_voices", [])}
    wanted = {v["name"] for v in seeds["voices"]}
    missing = sorted(wanted - after)
    protected_lost = sorted(PROTECTED - after)
    if missing or protected_lost:
        raise RuntimeError(f"verification failed: missing={missing} protected_lost={protected_lost}")
    print(f"verified list: {sorted(wanted)} present; protected {sorted(PROTECTED)} untouched")
    return out


def synth_previews(api_url: str, seeds: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    previews = data_dir / "previews"
    previews.mkdir(parents=True, exist_ok=True)
    chars = len(re.sub(r"[^\u4e00-\u9fff]", "", PREVIEW_TEXT))
    expected = max(1.5, chars / 4.5)
    results = []
    for v in seeds["voices"]:
        out = previews / f"{v['name']}.wav"
        t0 = time.perf_counter()
        ttfb = None
        status = None
        err = None
        try:
            r = requests.post(
                f"{api_url}/v1/audio/speech",
                json={"input": PREVIEW_TEXT, "voice": v["name"], "response_format": "wav",
                      "task_type": "Base", "language": "Chinese"},
                stream=True, timeout=(10, 180),
            )
            status = r.status_code
            chunks = []
            for chunk in r.iter_content(chunk_size=8192):
                if chunk:
                    if ttfb is None:
                        ttfb = time.perf_counter() - t0
                    chunks.append(chunk)
            body = b"".join(chunks)
            if status == 200:
                out.write_bytes(body)
            else:
                err = body[:500].decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            err = repr(exc)
        total = time.perf_counter() - t0
        dur = None
        sr = None
        if status == 200 and out.exists():
            try:
                info = sf.info(out)
                dur, sr = info.duration, info.samplerate
            except Exception as exc:  # noqa: BLE001
                err = f"decode failed: {exc!r}"
        reason = None
        if status != 200:
            reason = f"http {status}"
        elif dur is None:
            reason = "no audio"
        elif dur > 3 * expected:
            reason = f"too long {dur:.2f}s > 3x expected"
        elif dur < 0.3 * expected:
            reason = f"too short {dur:.2f}s < 0.3x expected"
        item = {
            "name": v["name"], "http_status": status,
            "ttfb_sec": round(ttfb, 3) if ttfb is not None else None,
            "total_sec": round(total, 3),
            "duration_sec": round(dur, 3) if dur else None,
            "sample_rate": sr, "expected_sec": round(expected, 2),
            "ok": reason is None, "reject_reason": reason, "error": err,
            "preview": f"previews/{v['name']}.wav",
        }
        results.append(item)
        print(f"  preview {v['name']}: {json.dumps(item, ensure_ascii=False)}", flush=True)
    report = {"text": PREVIEW_TEXT, "expected_sec": round(expected, 2),
              "bounds": [round(0.3 * expected, 2), round(3 * expected, 2)],
              "results": results}
    (data_dir / "preview_results.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("rejected:", [r["name"] for r in results if not r["ok"]])
    return report


def duplicate_check(api_url: str, seeds: dict[str, Any], data_dir: Path, model: str) -> dict[str, Any]:
    """CAM++ cosine + F0 on previews; >0.90 cosine is flagged as an obvious duplicate."""
    sess = ort.InferenceSession(model, providers=["CPUExecutionProvider"])

    def emb(path: Path) -> np.ndarray:
        y, sr = sf.read(path, dtype="float32")
        if y.ndim > 1:
            y = y.mean(axis=1)
        if sr != SR:
            y = librosa.resample(y, orig_sr=sr, target_sr=SR)
        e = sess.run(None, {"x": fbank(y)[None, ...]})[0].reshape(-1)
        return e / np.linalg.norm(e)

    names = [v["name"] for v in seeds["voices"]]
    ref = {n: emb(data_dir / "refs" / f"{n}.wav") for n in names}
    prev = {n: emb(data_dir / "previews" / f"{n}.wav") for n in names}
    f0 = {}
    for n in names:
        y, sr = sf.read(data_dir / "previews" / f"{n}.wav", dtype="float32")
        if y.ndim > 1:
            y = y.mean(axis=1)
        if sr != SR:
            y = librosa.resample(y, orig_sr=sr, target_sr=SR)
        v = librosa.yin(y, fmin=60, fmax=400, sr=SR, frame_length=1024, hop_length=160)
        v = v[(v > 60) & (v < 400)]
        f0[n] = round(float(np.median(v)), 1) if len(v) else 0.0

    pairs = []
    for a in names:
        for b in names:
            if a >= b:
                continue
            cosine = float(prev[a] @ prev[b])
            pairs.append({
                "a": a, "b": b, "preview_campplus_cosine": round(cosine, 4),
                "ref_campplus_cosine": round(float(ref[a] @ ref[b]), 4),
                "f0_a": f0[a], "f0_b": f0[b], "f0_diff_hz": round(abs(f0[a] - f0[b]), 1),
            })
    duplicates = [p for p in pairs if p["preview_campplus_cosine"] > 0.90]
    report = {
        "method": "3D-Speaker CAM++ zh-cn 16k cosine on previews (+ median F0)",
        "threshold_cosine": 0.90,
        "f0_hz": f0,
        "identity_ref_vs_preview": {
            n: {"cosine": round(float(ref[n] @ prev[n]), 4),
                "best_other_ref": round(max(float(ref[m] @ prev[n]) for m in names if m != n), 4)}
            for n in names
        },
        "pairs": pairs,
        "obvious_duplicates": duplicates,
        "verdict": "no obvious duplicates" if not duplicates else f"{len(duplicates)} duplicate pair(s)",
    }
    (data_dir / "duplicate_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("duplicate verdict:", report["verdict"])
    return report


def reuse_existing(parquet: str, data_dir: Path, api_url: str) -> dict[str, Any]:
    seeds = json.loads((data_dir / "seeds.json").read_text(encoding="utf-8"))
    missing = [v for v in seeds["voices"] if not (data_dir / v["ref_wav"]).exists()]
    if missing:
        print(f"recreating {len(missing)} missing reference WAV(s) from parquet")
        regenerate_refs(parquet, data_dir, seeds["voices"])
        seeds = write_seeds(data_dir, parquet, api_url, seeds["consent"], seeds["voices"])
    return seeds


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--parquet", required=True, help="FLEURS cmn_hans_cn test parquet")
    ap.add_argument("--data-dir", required=True, help="output dir for refs/seeds.json/previews")
    ap.add_argument("--api-url", default="http://127.0.0.1:8002")
    ap.add_argument("--spk-model", default=DEFAULT_MODEL, help="CAM++ ONNX speaker embedding model")
    ap.add_argument("--consent", default=None, help="default: reuse seeds.json consent or timestamp")
    ap.add_argument("--reselect", action="store_true", help="ignore existing seeds.json and reselect")
    ap.add_argument("--no-register", action="store_true", help="selection only, do not POST voices")
    ap.add_argument("--no-preview", action="store_true", help="skip preview synthesis/duplicate check")
    args = ap.parse_args()

    data_dir = Path(args.data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    if not Path(args.parquet).exists():
        raise SystemExit(f"parquet not found: {args.parquet}")
    if not Path(args.spk_model).exists():
        raise SystemExit(f"speaker model not found: {args.spk_model}")

    seeds_path = data_dir / "seeds.json"
    if seeds_path.exists() and not args.reselect:
        print(f"reusing {seeds_path} (pass --reselect to re-run speaker selection)")
        seeds = reuse_existing(args.parquet, data_dir, args.api_url)
    else:
        print("loading FLEURS corpus + CAM++ embeddings ...")
        metas, embs, metrics = load_corpus(args.parquet, args.spk_model)
        print("clustering speakers ...")
        e, labels = cluster_speakers(embs)
        selected = select_voices(metas, metrics, e, labels)
        for v in selected:
            print(f"selected {v['name']}: {v['transcript']} "
                  f"({v['trim_dur']}s, score={v['score']}, f0={v['f0_median']})")
        print("writing reference WAVs ...")
        regenerate_refs(args.parquet, data_dir, selected)
        consent = args.consent or (json.loads(seeds_path.read_text(encoding="utf-8")).get("consent")
                                   if seeds_path.exists() else None) \
            or f"consent_seed_fleurs_{int(time.time())}"
        seeds = write_seeds(data_dir, args.parquet, args.api_url, consent, selected)
        print(f"wrote {seeds_path}")

    if args.no_register:
        print("--no-register: stopping after selection")
        return
    register(args.api_url, seeds, data_dir)

    if args.no_preview:
        print("--no-preview: done")
        return
    synth_previews(args.api_url, seeds, data_dir)
    duplicate_check(args.api_url, seeds, data_dir, args.spk_model)

    print("\nlibrary now:")
    for v in get_voices(args.api_url).get("uploaded_voices", []):
        print(f"  {v['name']}: {v.get('speaker_description', '')}")


if __name__ == "__main__":
    main()
