#!/usr/bin/env python3
"""Build the Windows capture-app zip served from ``web/assets/downloads``.

The archive layout (``kunyu-capture-app/<file>``) and entry metadata are fixed
so rebuilds from the same sources are byte-identical; the UI test pins the
sha256 of the served archive.

Usage:
    python scripts/build_capture_zip.py           # write the zip
    python scripts/build_capture_zip.py --check   # compare, exit 1 if stale
"""
from __future__ import annotations

import argparse
import hashlib
import io
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "capture_app"
OUT = ROOT / "web" / "assets" / "downloads" / "kunyu-capture-app-20261204.zip"
ARCHIVE_ROOT = "kunyu-capture-app"

# Explicit allowlist: never pick up __pycache__, .venv, install.log, or local state.
FILES = (
    "CHECKLIST.txt",
    "README.md",
    "__init__.py",
    "aec.py",
    "capture_app.py",
    "requirements.txt",
    "start-cli.cmd",
    "start-demo.cmd",
    "start.cmd",
    "诊断.cmd",
    "安装开机自启.cmd",
)

# Constant timestamp keeps the archive deterministic across rebuilds.
ZIP_DATE_TIME = (2026, 12, 4, 0, 0, 0)


def build_bytes() -> bytes:
    missing = [name for name in FILES if not (SRC_DIR / name).is_file()]
    if missing:
        raise SystemExit(f"missing capture_app files: {', '.join(missing)}")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name in FILES:
            path = SRC_DIR / name
            info = zipfile.ZipInfo(f"{ARCHIVE_ROOT}/{name}", date_time=ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, path.read_bytes())
    return buf.getvalue()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true",
                        help="do not write; exit 1 if the checked-in zip is stale")
    args = parser.parse_args()

    payload = build_bytes()
    if args.check:
        if not OUT.is_file():
            print(f"FAIL: {OUT} missing")
            return 1
        current = OUT.read_bytes()
        if hashlib.sha256(current).hexdigest() != hashlib.sha256(payload).hexdigest():
            print(f"FAIL: {OUT} is stale; run without --check")
            return 1
        print(f"OK: {OUT} up to date ({hashlib.sha256(payload).hexdigest()})")
        return 0

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(payload)
    print(f"wrote {OUT} ({len(payload)} bytes)")
    print(f"sha256 {hashlib.sha256(payload).hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
