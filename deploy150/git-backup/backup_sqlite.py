"""Opt-in, offline-capable two-volume SQLite snapshots. No scheduling or pruning."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time


TABLES = {"meetings.db": ("meetings", "minutes_docs"), "admin.db": ("avatars",)}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sources(repo, data_path):
    # Import only the no-side-effect resolver, never app/config or a .env.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    try:
        from utils.storage import data_root
    finally:
        sys.path.pop(0)

    # Match host.minutes.store.meeting_db_path (independent of KUNYU_DATA_ROOT).
    minutes = Path(os.getenv("HOST_MINUTES_DIR", "meeting_host/minutes"))
    meeting = Path(os.getenv("MEETING_DB") or minutes / "meetings.db")
    return {"meetings.db": repo / meeting, "admin.db": repo / data_root(data_path) / "admin.db"}


def readonly(path):
    require(path.is_file() and path.stat().st_size > 0, "missing or empty database")
    return sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True, timeout=2)


def counts(db, tables):
    return {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}


def snapshot(source, dest, tables):
    deadline = time.monotonic() + 60

    def progress(*_):
        require(time.monotonic() < deadline, "database backup timed out")

    with closing(readonly(source)) as db, closing(sqlite3.connect(dest)) as copy:
        db.execute("BEGIN")  # compare the same committed view, even with concurrent WAL writers
        before = counts(db, tables)
        db.backup(copy, pages=128, progress=progress)
        db.rollback()
        require(copy.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",),
                "snapshot not standalone")
    return before


def inspect(folder):
    result = {}
    for name, tables in TABLES.items():
        path = folder / name
        require(not path.is_symlink(), "unexpected link")
        with closing(readonly(path)) as db:
            require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "integrity failed")
            rows = counts(db, tables)
        digest = hashlib.sha256()
        with path.open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(block)
        result[name] = {"bytes": path.stat().st_size, "sha256": digest.hexdigest(), "rows": rows}
    return result


def verify(folder):
    require(not folder.is_symlink(), "unexpected snapshot link")
    require({p.name for p in folder.iterdir()} == {*TABLES, "manifest.json"}, "incomplete snapshot")
    manifest = folder / "manifest.json"
    require(manifest.is_file() and not manifest.is_symlink() and manifest.stat().st_size < 4096,
            "invalid manifest")
    meta = json.loads(manifest.read_text(encoding="utf-8"))
    require(isinstance(meta, dict) and type(meta.get("created")) is int
            and meta.get("files") == inspect(folder), "manifest mismatch")
    return meta


def backup(repo, data_path, local, mirror):
    paths = sources(repo, data_path)
    with tempfile.TemporaryDirectory(dir=local) as tmp:
        stage = Path(tmp)
        expected = {n: snapshot(paths[n], stage / n, tables) for n, tables in TABLES.items()}
        files = inspect(stage)
        require(all(files[n]["rows"] == expected[n] for n in TABLES), "row count mismatch")
        now = datetime.now(timezone.utc)
        name = now.strftime("sqlite-%Y%m%dT%H%M%S%fZ")
        meta = {"created": int(now.timestamp()), "files": files}
        (stage / "manifest.json").write_text(json.dumps(meta), encoding="utf-8")
        require(not (local / name).exists(), "existing generation")
        stage.rename(local / name)
    # A failed mirror must not discard the only good copy or report success.
    check_mirror(local, mirror)
    with tempfile.TemporaryDirectory(dir=mirror) as tmp:
        stage = Path(tmp)
        for f in (*TABLES, "manifest.json"):
            shutil.copyfile(local / name / f, stage / f)
        require(verify(stage) == meta, "mirror mismatch")
        require(not (mirror / name).exists(), "existing mirror generation")
        stage.rename(mirror / name)
    return meta


def check_mirror(local, mirror):
    require(mirror.is_dir() and mirror.stat().st_dev != local.stat().st_dev,
            "second filesystem unavailable")


def check(local, mirror):
    check_mirror(local, mirror)
    latest = max(local.glob("sqlite-*"), default=None)
    require(latest is not None, "no snapshot")
    meta = verify(latest)
    require(verify(mirror / latest.name) == meta, "mirror mismatch")
    require(0 <= time.time() - meta["created"] <= 48 * 3600, "snapshot stale (>48h) or in future")
    return meta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="cmd")
    write = commands.add_parser("create")
    write.add_argument("--repo", type=Path, required=True)
    write.add_argument("--data-path", required=True, help="service's effective --data_path before #189")
    for p in (write, commands.add_parser("check")):
        p.add_argument("--local", type=Path, required=True)
        p.add_argument("--mirror", type=Path, required=True)
    commands.add_parser("verify").add_argument("folder", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.cmd == "create":
        repo = args.repo.resolve(strict=True)
        require(repo.is_dir() and bool(args.data_path.strip()), "missing application root/data path")
        require(args.local.is_dir() and all(not dst.resolve().is_relative_to(repo)
                for dst in (args.local, args.mirror)), "use dedicated backup directories outside repo")
        meta = backup(repo, args.data_path, args.local, args.mirror)
    elif args.cmd == "check":
        meta = check(args.local, args.mirror)
    else:
        meta = verify(args.folder)
    print(json.dumps({"verified": True, "created": meta["created"],
                      "bytes": sum(f["bytes"] for f in meta["files"].values())}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        sys.exit(f"ERROR SQLite {reason}")
