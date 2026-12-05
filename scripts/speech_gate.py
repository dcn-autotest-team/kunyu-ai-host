#!/usr/bin/env python3
"""Adversarial speech/caption gate.

Runs the abnormal-scenario corpus (box drawing, ASCII art, tables, code fences,
Mermaid/PlantUML/SVG, HTML, LaTeX, partial markers, bidi/zero-width, emoji,
XSS-ish text, long labels, mixed prose+visual) plus the caption/TTS unit
regressions.  Writes a GATE.md/json artifact under tests/baseline/gates/.

This gate needs no NPU/TTS/LLM service, so it is safe to run during a live
meeting.  It proves that raw drawing/markup never reaches TTS or the
lower-third caption; it does not replace the performance gates.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "tests" / "baseline" / "gates"
sys.path.insert(0, str(ROOT))
try:
    from tests.speech_corpus import CORPUS
except Exception:
    CORPUS = {}
MODULES = (
    "tests.test_speech_gate",
    "tests.test_tts_markdown_clean",
    "tests.test_caption_text_js",
    "tests.test_caption_static",
)


def git_version() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
            text=True, timeout=5,
        ).stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--timestamp", default="")
    ap.add_argument("--out-dir", default=str(OUT_DIR))
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    ts = args.timestamp or time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "unittest", *MODULES, "-v"]
    t0 = time.perf_counter()
    proc = subprocess.run(
        cmd, cwd=ROOT, capture_output=True, text=True, timeout=120,
        env=dict(os.environ, TORCH_DEVICE_BACKEND_AUTOLOAD="0"),
    )
    elapsed = round(time.perf_counter() - t0, 3)
    output = proc.stdout + proc.stderr
    status = "PASS" if proc.returncode == 0 else "FAIL"
    tests = []
    for line in output.splitlines():
        if "... " in line and line.strip().endswith(("ok", "FAIL", "ERROR", "skipped")):
            name = line.split(" ... ")[0].strip()
            result = line.split(" ... ")[-1].strip()
            tests.append({"test": name, "status": result})

    report = {
        "schema": "speech-gate/1",
        "timestamp": ts,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "status": status,
        "returncode": proc.returncode,
        "elapsed_s": elapsed,
        "version": git_version(),
        "host": platform.node(),
        "command": " ".join(cmd),
        "modules": list(MODULES),
        "tests": tests,
        "corpus_cases": sum(len(v) for v in CORPUS.values()),
        "corpus_categories": {k: len(v) for k, v in CORPUS.items()},
        "fuzz_cases": 200,
        "cases": [
            "box-drawing diagrams: light/heavy/double/nested",
            "ASCII art and +---+ frames without labels",
            "vertical/arrow flows: 模块 → 模块 → 模块",
            "Markdown tables: header/data/wide/no-header",
            "code fences: python/bash/json/html/svg/mermaid/plantuml/graphviz/unclosed",
            "HTML/SVG/table/script tags",
            "LaTeX inline/block",
            "partial reveal markers: - / ## / > / ```",
            "mixed prose + diagram/table/code",
            "labels >4 or >40 chars -> fallback",
            "bidi/zero-width/emoji/control chars",
            "XSS-ish text and raw tags",
            "large ASCII art bounded output",
            "seeded fuzz: 200 random token combinations",
            "plain prose unchanged (no false positives)",
            "put_msg_txt keeps original _display_text for host_log/minutes",
        ],
        "notes": [
            "No NPU/TTS/LLM services are used; safe during a live meeting.",
            "Failure means a drawing/markup token leaked to TTS or caption.",
            "Original rich text is preserved in host_log/minutes by put_msg_txt.",
        ],
    }
    json_path = out_dir / f"{ts}.SPEECH-GATE.json"
    md_path = out_dir / f"{ts}.SPEECH-GATE.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    lines = [
        f"# Speech / Caption Gate — {ts}",
        "",
        f"- Status: **{status}**",
        f"- Generated: {report['generated_at']}",
        f"- Version: `{report['version']}`",
        f"- Modules: {len(MODULES)}; tests: {len(tests)}",
        f"- Corpus: {sum(len(v) for v in CORPUS.values())} cases in {len(CORPUS)} categories; seeded fuzz: 200",
        f"- Elapsed: {elapsed}s",
        "",
        "## Cases covered",
        "",
    ]
    lines += [f"- {x}" for x in report["cases"]]
    lines += ["", "## Corpus matrix", "", "| Category | Cases |", "|---|---:|"]
    lines += [f"| {k} | {v} |" for k, v in report.get("corpus_categories", {}).items()]
    lines += ["", "## Results", "", "| Module/test | Status |", "|---|---|"]
    lines += [f"| {t['test']} | {t['status']} |" for t in tests]
    lines += ["", "## Notes", ""] + [f"- {x}" for x in report["notes"]]
    if status != "PASS":
        lines += ["", "## Output tail", "", "```text", output[-4000:], "```"]
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    if not args.quiet:
        print(f"[speech-gate] {status} ({elapsed}s, {len(tests)} tests)")
        print(f"[speech-gate] json:   {json_path}")
        print(f"[speech-gate] report: {md_path}")
        if status != "PASS":
            print(output[-2000:])
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
