#!/usr/bin/env python3
"""Rebuild baseline.json + summary.md from per-component JSON files.

Usage: venv/bin/python scripts/bench_report.py 20261204_full_clean
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.bench_baseline import build_summary  # noqa: E402

NAMES = ("asr", "tts", "llm", "render", "e2e")


def main() -> int:
    run = sys.argv[1] if len(sys.argv) > 1 else "20261204_full_clean"
    report = ROOT / "tests/baseline" / run
    env = json.loads((report / "env.json").read_text(encoding="utf-8"))
    results = {}
    for name in NAMES:
        path = report / f"{name}.json"
        if path.exists():
            results[name] = json.loads(path.read_text(encoding="utf-8"))
    aggregate = {"run": run, "env": env, "results": results}
    (report / "baseline.json").write_text(
        json.dumps(aggregate, ensure_ascii=False, indent=2), encoding="utf-8")
    (report / "summary.md").write_text(build_summary(env, results), encoding="utf-8")
    print(f"wrote {report/'summary.md'} and {report/'baseline.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
