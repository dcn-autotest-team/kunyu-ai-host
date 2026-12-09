#!/usr/bin/env python3
"""Make the 8002 Qwen3-TTS voice library whole again after a container rebuild.

vllm-omni keeps registered speakers inside the ``prod-tts`` container
(``~/.cache/vllm-omni/speakers``).  A ``docker restart`` keeps them, a recreated
container loses every voice including the one named by ``config.yaml``.
This script is the single idempotent repair command:

  * reads the expected voices from the seed metadata under ``data/voice-seeds``;
  * registers only the voices that are **missing** (existing voices are never
    re-posted, so their cached speaker vectors stay warm);
  * skips voices an operator retired on purpose (``--include-retired`` overrides);
  * fails loudly when ``config.yaml``'s ``REF_FILE`` is not in the library.

Sources (all optional, discovered under ``--data-dir``):

  ``seeds.json``                 FLEURS batch written by seed_fleurs_voices.py
  ``aishell/seeds.json``         AISHELL-4 batch written by seed_aishell_voices.py
  ``manifests/*.json``, ``*/manifest.json``
                                 generic list (or ``{"voices": [...]}``) of
                                 ``{name, ref, ref_text, consent, description}``

Only the Python standard library is used so the script also runs from
``/root/prod/start_all.sh`` before any virtualenv exists.

Usage
-----
  python3 scripts/seed_voices_8002.py --dry-run     # show what would happen
  python3 scripts/seed_voices_8002.py               # repair + verify REF_FILE

Exit codes: 0 library complete (dry run: the plan would complete it), 1 voices
still missing / default voice missing or unrestorable, 2 cannot reach the API or
read the inputs.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

# Voices removed from the production library on purpose; see deploy/profiles/README.md.
# zh_meet_f03 is still the voice named by tests/baseline/20261205_qwen4_f03/tts.json:
# re-register it temporarily with --include-retired when running the optimization gates.
RETIRED = {"zh_female_ref1", "zh_meet_m03", "zh_meet_f03", "zh_meet_f04", "zh_meet_m02", "zh_meet_m04", "zh_test_low"}

MIME_OVERRIDES = {
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac",
    ".ogg": "audio/ogg", ".webm": "audio/webm", ".mp4": "audio/mp4", ".aac": "audio/aac",
}
LOG = "[seed-voices]"


def log(message: str) -> None:
    print(f"{LOG} {message}", flush=True)


def mime_for(path: Path) -> str:
    return MIME_OVERRIDES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def _resolve(base_dir: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (base_dir / path)


def _text(value: Any) -> str:
    return str(value or "").strip()


def collect_expected(data_dir: Path) -> dict[str, dict[str, Any]]:
    """Return ``{lowercased_name: voice}`` for every seed voice found on disk."""
    expected: dict[str, dict[str, Any]] = {}

    def add(voice: dict[str, Any]) -> None:
        name = _text(voice.get("name"))
        if not name:
            return
        voice["name"] = name
        voice.setdefault("ref_text", "")
        voice.setdefault("consent", "")
        voice.setdefault("description", "")
        expected[name.lower()] = voice

    fleurs = data_dir / "seeds.json"
    if fleurs.is_file():
        payload = json.loads(fleurs.read_text(encoding="utf-8"))
        consent = _text(payload.get("consent"))
        for voice in payload.get("voices") or []:
            if not _text(voice.get("name")):
                continue
            add({
                "name": voice["name"],
                "ref": str(_resolve(fleurs.parent, _text(voice.get("ref_wav")))),
                "ref_text": _text(voice.get("transcript")),
                "consent": consent,
                "description": _text(voice.get("description")),
                "source": str(fleurs),
            })

    aishell = data_dir / "aishell" / "seeds.json"
    if aishell.is_file():
        payload = json.loads(aishell.read_text(encoding="utf-8"))
        consent = _text(payload.get("consent"))
        for voice in payload.get("voices") or []:
            if not _text(voice.get("name")) or voice.get("status") not in (None, "ok"):
                continue
            add({
                "name": voice["name"],
                "ref": str(_resolve(aishell.parent, _text(voice.get("ref_wav")))),
                "ref_text": _text(voice.get("ref_text")),
                "consent": consent,
                "description": _text(voice.get("speaker_description")),
                "source": str(aishell),
            })

    manifests = sorted(
        {data_dir / "manifest.json"}
        | set((data_dir / "manifests").glob("*.json"))
        | set(data_dir.glob("*/manifest.json"))
    )
    for manifest in manifests:
        # ``data/voice-seeds/manifest.json`` is an optional generic slot; only
        # warn when a manifest exists but cannot be parsed.
        if not manifest.is_file():
            continue
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log(f"WARN cannot read {manifest}: {exc!r}")
            continue
        voices = payload if isinstance(payload, list) else payload.get("voices") or []
        for voice in voices:
            if not _text(voice.get("name")):
                continue
            add({
                "name": voice["name"],
                "ref": str(_resolve(manifest.parent, _text(voice.get("ref")))),
                "ref_text": _text(voice.get("ref_text")),
                "consent": _text(voice.get("consent")),
                "description": _text(voice.get("description")),
                "source": str(manifest),
            })
    return expected


def parse_ref_file(config_path: Path) -> str:
    """Read ``REF_FILE`` from a LiveTalking config without pulling in PyYAML."""
    try:
        text = config_path.read_text(encoding="utf-8")
    except OSError:
        return ""
    match = re.search(r"^\s*REF_FILE:\s*[\"']?([^\"'\n#]+?)[\"']?\s*(?:#.*)?$", text, re.M)
    return match.group(1).strip() if match else ""


def list_voices(api_url: str, timeout: float) -> dict[str, str]:
    """Return ``{lowercased_name: canonical_name}`` from ``GET /v1/audio/voices``."""
    with urllib.request.urlopen(f"{api_url}/v1/audio/voices", timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    names = list(payload.get("voices") or [])
    names += [v.get("name") for v in payload.get("uploaded_voices") or [] if isinstance(v, dict)]
    return {str(name).lower(): str(name) for name in names if name}


def build_multipart(fields: dict[str, str], file_field: str, path: Path, boundary: str) -> bytes:
    body = bytearray()
    for key, value in fields.items():
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n").encode("utf-8")
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; "
             f"filename=\"{path.name}\"\r\nContent-Type: {mime_for(path)}\r\n\r\n").encode("utf-8")
    body += path.read_bytes() + f"\r\n--{boundary}--\r\n".encode("utf-8")
    return bytes(body)


def register(api_url: str, voice: dict[str, Any], timeout: float) -> tuple[bool, str]:
    """POST one voice. vLLM-Omni reports validation errors as HTTP 200 + ``{"error": ...}``."""
    path = Path(voice["ref"])
    if not path.is_file():
        return False, f"reference audio not found: {path}"
    consent = voice["consent"] or f"consent_seed_{voice['name'].lower()}_{int(time.time())}"
    boundary = f"----kunyu-seed-{int(time.time() * 1000)}-{voice['name']}"
    fields = {"name": voice["name"], "consent": consent}
    if voice["ref_text"]:
        fields["ref_text"] = voice["ref_text"]
    if voice["description"]:
        fields["speaker_description"] = voice["description"]
    request = urllib.request.Request(
        f"{api_url}/v1/audio/voices",
        data=build_multipart(fields, "audio_sample", path, boundary),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}: {exc.read()[:200]!r}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, repr(exc)
    if isinstance(payload, dict) and (payload.get("error") or payload.get("success") is False):
        error = payload.get("error")
        message = error.get("message") if isinstance(error, dict) else error
        return False, _text(message) or "server rejected the voice"
    return True, "ok"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    default_data = Path(__file__).resolve().parents[1] / "data" / "voice-seeds"
    parser.add_argument("--api-url", default="http://127.0.0.1:8002")
    parser.add_argument("--data-dir", default=str(default_data))
    parser.add_argument("--config", default=str(Path(__file__).resolve().parents[1] / "config.yaml"))
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--dry-run", action="store_true", help="only report; never POST")
    parser.add_argument("--json", action="store_true", help="print a JSON summary as the last line")
    parser.add_argument("--include-retired", action="store_true",
                        help="also restore voices an operator removed on purpose")
    args = parser.parse_args(argv)

    api_url = args.api_url.rstrip("/")
    data_dir = Path(args.data_dir)
    retired = set() if args.include_retired else set(RETIRED)
    summary: dict[str, Any] = {"api_url": api_url, "retired": sorted(retired)}

    try:
        expected = collect_expected(data_dir)
    except (OSError, ValueError) as exc:
        log(f"ERROR cannot read seed metadata under {data_dir}: {exc!r}")
        return 2
    for name in retired:
        expected.pop(name.lower(), None)
    if not expected:
        log(f"ERROR no seed metadata found under {data_dir}")
        return 2
    try:
        present = list_voices(api_url, args.timeout)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        log(f"ERROR cannot read voice library at {api_url}: {exc!r}")
        return 2

    missing = [voice for key, voice in sorted(expected.items()) if key not in present]
    no_ref = [voice["name"] for voice in missing if not Path(voice["ref"]).is_file()]
    summary.update({
        "expected": len(expected), "present": len(present),
        "missing_before": [voice["name"] for voice in missing],
        "missing_reference": no_ref,
    })
    log(f"expected {len(expected)} voice(s) from {data_dir}; library has {len(present)}; "
        f"missing {len(missing)}" + (f"; retired {sorted(retired)}" if retired else ""))
    if no_ref:
        log(f"WARN reference audio missing on disk for: {', '.join(no_ref)}")

    restorable = {voice["name"].lower() for voice in missing if Path(voice["ref"]).is_file()}
    if args.dry_run:
        # A dry run cannot change the library, so judge the *plan*: every missing
        # voice must have its reference audio, and the default must be restored by it.
        for voice in missing:
            log(f"DRY-RUN would register {voice['name']} from {voice['ref']}")
        still_missing = [voice["name"] for voice in missing if voice["name"].lower() not in restorable]
    else:
        for voice in missing:
            if voice["name"].lower() not in restorable:
                log(f"FAILED {voice['name']}: reference audio not found")
                continue
            ok, message = register(api_url, voice, args.timeout)
            log(f"{'registered' if ok else 'FAILED'} {voice['name']}: {message}")
        if missing:
            try:
                present = list_voices(api_url, args.timeout)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                log(f"ERROR cannot re-read voice library: {exc!r}")
                return 2
        still_missing = [voice["name"] for key, voice in sorted(expected.items()) if key not in present]
    summary["still_missing"] = still_missing

    ref_file = parse_ref_file(Path(args.config))
    default_ok = bool(ref_file) and (
        ref_file.lower() in present
        or (args.dry_run and ref_file.lower() in restorable)
    )
    summary["ref_file"] = ref_file
    summary["ref_file_present"] = bool(ref_file) and ref_file.lower() in present
    if not ref_file:
        log(f"WARN cannot read REF_FILE from {args.config}; default-voice check skipped")
    elif default_ok:
        log(f"OK default voice REF_FILE={ref_file} is registered"
            + (" (after the planned registration)" if ref_file.lower() not in present else ""))
    else:
        log(f"ERROR default voice REF_FILE={ref_file} is NOT in the library "
            f"(present: {sorted(present.values())})")

    summary["status"] = "ok" if not still_missing and (not ref_file or default_ok) else "incomplete"
    if still_missing:
        log(f"ERROR voices still missing: {', '.join(still_missing)}")
    elif not ref_file or default_ok:
        log(f"{'plan complete' if args.dry_run else f'library complete: {len(present)} voice(s)'}")
    # Keep the JSON summary as the last line so callers (deploy.sh verify) can
    # parse it with ``tail -1``.
    if args.json:
        print(json.dumps(summary, ensure_ascii=False))
    if still_missing:
        return 1
    if ref_file and not default_ok:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
