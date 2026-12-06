#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Seed the 8002 Qwen3-TTS voice library with AISHELL-4 meeting voices.

Adds eight new voices (zh_meet_f01..f04 / zh_meet_m01..m04), one per distinct
(meeting, speaker) tier: four female and four male.  The reference clips come
from the local AISHELL-4 clip set prepared for ASR evaluation
(/root/dhsv/agents/realspeech): 16 kHz mono PCM-16, cleanest array channel,
TextGrid human annotation, and clips already filtered to <=0.3 s / <=10 %
overlap with other speakers.

Processing per reference clip
-----------------------------
* verify 16 kHz, mono, PCM-16 (ffprobe/wave header);
* trim leading/trailing non-speech with an energy VAD, keeping about 0.1 s of
  margin on each side;
* light 2nd-order 80 Hz high-pass (no denoise, no spectral shaping);
* peak-normalise to 0.95 (linear gain only);
* write 16 kHz mono PCM-16 under <out-dir>/refs/<name>.wav.

Registration and verification
-----------------------------
* POST /v1/audio/voices (multipart) once per voice, sequentially.  There are no
  DELETE calls anywhere in this script.  Re-running with the same names makes
  the server replace its own previous sample for those names (documented
  server behaviour); pre-existing voices with other names are never touched.
* If synthesis of the primary clip fails the duration/HTTP/clipping gate, the
  script tries a backup clip from the *same* speaker tier (the same voice name
  is re-registered, replacing only the sample this script just uploaded).
* One preview sentence per voice is synthesised via /v1/audio/speech
  (task_type Base, language Chinese, wav), sequentially (never >2 concurrent).
* If an ASR endpoint is reachable, the preview is transcribed and a rough CER
  against the preview text is recorded.

Idempotency
-----------
<out-dir>/seeds.json is reused when present, so a repeated run re-processes and
re-registers the same source clips and consent id (including any backup chosen
by a previous run).  --reselect rebuilds the choice from the fixed table below.

Usage
-----
python3 -I scripts/seed_aishell_voices.py \
  --refs /root/dhsv/agents/realspeech/refs.json \
  --out-dir /root/kunyu-app/data/voice-seeds/aishell

Options: --no-register (build refs/seeds only), --no-preview, --skip-asr,
--only zh_meet_f01, --api-url, --asr-url, --consent, --reselect,
--include-retired (re-register voices an operator has removed on purpose).

Licensing / risk
----------------
AISHELL-4 is a public research dataset; these references are for the internal
demo voice library only.  The clips are real meeting recordings (far-field
array, room tone and occasional distant speech), so the cloned timbre keeps
some meeting colour; this is intentional for a "meeting-realistic" batch.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np
import requests
from scipy.signal import butter, sosfiltfilt

# Voices an operator removed from the production library on purpose.  A rerun
# must not silently bring them back; --include-retired overrides this.
#   zh_meet_m03: deleted from 8002 on 2026-12-05 13:45 (see deploy/profiles/README.md).
#   zh_meet_f03: deleted from 8002 on 2026-12-06 (see deploy/profiles/README.md).
#   zh_meet_f04: deleted from 8002 on 2026-12-06 (see deploy/profiles/README.md).
#   zh_meet_m02: retired 2026-12-06; the default voice moved to zh_meet_m01.
#   zh_meet_m04: deleted from 8002 on 2026-12-06 (see deploy/profiles/README.md).
RETIRED: set[str] = {"zh_meet_m03", "zh_meet_f03", "zh_meet_f04", "zh_meet_m02", "zh_meet_m04"}

SR = 16000
FRAME = 400          # 25 ms
HOP = 160            # 10 ms
TRIM_MARGIN = 0.10   # seconds kept before/after detected speech
HIGHPASS_HZ = 80.0
PEAK_TARGET = 0.95
PREVIEW_TEXT = "大家好，欢迎参加今天的会议，我们现在开始。"
EXPECTED_PREVIEW_SEC = 4.0   # 18 Chinese chars / 4.5 chars per second
MIN_PREVIEW_RATIO = 0.3
MAX_PREVIEW_RATIO = 3.0
MAX_CLIP_FRAC = 0.005        # >0.5 % samples at full scale == obvious clipping

# Fixed, deterministic selection.  Every entry is a different (meeting,
# speaker) tier; primary and backups share the same speaker tier.
SELECTION: list[dict[str, Any]] = [
    {
        "name": "zh_meet_f01", "gender": "female", "label": "f01",
        "description": "苏清和 · 清亮女声",
        "source_id": "rs23_S_004-F",
        "backups": ["rs22_S_004-F", "rs24_S_004-F"],
    },
    {
        "name": "zh_meet_f02", "gender": "female", "label": "f02",
        "description": "顾晴 · 明快女声",
        "source_id": "rs27_S_005-F",
        "backups": ["rs26_S_005-F"],
    },
    {
        "name": "zh_meet_f03", "gender": "female", "label": "f03",
        "description": "会议实录女声 03 · 沉稳",
        "source_id": "rs25_S_003-F",
        "backups": [],
    },
    {
        "name": "zh_meet_f04", "gender": "female", "label": "f04",
        "description": "会议实录女声 04 · 温润",
        "source_id": "rs14_M_005-F",
        "backups": ["rs10_M_005-F"],
    },
    {
        "name": "zh_meet_m01", "gender": "male", "label": "m01",
        "description": "周明远 · 清朗男声",
        "source_id": "rs20_S_001-M",
        "backups": ["rs18_S_001-M", "rs21_S_001-M", "rs28_S_001-M"],
    },
    {
        "name": "zh_meet_m02", "gender": "male", "label": "m02",
        "description": "会议实录男声 02 · 沉稳",
        "source_id": "rs01_L_004-M",
        "backups": ["rs02_L_004-M"],
    },
    {
        "name": "zh_meet_m03", "gender": "male", "label": "m03",
        "description": "会议实录男声 03 · 浑厚",
        "source_id": "rs07_L_006-M",
        "backups": ["rs03_L_006-M", "rs05_L_006-M"],
    },
    {
        "name": "zh_meet_m04", "gender": "male", "label": "m04",
        "description": "会议实录男声 04 · 低沉",
        "source_id": "rs13_M_002-M",
        "backups": [],
    },
]


def load_refs(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("items")
    if not isinstance(items, list) or not items:
        raise SystemExit(f"no items in {path}")
    by_id = {it["id"]: it for it in items}
    if len(by_id) != len(items):
        raise SystemExit(f"duplicate ids in {path}")
    return {"raw": data, "items": by_id}


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1:
            raise ValueError(f"{path}: expected mono, got {w.getnchannels()} channels")
        if w.getframerate() != SR:
            raise ValueError(f"{path}: expected {SR} Hz, got {w.getframerate()}")
        if w.getsampwidth() != 2:
            raise ValueError(f"{path}: expected PCM-16, got {w.getsampwidth() * 8}-bit")
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return x.astype(np.float32) / 32768.0


def frame_rms(x: np.ndarray) -> np.ndarray:
    if len(x) < FRAME:
        return np.array([0.0], dtype=np.float32)
    frames = np.lib.stride_tricks.sliding_window_view(x, FRAME)[::HOP]
    return np.sqrt((frames * frames).mean(axis=1) + 1e-12)


def trim_bounds(x: np.ndarray) -> tuple[int, int, dict[str, float]]:
    """Return (start, end) keeping TRIM_MARGIN around detected speech."""
    rms = frame_rms(x)
    noise = float(np.percentile(rms, 10))
    speech = float(np.percentile(rms, 90))
    thr = max(noise * 2.0, speech * 0.06, 0.0015)
    active = rms > thr
    if not active.any():
        raise ValueError("no speech above the VAD threshold")
    first = int(np.argmax(active))
    last = int(len(active) - 1 - np.argmax(active[::-1]))
    start = max(0, first * HOP - int(TRIM_MARGIN * SR))
    end = min(len(x), last * HOP + FRAME + int(TRIM_MARGIN * SR))
    if end - start < 2 * SR:
        raise ValueError(f"trimmed clip too short ({end - start} samples)")
    return start, end, {"frame_rms_floor": round(noise, 6),
                        "frame_rms_speech": round(speech, 6),
                        "vad_threshold": round(thr, 6)}


def silence_around(x: np.ndarray) -> tuple[float, float, float]:
    """Measured head/tail non-speech and SNR-ish level of a processed clip."""
    rms = frame_rms(x)
    noise = float(np.percentile(rms, 10))
    speech = float(np.percentile(rms, 90))
    thr = max(noise * 2.0, speech * 0.06, 0.0015)
    active = rms > thr
    if not active.any():
        return 0.0, 0.0, 0.0
    first = int(np.argmax(active))
    last = int(len(active) - 1 - np.argmax(active[::-1]))
    head = first * HOP / SR
    tail = max(0.0, len(x) - (last * HOP + FRAME)) / SR
    snr = 20.0 * np.log10(max(speech, 1e-9) / max(noise, 1e-9))
    return round(head, 3), round(tail, 3), round(float(snr), 2)


def process_clip(src: Path, dst: Path) -> dict[str, Any]:
    x = read_wav(src)
    start, end, vad = trim_bounds(x)
    y = x[start:end].copy()
    sos = butter(2, HIGHPASS_HZ, btype="highpass", fs=SR, output="sos")
    y = sosfiltfilt(sos, y).astype(np.float32)
    peak = float(np.max(np.abs(y)))
    if peak <= 0:
        raise ValueError("silent clip after processing")
    y *= PEAK_TARGET / peak
    y = np.clip(y, -1.0, 1.0)
    pcm = np.rint(y * 32767.0).astype(np.int16)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dst), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    head, tail, snr = silence_around(y)
    return {
        "duration": round(len(y) / SR, 4),
        "source_duration": round(len(x) / SR, 4),
        "trimmed_in_sec": round(start / SR, 4),
        "trimmed_out_sec": round((len(x) - end) / SR, 4),
        "peak_after_norm": round(float(np.max(np.abs(pcm)) / 32768.0), 5),
        "rms_after": round(float(np.sqrt(np.mean(y * y))), 5),
        "snr_db_estimate": snr,
        "head_silence_sec": head,
        "tail_silence_sec": tail,
        "sha256": hashlib.sha256(dst.read_bytes()).hexdigest(),
        **vad,
    }


def get_voices(api_url: str) -> dict[str, Any]:
    r = requests.get(f"{api_url}/v1/audio/voices", timeout=20)
    r.raise_for_status()
    return r.json()


def register(api_url: str, name: str, wav: Path, ref_text: str,
             description: str, consent: str) -> dict[str, Any]:
    with wav.open("rb") as fh:
        r = requests.post(
            f"{api_url}/v1/audio/voices",
            files={"audio_sample": (wav.name, fh, "audio/wav")},
            data={"consent": consent, "name": name,
                  "ref_text": ref_text, "speaker_description": description},
            timeout=120,
        )
    try:
        body = r.json()
    except Exception:
        body = {"raw": r.text[:500]}
    ok = r.status_code == 200 and body.get("success") is True
    if not ok:
        err = body.get("message") or body.get("detail") or body
        raise RuntimeError(f"voice registration failed HTTP {r.status_code}: {err}")
    return {"http_status": r.status_code, "ok": ok,
            "created_at": body.get("voice", {}).get("created_at"),
            "response_name": body.get("voice", {}).get("name")}


def wav_info_bytes(body: bytes) -> tuple[float, int, int, float, float]:
    with wave.open(io.BytesIO(body), "rb") as w:
        n, sr, ch, sw = w.getnframes(), w.getframerate(), w.getnchannels(), w.getsampwidth()
        pcm = np.frombuffer(w.readframes(n), dtype=np.int16)
    if sw != 2:
        raise ValueError(f"preview is {sw * 8}-bit, expected PCM-16")
    dur = n / sr
    clip_frac = float(np.mean(np.abs(pcm) > 32440)) if pcm.size else 0.0
    peak = float(np.max(np.abs(pcm))) / 32768.0 if pcm.size else 0.0
    return dur, sr, ch, clip_frac, peak


def synth_preview(api_url: str, name: str, out: Path, text: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    ttfb = None
    err = None
    status = None
    body = b""
    try:
        r = requests.post(
            f"{api_url}/v1/audio/speech",
            json={"input": text, "voice": name, "response_format": "wav",
                  "task_type": "Base", "language": "Chinese"},
            stream=True, timeout=(15, 240),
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
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(body)
        else:
            err = body[:500].decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        err = repr(exc)
    total = time.perf_counter() - t0
    dur = sr = ch = clip_frac = peak = None
    if status == 200 and body:
        try:
            dur, sr, ch, clip_frac, peak = wav_info_bytes(body)
        except Exception as exc:  # noqa: BLE001
            err = f"decode failed: {exc!r}"
    reason = None
    if status != 200:
        reason = f"http {status}"
    elif dur is None:
        reason = "no audio"
    elif ch != 1:
        reason = f"not mono ({ch} channels)"
    elif dur > MAX_PREVIEW_RATIO * EXPECTED_PREVIEW_SEC:
        reason = f"too long {dur:.2f}s (> {MAX_PREVIEW_RATIO}x expected)"
    elif dur < MIN_PREVIEW_RATIO * EXPECTED_PREVIEW_SEC:
        reason = f"too short {dur:.2f}s (< {MIN_PREVIEW_RATIO}x expected)"
    elif clip_frac is not None and clip_frac > MAX_CLIP_FRAC:
        reason = f"clipping {clip_frac * 100:.2f}% of samples"
    return {
        "http_status": status, "ttfb_sec": round(ttfb, 3) if ttfb else None,
        "total_sec": round(total, 3), "duration_sec": round(dur, 3) if dur else None,
        "sample_rate": sr, "channels": ch, "peak": round(peak, 4) if peak else None,
        "clipped_frac_pct": round(clip_frac * 100, 4) if clip_frac is not None else None,
        "expected_sec": EXPECTED_PREVIEW_SEC,
        "bounds_sec": [MIN_PREVIEW_RATIO * EXPECTED_PREVIEW_SEC,
                       MAX_PREVIEW_RATIO * EXPECTED_PREVIEW_SEC],
        "ok": reason is None, "reject_reason": reason, "error": err,
        "preview": str(out),
    }


def norm_text(s: str) -> str:
    return re.sub(r"[^\u4e00-\u9fff]", "", s or "")


def char_cer(ref: str, hyp: str) -> float:
    a, b = norm_text(hyp), norm_text(ref)
    if not b:
        return 0.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        prev = cur
    return 100.0 * prev[-1] / len(b)


def asr_check(asr_url: str, wav: Path, ref_text: str) -> dict[str, Any]:
    try:
        with wav.open("rb") as fh:
            r = requests.post(asr_url, files={"file": (wav.name, fh, "audio/wav")},
                              timeout=120)
        r.raise_for_status()
        j = r.json()
        hyp = j.get("text", "")
        return {
            "url": asr_url, "text": hyp,
            "cer_pct": round(char_cer(ref_text, hyp), 2),
            "chars_per_sec": j.get("chars_per_sec"),
            "infer_ms": j.get("infer_ms"),
        }
    except Exception as exc:  # noqa: BLE001
        return {"url": asr_url, "error": repr(exc)}


def build_seeds(args: argparse.Namespace, refs: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    seeds_path = out_dir / "seeds.json"
    previous = None
    if seeds_path.exists() and not args.reselect:
        try:
            previous = json.loads(seeds_path.read_text(encoding="utf-8"))
        except Exception:
            previous = None
    prev_voices = {v["name"]: v for v in (previous or {}).get("voices", [])}
    consent = (args.consent
               or (previous or {}).get("consent")
               or f"consent_seed_aishell_{int(time.time())}")
    src_root = Path(args.refs).resolve().parent
    voices = []
    for spec in SELECTION:
        if args.only and spec["name"] != args.only:
            continue
        if spec["name"] in RETIRED and not args.include_retired:
            continue
        chosen = spec["source_id"]
        if spec["name"] in prev_voices:
            prev_id = prev_voices[spec["name"]].get("source_id")
            if prev_id in refs["items"]:
                chosen = prev_id
        candidates = [chosen] + [b for b in spec["backups"] if b != chosen]
        attempts: list[dict[str, Any]] = []
        last: dict[str, Any] | None = None
        accepted = False
        for sid in candidates:
            item = refs["items"].get(sid)
            if item is None:
                attempts.append({"source_id": sid, "ok": False, "error": "missing in refs.json"})
                continue
            wav = out_dir / "refs" / f"{spec['name']}.wav"
            try:
                proc = process_clip(src_root / item["wav"], wav)
            except Exception as exc:  # noqa: BLE001
                attempts.append({"source_id": sid, "ok": False, "error": repr(exc)})
                continue
            v: dict[str, Any] = {
                "name": spec["name"], "gender": spec["gender"], "label": spec["label"],
                "speaker_description": spec["description"],
                "source_id": sid, "speaker": item["speaker"], "meeting": item["meeting"],
                "source_wav": str(src_root / item["wav"]),
                "source_duration": item["dur"], "source_rms": item["rms"],
                "source_peak": item["peak"], "source_t0_sec": item["t0"],
                "ref_text": item["ref"], "ref_wav": f"refs/{spec['name']}.wav",
                **proc,
            }
            if args.no_register:
                v.update({"attempts": attempts + [{"source_id": sid, "ok": True,
                                                   "note": "no-register: not synthesised"}],
                          "status": "selected"})
                voices.append(v)
                accepted = True
                break
            try:
                v["registered"] = register(args.api_url, spec["name"], wav,
                                           item["ref"], spec["description"], consent)
                if args.no_preview:
                    v["synth"] = {"ok": True, "note": "no-preview: synthesis skipped"}
                    v.update({"attempts": attempts + [{"source_id": sid, "ok": True,
                                                       "note": "no-preview"}],
                              "status": "ok"})
                    voices.append(v)
                    accepted = True
                    break
                preview = synth_preview(args.api_url, spec["name"],
                                        out_dir / "previews" / f"{spec['name']}.wav",
                                        PREVIEW_TEXT)
                v["synth"] = preview
                if preview["ok"] and not args.skip_asr:
                    v["asr"] = asr_check(args.asr_url,
                                         out_dir / "previews" / f"{spec['name']}.wav",
                                         PREVIEW_TEXT)
                attempts.append({"source_id": sid, "ok": preview["ok"],
                                 "reject_reason": preview["reject_reason"],
                                 "error": preview["error"]})
                v["attempts"] = attempts
                last = v
                if preview["ok"]:
                    v["status"] = "ok"
                    voices.append(v)
                    accepted = True
                    break
            except Exception as exc:  # noqa: BLE001
                attempts.append({"source_id": sid, "ok": False, "error": repr(exc)})
                v["attempts"] = attempts
                v["status"] = "failed-register"
                last = v
        if not accepted:
            # All candidates failed; keep the last record marked rejected.
            # This script never DELETEs voices, so a failed upload may remain.
            if last is not None:
                last["status"] = "rejected"
                voices.append(last)
            else:
                voices.append({"name": spec["name"], "status": "rejected",
                               "attempts": attempts})
    if args.only and previous:
        have = {v["name"]: v for v in voices}
        merged = []
        for spec in SELECTION:
            if spec["name"] in have:
                merged.append(have[spec["name"]])
            elif spec["name"] in prev_voices:
                merged.append(prev_voices[spec["name"]])
        voices = merged
    seeds = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "api_url": args.api_url,
        "consent": consent,
        "source": {
            "dataset": "AISHELL-4 (real Chinese meeting recordings, 8-ch array, cleanest channel)",
            "refs_json": str(Path(args.refs).resolve()),
            "wav_root": str(src_root / "wav"),
            "license": "public research dataset; internal demo use only",
            "note": ("Clip set already filtered upstream: single-speaker TextGrid intervals, "
                     "<=0.3 s / <=10 % overlap with other speakers; far-field meeting audio."),
        },
        "retired": [] if args.include_retired else sorted(RETIRED),
        "selection": {
            "voices": 8, "female": 4, "male": 4,
            "distinct_speaker_tiers": 8, "source_duration_window_sec": [3.5, 5.5],
            "min_source_rms": 0.008,
            "trim_margin_sec": TRIM_MARGIN, "highpass_hz": HIGHPASS_HZ,
            "peak_target": PEAK_TARGET, "denoise": False,
            "preview_text": PREVIEW_TEXT, "expected_preview_sec": EXPECTED_PREVIEW_SEC,
        },
        "voices": voices,
    }
    seeds_path.write_text(json.dumps(seeds, ensure_ascii=False, indent=2), encoding="utf-8")
    return seeds


def verify_library(api_url: str, names: list[str], before: set[str]) -> dict[str, Any]:
    after_payload = get_voices(api_url)
    after = {v["name"] for v in after_payload.get("uploaded_voices", [])}
    missing = sorted(set(names) - after)
    unexpected_lost = sorted(before - after - set(names))
    if missing:
        raise RuntimeError(f"voices missing from library after registration: {missing}")
    if unexpected_lost:
        print(f"WARNING: pre-existing voices disappeared concurrently: {unexpected_lost}",
              file=sys.stderr)
    return {"before": sorted(before), "after": sorted(after),
            "missing": missing, "unexpected_lost": unexpected_lost,
            "all_voices": after_payload.get("voices", [])}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--refs", default="/root/dhsv/agents/realspeech/refs.json")
    ap.add_argument("--out-dir", default="/root/kunyu-app/data/voice-seeds/aishell")
    ap.add_argument("--api-url", default="http://127.0.0.1:8002")
    ap.add_argument("--asr-url", default="http://127.0.0.1:18800/asr")
    ap.add_argument("--consent", default=None)
    ap.add_argument("--reselect", action="store_true",
                    help="ignore existing seeds.json choices")
    ap.add_argument("--no-register", action="store_true")
    ap.add_argument("--no-preview", action="store_true")
    ap.add_argument("--skip-asr", action="store_true")
    ap.add_argument("--only", default=None, help="process a single voice name")
    ap.add_argument("--include-retired", action="store_true",
                    help="also re-register voices listed in RETIRED (they were removed on purpose)")
    args = ap.parse_args()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if not Path(args.refs).exists():
        raise SystemExit(f"refs not found: {args.refs}")
    refs = load_refs(Path(args.refs))
    try:
        before = {v["name"] for v in get_voices(args.api_url).get("uploaded_voices", [])}
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"cannot read voice library at {args.api_url}: {exc!r}")
    print(f"voices before: {sorted(before)}")

    seeds = build_seeds(args, refs, out_dir)
    names = [v["name"] for v in seeds["voices"]]
    print(f"\nprocessed {len(names)} voice(s):")
    for v in seeds["voices"]:
        print(f"  {v['name']:12s} {v.get('gender', '?'):6s} "
              f"{v.get('source_id', '?'):17s} {v.get('speaker', '?'):6s} "
              f"{v.get('duration', 0):.2f}s peak={v.get('peak_after_norm')} "
              f"snr={v.get('snr_db_estimate')}dB status={v.get('status')}")
        if v.get("ref_text"):
            print(f"               ref: {v['ref_text']}")
        if v.get("asr") and "cer_pct" in v["asr"]:
            print(f"               ASR CER {v['asr']['cer_pct']:.2f}%: {v['asr']['text']}")

    if args.no_register:
        print(f"\nwrote {out_dir / 'seeds.json'} (no-register: library untouched)")
        return

    lib = verify_library(args.api_url, names, before)
    seeds["library"] = lib
    (out_dir / "seeds.json").write_text(
        json.dumps(seeds, ensure_ascii=False, indent=2), encoding="utf-8")

    results = []
    for v in seeds["voices"]:
        s = v.get("synth") or {}
        results.append({
            "name": v["name"], "status": v.get("status"),
            "http_status": s.get("http_status"), "duration_sec": s.get("duration_sec"),
            "sample_rate": s.get("sample_rate"), "ok": s.get("ok"),
            "reject_reason": s.get("reject_reason"),
            "ttfb_sec": s.get("ttfb_sec"), "total_sec": s.get("total_sec"),
            "asr": v.get("asr"),
            "preview": s.get("preview"),
        })
    report = {"text": PREVIEW_TEXT, "expected_sec": EXPECTED_PREVIEW_SEC,
              "bounds": [MIN_PREVIEW_RATIO * EXPECTED_PREVIEW_SEC,
                         MAX_PREVIEW_RATIO * EXPECTED_PREVIEW_SEC],
              "results": results}
    (out_dir / "preview_results.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    rejected = [r["name"] for r in results if not r.get("ok")]
    print(f"\nlibrary after: {len(lib['after'])} voices; added/updated {len(names)}; "
          f"rejected {rejected or 'none'}")
    print(f"wrote {out_dir / 'seeds.json'} and {out_dir / 'preview_results.json'}")


if __name__ == "__main__":
    main()
