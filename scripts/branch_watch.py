#!/usr/bin/python3
"""分支看门狗：只“提出重启请求”，不自己重启 8010（#190）。

旧版 `kunyu-branch-watch.timer` 的空闲判据少了“舞台页可见 / 数字人已连接”
两项，观众正在看舞台时也会被它重启。现在它只扫描新媒体分支并写队列，
由 `kunyu-git-sync.timer` 持有同一个闸门（``scripts/restart_gate.py``）
在真正空闲时统一消费。

    python3 -I scripts/branch_watch.py --dry-run
    python3 -I scripts/branch_watch.py

状态：``$KUNYU_BRANCH_WATCH_STATE``（默认 ``/var/lib/kunyu-branch-watch/branches.json``）
队列：``$KUNYU_RESTART_QUEUE_DIR``（默认 ``/var/lib/kunyu-restart/queue``）
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REMOTE = os.getenv("KUNYU_BRANCH_WATCH_REMOTE", "origin")
STATE = Path(os.getenv("KUNYU_BRANCH_WATCH_STATE",
                       "/var/lib/kunyu-branch-watch/branches.json"))
IGNORE = {"main", "master", "release/integration", "HEAD"}

sys.path.insert(0, str(ROOT))
from scripts import restart_gate  # noqa: E402  (ROOT first so this works from cron/cwd)


def remote_branches(remote: str = REMOTE, *, run=None) -> set[str]:
    run = run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=60))
    result = run(["git", "-C", str(ROOT), "ls-remote", "--heads", remote])
    if getattr(result, "returncode", 0) != 0:
        raise RuntimeError(getattr(result, "stderr", "") or "git ls-remote failed")
    names = set()
    for line in (result.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].startswith("refs/heads/"):
            names.add(parts[1][len("refs/heads/"):])
    return names - IGNORE


def load_seen(path: Path = STATE) -> list:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    branches = data.get("branches") if isinstance(data, dict) else data
    return [str(b) for b in branches or []]


def save_seen(branches, path: Path = STATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(set(branches)), ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def watch(*, remote: str = REMOTE, dry_run: bool = False, queue_dir=None,
          state: Path = STATE, run=None) -> dict:
    branches = remote_branches(remote, run=run)
    seen = set(load_seen(state))
    new = sorted(branches - seen)
    queued = []
    if not dry_run:
        for name in new:
            path = restart_gate.request(
                "branch-watch", f"new branch {name}",
                detail=f"{REMOTE}/{name}", queue_dir=queue_dir)
            if path is not None:
                queued.append(name)
        save_seen(seen | branches, state)
    return {"remote": remote, "branches": len(branches), "new": new,
            "queued": queued, "dry_run": dry_run}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="分支看门狗：只写重启请求")
    ap.add_argument("--dry-run", action="store_true", help="只看新分支，不写队列/状态")
    ap.add_argument("--queue-dir")
    args = ap.parse_args(argv)
    try:
        result = watch(dry_run=args.dry_run, queue_dir=args.queue_dir)
    except Exception as exc:
        print(f"skip: {type(exc).__name__}: {exc}", flush=True)
        return 0
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
