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
import tempfile
import unittest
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


def _collect(out: Path) -> int:
    """Capture completed unittest results; do not infer coverage from stdout."""
    rows, fuzz, corpus = {}, set(), set()
    def save():
        snapshot = {"tests": list(rows.values()), "fuzz": len(fuzz),
                    "corpus": {key: sum(k == key for k, _ in corpus) for key in CORPUS}}
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps(snapshot), encoding="utf-8")
        tmp.replace(out)

    class EvidenceResult(unittest.TextTestResult):
        def mark(self, test, status):
            rows[test.id()] = {"test": str(test), "status": status}

        def addSuccess(self, test):
            super().addSuccess(test)
            self.mark(test, "ok")

        def addSkip(self, test, reason):
            super().addSkip(test, reason)
            self.mark(test, "skipped")

        def addError(self, test, err):
            super().addError(test, err)
            self.mark(test, "ERROR")

        def addFailure(self, test, err):
            super().addFailure(test, err)
            self.mark(test, "FAIL")

        def addExpectedFailure(self, test, err):
            super().addExpectedFailure(test, err)
            self.mark(test, "expected failure")

        def addUnexpectedSuccess(self, test):
            super().addUnexpectedSuccess(test)
            self.mark(test, "unexpected success")

        def addSubTest(self, test, subtest, err):
            super().addSubTest(test, subtest, err)
            if err:
                self.mark(test, "FAIL")
                return
            if test.__class__.__module__ != "tests.test_speech_gate":
                return
            method = test.id().rsplit(".", 1)[-1]
            index = subtest.params.get("index")
            if type(index) is not int or index < 0:
                return
            if method == "test_seeded_fuzz_never_leaks":
                fuzz.add(index)
            elif method == "test_corpus_diversity_and_no_leaks":
                category = subtest.params.get("category")
                if category in CORPUS and index < len(CORPUS[category]):
                    corpus.add((category, index))

        def stopTest(self, test):
            super().stopTest(test)
            save()

    suite = unittest.defaultTestLoader.loadTestsFromNames(MODULES)
    runner = unittest.TextTestRunner(verbosity=2, resultclass=EvidenceResult)
    result = runner.run(suite)
    save()
    return 0 if result.testsRun > 0 and result.wasSuccessful() else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--timestamp", default="")
    ap.add_argument("--out-dir", default=str(OUT_DIR))
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    ts = args.timestamp or time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory() as tmp:
        evidence_file = Path(tmp) / "evidence.json"
        cmd = [sys.executable, str(Path(__file__).resolve()), "--collect-unittest", str(evidence_file)]
        try:
            proc = subprocess.run(
                cmd, cwd=ROOT, capture_output=True, text=True, timeout=120,
                env=dict(os.environ, TORCH_DEVICE_BACKEND_AUTOLOAD="0"),
            )
            rc, output = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
        except subprocess.TimeoutExpired:
            rc, output = 124, "TIMEOUT: unittest exceeded 120 seconds"
        try:
            observed = json.loads(evidence_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            observed = {}
    elapsed = round(time.perf_counter() - t0, 3)
    tests = observed.get("tests", [])
    fuzz = observed.get("fuzz", 0)
    categories = observed.get("corpus", {})
    count = sum(categories.values())
    expected = {k: len(v) for k, v in CORPUS.items()}
    complete = (bool(tests) and all(t["status"] == "ok" for t in tests)
                and bool(expected) and categories == expected and count > 0 and fuzz >= 200
                and all(any(("(" + m + ".") in t["test"] for t in tests) for m in MODULES))
    status = "PASS" if rc == 0 and complete else "FAIL"

    report = {
        "schema": "speech-gate/1",
        "timestamp": ts,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "status": status,
        "returncode": rc,
        "elapsed_s": elapsed,
        "version": git_version(),
        "host": platform.node(),
        "command": " ".join([sys.executable, str(Path(__file__).resolve()), "--collect-unittest", "<temporary-evidence>"]),
        "modules": list(MODULES),
        "tests": tests,
        "corpus_cases": count,
        "corpus_categories": categories,
        "fuzz_cases": fuzz,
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
            "seeded fuzz: randomized token combinations (completed count reported separately)",
            "plain prose unchanged (no false positives)",
            "put_msg_txt keeps original _display_text for host_log/minutes",
        ],
        "notes": [
            "No NPU/TTS/LLM services are used; safe during a live meeting.",
            "FAIL means a test failed or required execution evidence is incomplete, skipped or timed out.",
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
        f"- Completed corpus: {count} cases in {sum(n > 0 for n in categories.values())} categories; seeded fuzz: {fuzz}",
        f"- Elapsed: {elapsed}s",
        "",
        "## Intended coverage",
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
    if len(sys.argv) == 3 and sys.argv[1] == "--collect-unittest":
        raise SystemExit(_collect(Path(sys.argv[2])))
    raise SystemExit(main())
