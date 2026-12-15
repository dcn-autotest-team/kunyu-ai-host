#!/usr/bin/env python3
"""Manual live check for bilingual-caption translation (#328).

Needs the local OpenAI-compatible endpoint (default 127.0.0.1:3425). Not part of
CI. Run from repo root:

    python tests/tools/caption_translate_live.py
"""
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from host import translate, vocab  # noqa: E402

SEGMENTS = [
    "大家好，欢迎来到今天的产品发布会。",
    "鲲语是本次会议的主持人，负责开场和议程推进。",
    "接下来请项目负责人介绍本季度的交付计划。",
]
RUNS = 5


def pct(values, q):
    values = sorted(values)
    if not values:
        return 0.0
    index = min(len(values) - 1, max(0, int(round((len(values) - 1) * q))))
    return values[index]


def main():
    tmp = tempfile.TemporaryDirectory(prefix="caption-live-")
    old_dir = vocab.VOCAB_DIR
    vocab.VOCAB_DIR = Path(tmp.name)
    vocab.set_active_meeting("live-check")
    vocab.save_global([
        {"term": "鲲语", "type": "产品", "translations": {"en": "Kunyu"}},
    ])
    engine = translate.Translator(timeout=3.0)
    report = {"base_url": engine.base_url, "model": engine.model,
              "timeout_s": engine.timeout, "runs_per_segment": RUNS,
              "segments": []}
    try:
        for text in SEGMENTS:
            runs = []
            for _ in range(RUNS):
                engine.clear_cache()
                result = engine.translate(text, "en", meeting_id="live-check")
                runs.append(result)
            times = [r["elapsed_ms"] for r in runs]
            term_ok = True
            if "鲲语" in text:
                term_ok = all("Kunyu" in r["translation"] for r in runs)
            report["segments"].append({
                "text": text,
                "translations": [r["translation"] for r in runs],
                "unavailable": [r["translation_unavailable"] for r in runs],
                "terms_enforced": [r["terms_enforced"] for r in runs],
                "elapsed_ms": [round(t, 1) for t in times],
                "median_ms": round(statistics.median(times), 1),
                "p90_ms": round(pct(times, 0.9), 1),
                "term_text_contains_locked_rendering": term_ok,
            })
            print("segment: %s | median %.1f ms p90 %.1f ms | term_ok=%s"
                  % (text, statistics.median(times), pct(times, 0.9), term_ok),
                  file=sys.stderr)

        # Cache hit: no clear between the two calls.
        engine.clear_cache()
        warm = engine.translate(SEGMENTS[1], "en", meeting_id="live-check")
        started = time.perf_counter()
        hit = engine.translate(SEGMENTS[1], "en", meeting_id="live-check")
        wall_ms = (time.perf_counter() - started) * 1000.0
        report["cache_hit"] = {
            "warm_ms": warm["elapsed_ms"], "cached": hit["cached"],
            "engine_elapsed_ms": hit["elapsed_ms"], "wall_ms": round(wall_ms, 2),
        }

        # Vocabulary change: same sentence must miss the old generation.
        vocab.save_global([
            {"term": "鲲语", "type": "产品", "translations": {"en": "Kunyu"}},
            {"term": "昇腾", "type": "芯片", "translations": {"en": "Ascend"}},
        ])
        after = engine.translate(SEGMENTS[1], "en", meeting_id="live-check")
        report["vocab_change"] = {
            "cached": after["cached"], "elapsed_ms": after["elapsed_ms"],
            "vocab_version": after["vocab_version"],
        }

        # Unreachable endpoint: original + flag, no exception / no 500.
        closed = translate.Translator(base_url="http://127.0.0.1:9/v1",
                                      timeout=1.0)
        unavailable = closed.translate(SEGMENTS[1], "en", meeting_id="live-check")
        report["unreachable"] = {
            "translation_unavailable": unavailable["translation_unavailable"],
            "translation": unavailable["translation"],
            "reason": unavailable["reason"],
            "original_preserved": unavailable["original"] == SEGMENTS[1],
        }

        # Invalid language is rejected before any request.
        try:
            translate.canonical_lang("xx")
            invalid = "NOT-REJECTED"
        except translate.InvalidLanguage as exc:
            invalid = str(exc)
        report["invalid_lang"] = invalid
        report["circuit"] = engine.circuit_status()
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        vocab.set_active_meeting(None)
        vocab.VOCAB_DIR = old_dir
        tmp.cleanup()


if __name__ == "__main__":
    main()
