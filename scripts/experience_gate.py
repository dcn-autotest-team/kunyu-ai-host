"""Check the experience fixtures, isolated behavior tests, or recorded E2E evidence."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "reference"
FIXTURES = ROOT / "tests" / "fixtures" / "experience"
DEPLOYMENT = Path("/root/kunyu-app")
SUITES = {
    "compat": (
        "tests.test_experience_event_controls.EventControlCompatibilityTest",
        "tests.test_experience_browser.BrowserCompatibilityTest",
    ),
    "target": (
        "tests.test_experience_event_controls.EventControlTargetTest",
        "tests.test_experience_browser.BrowserTargetTest",
        "tests.test_experience_admission",
    ),
    "evidence-unit": ("tests.test_experience_evidence", "tests.test_experience_audio_frames"),
}


class GateError(ValueError):
    """An input or runner problem prevented a verified result."""


def read_json(path: Path) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise GateError(f"Expected a JSON object: {path}")
    return payload


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture_report() -> dict:
    from event_host.schema import validate_pack

    manifest_path = FIXTURES / "cases.json"
    manifest = read_json(manifest_path)
    if type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
        raise GateError("cases.json must declare schema_version 1")
    cases = manifest.get("cases")
    if not isinstance(cases, list) or not cases:
        raise GateError("cases.json must declare at least one case")

    groups: dict[str, int] = {}
    ids = set()
    for case in cases:
        if not isinstance(case, dict):
            raise GateError("Each case must be an object")
        case_id = case.get("id")
        if not isinstance(case_id, str) or not re.fullmatch(r"[A-Z]+(?:-[A-Z0-9]+)*-[0-9]{2,}", case_id):
            raise GateError(f"Invalid case ID: {case_id!r}")
        if case_id in ids:
            raise GateError(f"Duplicate case ID: {case_id}")
        ids.add(case_id)
        title = case.get("title")
        steps = case.get("steps")
        golden = case.get("golden")
        suite = case.get("suite")
        baseline = case.get("baseline")
        if not isinstance(title, str) or not title.strip() or not isinstance(case.get("given"), dict):
            raise GateError(f"{case_id}: expected title and given")
        if not isinstance(steps, list) or not steps or not isinstance(golden, dict) or not golden:
            raise GateError(f"{case_id}: expected steps and assertions")
        if suite not in ("api", "browser", "visual", "live") or baseline not in ("compat", "target"):
            raise GateError(f"{case_id}: unknown suite or baseline")
        group = f"{suite}/{baseline}"
        groups[group] = groups.get(group, 0) + 1

    pack_paths = [FIXTURES / "pack-a.json", FIXTURES / "pack-b.json"]
    packs = [validate_pack(read_json(path)) for path in pack_paths]
    if len({pack["id"] for pack in packs}) != len(packs):
        raise GateError("Fixture event packs must have distinct IDs")
    if any(not pack.get("meeting_id") for pack in packs) or len({pack["meeting_id"] for pack in packs}) != len(packs):
        raise GateError("Fixture meeting IDs must be present and distinct")
    for pack in packs:
        item_ids = [item.get("id") for item in pack["agenda"]]
        if any(not isinstance(item_id, str) or not item_id.strip() for item_id in item_ids):
            raise GateError(f"{pack['id']}: every agenda item needs a stable ID")
        if len(set(item_ids)) != len(item_ids):
            raise GateError(f"{pack['id']}: agenda item IDs must be unique")

    hashes = {str(path.relative_to(FIXTURES)): digest(path) for path in sorted(FIXTURES.rglob("*")) if path.is_file()}
    return {"cases": len(cases), "groups": groups, "event_packs": [pack["id"] for pack in packs], "sha256": hashes}


def test_report(names: tuple[str, ...]) -> dict:
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromNames(names)
    if loader.errors:
        raise GateError("\n".join(loader.errors))
    planned = suite.countTestCases()
    if planned == 0:
        raise GateError("Runner selected zero tests")
    result = unittest.TextTestRunner(verbosity=2).run(suite)

    def details(rows):
        return [{"test": test.id(), "detail": detail} for test, detail in rows]

    return {
        "ok": result.wasSuccessful() and not result.skipped and not result.expectedFailures and result.testsRun == planned,
        "test_groups": list(names),
        "planned_tests": planned,
        "tests_run": result.testsRun,
        "failures": details(result.failures),
        "errors": details(result.errors),
        "skipped": details(result.skipped),
        "expected_failures": details(result.expectedFailures),
        "unexpected_successes": [test.id() for test in result.unexpectedSuccesses],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("fixtures", *SUITES, "evidence"), default="compat")
    parser.add_argument("--source-root", type=Path, default=REFERENCE if REFERENCE.is_dir() else ROOT)
    parser.add_argument("--evidence", type=Path, help="An existing structured E2E evidence JSON file")
    parser.add_argument("--profile", choices=("a", "b"), help="Which E2E cache condition to verify")
    parser.add_argument("--out", type=Path, help="Create a new JSON report at this path")
    args = parser.parse_args(argv)
    if args.suite == "evidence" and (args.evidence is None or args.profile is None):
        parser.error("--suite evidence requires --evidence and --profile")
    if args.suite != "evidence" and (args.evidence is not None or args.profile is not None):
        parser.error("--evidence and --profile belong to --suite evidence")

    source_root = args.source_root.resolve()
    if source_root.is_relative_to(DEPLOYMENT):
        parser.error("Use an isolated source/reference tree for this runner")
    sys.path[:0] = [str(ROOT), str(source_root)]
    os.environ["KUNYU_EXPERIENCE_SOURCE_ROOT"] = str(source_root)
    report: dict = {"schema_version": 1, "suite": args.suite, "source_root": str(source_root), "ok": False}
    try:
        report["fixtures"] = fixture_report()
        if args.suite == "fixtures":
            report["ok"] = True
        elif args.suite == "evidence":
            from tests.tools.experience_evidence import validate_evidence

            report["evidence_sha256"] = digest(args.evidence)
            result = validate_evidence(read_json(args.evidence), args.profile)
            report["evidence"] = result
            report["ok"] = result["ok"] is True
        else:
            report.update(test_report(SUITES[args.suite]))
    except (OSError, ValueError, ImportError) as exc:
        report["input_error"] = str(exc)

    text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.out is not None:
        try:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            with args.out.open("x", encoding="utf-8") as f:
                f.write(text)
        except OSError as exc:
            print(f"Report could not be created: {exc}", file=sys.stderr)
            return 1
    else:
        print(text, end="")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
