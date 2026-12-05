"""Offline probe for host.diarize.SpeakerTracker.

Slices the known utterance boundaries out of the meeting fixtures, embeds each
utterance with CAM++, assigns online, and writes clustering metrics plus CPU
latency to artifacts/diarize_20261204.json.

Run with the LiveTalking venv:
    /d/agent/livetalking-demo/LiveTalking/.venv/Scripts/python.exe \
        scripts/diarize_probe.py

meeting_main.wav is synthetic edge-tts speech (three voices, seven labelled
segments); it validates the interface and clustering logic, not human speaker
recognition quality.  meeting_real_short.wav is real AISHELL-4 meeting audio
but its JSON has no speaker labels (channel is a microphone index, not an
identity), so it is reported as robustness/latency evidence only.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from host.diarize import SAMPLE_RATE, SpeakerTracker  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
REAL_LEAD_SILENCE = 20.0
REAL_GAP = 0.4


def _load_json(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _load_wav(name: str) -> tuple[np.ndarray, int]:
    data, sr = sf.read(FIXTURES / f"{name}.wav", dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    return np.ascontiguousarray(data, dtype=np.float32), int(sr)


def _main_segments(spec: dict, audio: np.ndarray, sr: int) -> list[dict]:
    segments = []
    for seg in spec["segments"]:
        start = int(round(float(seg["start"]) * sr))
        end = int(round(float(seg["end"]) * sr))
        segments.append(
            {
                "index": seg["index"],
                "speaker": seg["speaker"],
                "text": seg["text"],
                "start": float(seg["start"]),
                "end": float(seg["end"]),
                "audio": audio[start:end],
            }
        )
    return segments


def _real_segments(spec: dict, audio: np.ndarray, sr: int) -> list[dict]:
    """Rebuild boundaries used by the fixture builder: 20 s lead, 0.4 s gaps."""
    segments = []
    cursor = REAL_LEAD_SILENCE
    for i, seg in enumerate(spec["segments"]):
        duration = float(seg["samples"]) / sr
        start = int(round(cursor * sr))
        end = int(round((cursor + duration) * sr))
        segments.append(
            {
                "index": i,
                "seg": seg["seg"],
                "channel": seg.get("channel"),
                "text": seg["text"],
                "start": cursor,
                "end": cursor + duration,
                "audio": audio[start:end],
            }
        )
        cursor += duration + REAL_GAP
    return segments


def _percentiles(values: list[float]) -> dict:
    if not values:
        return {"count": 0, "mean": None, "p50": None, "p95": None, "max": None}
    arr = np.asarray(values, dtype=np.float64)
    return {
        "count": int(arr.size),
        "mean": round(float(arr.mean()), 3),
        "p50": round(float(np.percentile(arr, 50)), 3),
        "p95": round(float(np.percentile(arr, 95)), 3),
        "max": round(float(arr.max()), 3),
        "min": round(float(arr.min()), 3),
    }


def _run_tracker(tracker: SpeakerTracker, segments: list[dict]) -> list[dict]:
    records = []
    for seg in segments:
        t0 = time.perf_counter()
        emb = tracker.embed(seg["audio"])
        embed_ms = (time.perf_counter() - t0) * 1000.0
        t1 = time.perf_counter()
        sid = tracker.assign(emb) if emb is not None else None
        assign_ms = (time.perf_counter() - t1) * 1000.0
        records.append(
            {
                "index": seg["index"],
                **{k: v for k, v in seg.items() if k not in ("audio", "index")},
                "audio_sec": round(len(seg["audio"]) / SAMPLE_RATE, 3),
                "embedding_dim": int(emb.size) if emb is not None else None,
                "embed_ok": emb is not None,
                "speaker_id": int(sid) if sid is not None else None,
                "embed_ms": round(embed_ms, 3),
                "assign_ms": round(assign_ms, 3),
            }
        )
    return records


def _evaluate(records: list[dict], truth_key: str = "speaker") -> dict:
    valid = [r for r in records if r["speaker_id"] is not None]
    unknown = [r for r in records if r["speaker_id"] is None]
    result = {
        "segments": len(records),
        "scored_segments": len(valid),
        "unknown_segments": [
            {"index": r["index"], "speaker": r.get(truth_key)} for r in unknown
        ],
        "predicted_ids": sorted({r["speaker_id"] for r in valid}),
        "num_predicted_speakers": len({r["speaker_id"] for r in valid}),
    }
    if not valid:
        result.update(
            {
                "cluster_purity": None,
                "speaker_consistency": None,
                "same_speaker_recall": None,
                "merge_error_rate": None,
                "adjusted_rand_index": None,
                "per_speaker": {},
                "merge_pairs": [],
                "split_pairs": [],
                "failure_samples": [],
            }
        )
        return result

    truth = [r[truth_key] for r in valid]
    pred = [r["speaker_id"] for r in valid]
    by_truth: dict[str, Counter] = defaultdict(Counter)
    by_pred: dict[int, Counter] = defaultdict(Counter)
    for t, p in zip(truth, pred):
        by_truth[t][p] += 1
        by_pred[p][t] += 1

    # Cluster purity (weighted over predicted clusters) and speaker consistency
    # (weighted over true speakers) answer different error questions.
    cluster_purity = sum(max(c.values()) for c in by_pred.values()) / len(valid)
    speaker_consistency = sum(max(c.values()) for c in by_truth.values()) / len(valid)

    same_truth_pairs = []
    diff_truth_pairs = []
    for i in range(len(valid)):
        for j in range(i + 1, len(valid)):
            if truth[i] == truth[j]:
                same_truth_pairs.append((i, j))
            else:
                diff_truth_pairs.append((i, j))
    same_id_pairs = [(i, j) for i, j in same_truth_pairs if pred[i] == pred[j]]
    merged_pairs = [(i, j) for i, j in diff_truth_pairs if pred[i] == pred[j]]

    try:
        from sklearn.metrics import adjusted_rand_score

        ari = float(adjusted_rand_score(truth, pred))
    except Exception:
        ari = None

    per_speaker = {}
    misassigned = []
    for speaker, counts in by_truth.items():
        dominant, dominant_count = counts.most_common(1)[0]
        entries = [r for r in valid if r[truth_key] == speaker]
        per_speaker[speaker] = {
            "segments": len(entries),
            "predicted_ids": [r["speaker_id"] for r in entries],
            "distinct_ids": len({r["speaker_id"] for r in entries}),
            "dominant_id": int(dominant),
            "dominant_share": round(dominant_count / len(entries), 4),
        }
        for r in entries:
            if r["speaker_id"] != dominant:
                misassigned.append(
                    {
                        "index": r["index"],
                        "speaker": speaker,
                        "text": r.get("text"),
                        "predicted_id": r["speaker_id"],
                        "dominant_id": int(dominant),
                        "reason": "same speaker split across IDs",
                    }
                )

    merge_samples = []
    for i, j in merged_pairs:
        merge_samples.append(
            {
                "segment_a": valid[i]["index"],
                "speaker_a": truth[i],
                "text_a": valid[i].get("text"),
                "segment_b": valid[j]["index"],
                "speaker_b": truth[j],
                "text_b": valid[j].get("text"),
                "predicted_id": pred[i],
                "reason": "different speakers merged into one ID",
            }
        )

    result.update(
        {
            "cluster_purity": round(cluster_purity, 4),
            "speaker_consistency": round(speaker_consistency, 4),
            "same_speaker_recall": round(len(same_id_pairs) / len(same_truth_pairs), 4)
            if same_truth_pairs
            else None,
            "merge_error_rate": round(len(merged_pairs) / len(diff_truth_pairs), 4)
            if diff_truth_pairs
            else None,
            "adjusted_rand_index": round(ari, 4) if ari is not None else None,
            "pair_counts": {
                "same_truth_pairs": len(same_truth_pairs),
                "same_truth_pairs_same_id": len(same_id_pairs),
                "diff_truth_pairs": len(diff_truth_pairs),
                "diff_truth_pairs_same_id": len(merged_pairs),
            },
            "per_speaker": per_speaker,
            "merge_pairs": [
                {
                    "segment_a": valid[i]["index"],
                    "speaker_a": truth[i],
                    "segment_b": valid[j]["index"],
                    "speaker_b": truth[j],
                    "predicted_id": pred[i],
                }
                for i, j in merged_pairs
            ],
            "split_pairs": [
                {
                    "segment_a": valid[i]["index"],
                    "segment_b": valid[j]["index"],
                    "speaker": truth[i],
                    "id_a": pred[i],
                    "id_b": pred[j],
                }
                for i, j in same_truth_pairs
                if pred[i] != pred[j]
            ],
            "failure_samples": misassigned + merge_samples,
        }
    )
    return result


def _latency(
    records: list[dict],
    cold_embed_ms: float | None,
    *,
    device: str,
    cold_note: str,
) -> dict:
    embed = [r["embed_ms"] for r in records if r["embed_ok"]]
    assign = [r["assign_ms"] for r in records if r["embed_ok"]]
    audio = [r["audio_sec"] for r in records if r["embed_ok"]]
    return {
        "device": device,
        "cold_embed_ms_incl_model_load": round(cold_embed_ms, 3)
        if cold_embed_ms is not None
        else None,
        "cold_embed_note": cold_note,
        "embed_ms": _percentiles(embed),
        "assign_ms": _percentiles(assign),
        "audio_sec_total": round(float(sum(audio)), 3),
        "embed_ms_total": round(float(sum(embed)), 3),
        "embed_rtf": round(float(sum(embed) / (1000.0 * sum(audio))), 4)
        if sum(audio)
        else None,
    }


def _model_snapshot(tracker: SpeakerTracker) -> dict:
    status = tracker.status()
    return {
        "model": status["model"],
        "model_path": status["model_path"],
        "backend": status["backend"],
        "device": status["device"],
        "available": status["available"],
        "production_usable": status["production_usable"],
        "model_error": status["model_error"],
        "threshold": status["threshold"],
        "merge_threshold": status["merge_threshold"],
        "max_speakers": status["max_speakers"],
        "max_history_chunks": status["max_history_chunks"],
    }


def _real_summary(records: list[dict]) -> dict:
    """No speaker labels: report id cardinality and per-channel distribution."""
    ids = [r["speaker_id"] for r in records if r["speaker_id"] is not None]
    by_channel: dict[str, dict] = {}
    for r in records:
        channel = str(r.get("channel"))
        entry = by_channel.setdefault(
            channel, {"segments": 0, "ids": Counter(), "unknown": 0}
        )
        entry["segments"] += 1
        if r["speaker_id"] is None:
            entry["unknown"] += 1
        else:
            entry["ids"][r["speaker_id"]] += 1
    for entry in by_channel.values():
        entry["ids"] = dict(sorted(entry["ids"].items()))
    return {
        "measurement_only": True,
        "reason": "no ground-truth speaker labels; channel is a microphone index",
        "scored_segments": len(ids),
        "unknown_segments": len(records) - len(ids),
        "num_predicted_speakers": len(set(ids)),
        "predicted_ids": sorted(set(ids)),
        "ids_by_channel": by_channel,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--out",
        default=str(ROOT / "artifacts" / "diarize_20261204.json"),
        help="output JSON path",
    )
    ap.add_argument(
        "--fallback",
        choices=("off", "mfcc"),
        default="off",
        help="MFCC fallback is interface validation only, never production",
    )
    ap.add_argument(
        "--no-download",
        action="store_true",
        help="do not attempt a ModelScope download when the model is not cached",
    )
    args = ap.parse_args()

    main_spec = _load_json("meeting_main")
    main_audio, main_sr = _load_wav("meeting_main")
    if main_sr != SAMPLE_RATE:
        raise SystemExit(f"meeting_main.wav must be 16 kHz, got {main_sr}")
    main_segments = _main_segments(main_spec, main_audio, main_sr)

    real_spec = _load_json("meeting_real_short")
    real_audio, real_sr = _load_wav("meeting_real_short")
    if real_sr != SAMPLE_RATE:
        raise SystemExit(f"meeting_real_short.wav must be 16 kHz, got {real_sr}")
    real_segments = _real_segments(real_spec, real_audio, real_sr)

    tracker = SpeakerTracker(
        auto_download=not args.no_download,
        fallback=None if args.fallback == "off" else args.fallback,
    )
    # Warm up outside the measured segments; this also triggers lazy load/download.
    warmup_audio = main_segments[0]["audio"][: int(1.5 * SAMPLE_RATE)]
    t0 = time.perf_counter()
    warmup_embedding = tracker.embed(warmup_audio)
    cold_embed_ms = (time.perf_counter() - t0) * 1000.0
    model_info = _model_snapshot(tracker)
    model_info["cold_embed_ms_incl_model_load"] = round(cold_embed_ms, 3)
    model_info["warmup_ok"] = warmup_embedding is not None

    if warmup_embedding is None and args.fallback == "off":
        payload = {
            "probe": "diarize",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "model": model_info,
            "model_available": False,
            "error": "CAM++ model unavailable; no embeddings were produced",
            "meeting_main": {"metrics": None, "records": []},
            "meeting_real_short": {"metrics": None, "records": []},
        }
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print("MODEL UNAVAILABLE:", model_info["model_error"])
        print(f"wrote {out}")
        return 2

    main_records = _run_tracker(tracker, main_segments)
    main_metrics = _evaluate(main_records)
    main_status = tracker.status()

    real_tracker = SpeakerTracker(
        auto_download=not args.no_download,
        fallback=None if args.fallback == "off" else args.fallback,
    )
    t1 = time.perf_counter()
    real_warmup = real_tracker.embed(real_segments[0]["audio"][: int(1.5 * SAMPLE_RATE)])
    real_cold_ms = (time.perf_counter() - t1) * 1000.0
    real_records = _run_tracker(real_tracker, real_segments)
    real_summary = _real_summary(real_records)

    backend = model_info["backend"]
    payload = {
        "probe": "diarize",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generated_date_local": datetime.now().strftime("%Y-%m-%d"),
        "worktree": str(ROOT),
        "branch": "feat/kunyu-diarize-r2-20261204",
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "processor": platform.processor(),
        "model_available": True,
        "interface_only": backend != "campplus",
        "notes": [
            "meeting_main is synthetic edge-tts speech with 3 voices / 7 labelled segments; "
            "it validates the interface and online clustering, not human speaker accuracy.",
            "meeting_real_short is real AISHELL-4 meeting audio but has no speaker labels; "
            "channel is a microphone index, so it is measurement-only.",
            "Metric convention: ids are assigned online in segment order, so the numeric id "
            "does not correspond to any participant identity.",
        ],
        "model": model_info,
        "meeting_main": {
            "fixture": str(FIXTURES / "meeting_main.wav"),
            "note": main_spec.get("note"),
            "metrics": main_metrics,
            "latency": _latency(
                main_records,
                cold_embed_ms,
                device=main_status["device"],
                cold_note="first tracker in the process: includes lazy CAM++ load "
                "(and ModelScope download only if the cache was empty)",
            ),
            "records": main_records,
            "final_status": main_status,
        },
        "meeting_real_short": {
            "fixture": str(FIXTURES / "meeting_real_short.wav"),
            "note": real_spec.get("note"),
            "summary": real_summary,
            "latency": _latency(
                real_records,
                real_cold_ms,
                device=real_tracker.status()["device"],
                cold_note="second tracker in the same process; model pages and torch "
                "are already warm, so this is not a cold-process load number",
            ),
            "records": real_records,
            "final_status": real_tracker.status(),
            "warmup_ok": real_warmup is not None,
        },
    }

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    m = main_metrics
    print("model backend:", backend, "| available:", model_info["available"])
    if model_info["model_error"]:
        print("model error:", model_info["model_error"])
    print(
        "meeting_main: purity={} consistency={} recall={} merge={} ARI={} ids={}".format(
            m["cluster_purity"],
            m["speaker_consistency"],
            m["same_speaker_recall"],
            m["merge_error_rate"],
            m["adjusted_rand_index"],
            m["predicted_ids"],
        )
    )
    lat = payload["meeting_main"]["latency"]
    print(
        "latency: cold={} ms embed p50={} p95={} mean={} | assign p50={} | RTF={}".format(
            lat["cold_embed_ms_incl_model_load"],
            lat["embed_ms"]["p50"],
            lat["embed_ms"]["p95"],
            lat["embed_ms"]["mean"],
            lat["assign_ms"]["p50"],
            lat["embed_rtf"],
        )
    )
    print(
        "meeting_real_short: ids={} distinct={} unknown={}".format(
            real_summary["predicted_ids"],
            real_summary["num_predicted_speakers"],
            real_summary["unknown_segments"],
        )
    )
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
