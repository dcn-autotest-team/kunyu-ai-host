#!/usr/bin/python3
"""录像/数据盘运维：现状、按天清理、水位告警事件（#176）。

录像根路径已由 #189 改成配置项（``KUNYU_RECORD_DIR`` / ``KUNYU_DATA_ROOT``），
这里只补“能看到的动作”和“会自己响的告警”：

* ``usage``   —— 当前录像目录指向 + 根盘/录像盘剩余空间（JSON/人类可读）。
* ``cleanup`` —— 只删录像目录里**直接子文件**、非软链、``*.mp4``、mtime 早于
  ``--days`` 的成片；默认 dry-run，必须显式 ``--apply``。
* ``guard``   —— 根盘/录像盘使用率超过阈值并持续 ``--sustain-min`` 分钟时，
  输出一条 ``disk_high`` 事件并以退出码 1 结束（systemd 记失败，便于接
  OnFailure 告警）；回落到清除阈值后输出 ``disk_recovered``。

状态文件默认 ``/var/lib/kunyu-ops/disk-alert.json``（``KUNYU_OPS_STATE_DIR``）。
只读示例::

    python3 -I scripts/storage_ops.py usage --json
    python3 -I scripts/storage_ops.py cleanup --days 14
    python3 -I scripts/storage_ops.py guard --threshold 90 --sustain-min 10 --json
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEFAULT_SUFFIXES = (".mp4",)
CLEAR_MARGIN = 5.0  # hysteresis: 90% alarm clears at <85%
STATE_DIR = Path(os.getenv("KUNYU_OPS_STATE_DIR", "/var/lib/kunyu-ops"))


def _record_dir() -> Path:
    from utils.storage import record_dir
    return record_dir()


def _path_usage(path: Path) -> dict:
    """Report the same percentage `df -h` shows, not used/total.

    150 (2026-12-14): total 877G, used 788G, free 52G — df says 94%, but
    used/total is 89.9%, so a 90% guard would stay silent while the kernel is
    6 points into its reserve. Reserved blocks are already excluded from
    `free`, so the honest denominator is used+free.
    """
    usage = shutil.disk_usage(str(path))
    used, free = float(usage.used), float(usage.free)
    denom = used + free or float(usage.total)
    percent = round(used / denom * 100, 1) if denom else 0.0
    return {"path": str(path), "total": int(usage.total), "used": int(usage.used),
            "free": int(usage.free), "percent": percent}


def usage(paths=None) -> dict:
    targets = [Path(p) for p in (paths or [])]
    if not targets:
        targets = [Path("/")]
        try:
            targets.append(_record_dir())
        except Exception as exc:  # configured dir missing is itself the finding
            targets.append(Path(f"<record dir unavailable: {type(exc).__name__}>"))
    rows = []
    for target in targets:
        if not target.is_dir():
            rows.append({"path": str(target), "error": "not a directory"})
            continue
        rows.append(_path_usage(target))
    return {"rows": rows, "ts": int(time.time())}


def cleanup(days: int, *, apply: bool = False, root: Path | None = None,
            suffixes=DEFAULT_SUFFIXES, now: float | None = None) -> dict:
    """Remove finished recordings older than ``days`` from the record dir only."""
    if days < 1:
        raise ValueError("--days 必须 ≥ 1")
    root = Path(root) if root is not None else _record_dir()
    if not root.is_dir() or root.is_symlink():
        raise ValueError("录像目录不存在或不是普通目录")
    now = time.time() if now is None else now
    cutoff = now - days * 86400
    candidates, skipped = [], []
    for entry in sorted(root.iterdir()):
        try:
            stat = entry.lstat()
        except OSError:
            continue
        if entry.is_symlink() or not entry.is_file():
            skipped.append(entry.name)
            continue
        if not entry.name.endswith(tuple(suffixes)):
            continue
        if stat.st_mtime >= cutoff:
            continue
        candidates.append({"name": entry.name, "bytes": stat.st_size,
                           "mtime": int(stat.st_mtime)})
    freed = 0
    if apply:
        for item in candidates:
            path = root / item["name"]
            try:
                path.unlink()
                freed += item["bytes"]
            except OSError as exc:
                item["error"] = f"{type(exc).__name__}: {exc}"
    return {"root": str(root), "days": days, "apply": apply,
            "cutoff": int(cutoff), "candidates": candidates,
            "bytes": sum(i["bytes"] for i in candidates),
            "freed": freed if apply else 0,
            "skipped_non_file": skipped[:50]}


def _state_path(state_dir=None) -> Path:
    return Path(state_dir or STATE_DIR) / "disk-alert.json"


def load_state(state_dir=None) -> dict:
    path = _state_path(state_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state: dict, state_dir=None) -> None:
    path = _state_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def guard(*, threshold: float = 90, sustain_min: float = 10,
          clear: float | None = None, paths=None, state_dir=None,
          now: float | None = None, usage_fn=None) -> dict:
    """Return alarm events; ``active`` is true while the sustain window is met."""
    clear = threshold - CLEAR_MARGIN if clear is None else clear
    now = time.time() if now is None else now
    usage_fn = usage_fn or shutil.disk_usage
    targets = [Path(p) for p in (paths or [])]
    if not targets:
        targets = [Path("/")]

        try:
            targets.append(_record_dir())
        except Exception:
            pass
    state = load_state(state_dir)
    events = []
    active = False
    for target in targets:
        try:
            u = usage_fn(str(target))
            percent = round(u.used / u.total * 100, 1) if u.total else 0.0
        except Exception as exc:
            events.append({"event": "unknown", "path": str(target),
                           "detail": f"{type(exc).__name__}: {exc}", "ts": int(now)})
            continue
        key = str(target)
        prev = state.get(key) or {}
        if percent >= threshold:
            since = prev.get("since") if prev.get("since") is not None else now
            elapsed = now - float(since or now)
            active = active or elapsed >= sustain_min * 60
            state[key] = {"alarm": active, "since": since, "percent": percent,
                          "threshold": threshold, "checked": now}
            events.append({"event": "disk_high" if active else "disk_watch",
                           "path": key, "percent": percent, "threshold": threshold,
                           "sustain_sec": int(elapsed), "ts": int(now),
                           "free": int(u.free), "total": int(u.total)})
        elif percent < clear:
            was_active = bool(prev.get("alarm"))
            state[key] = {"alarm": False, "since": None, "percent": percent,
                          "threshold": threshold, "checked": now}
            if was_active:
                events.append({"event": "disk_recovered", "path": key,
                               "percent": percent, "ts": int(now)})
        else:
            # between clear and threshold: keep the alarm latched until recovery
            if prev.get("alarm"):
                active = True
                state[key] = {**prev, "percent": percent, "checked": now}
            else:
                state[key] = {"alarm": False, "since": None, "percent": percent,
                              "threshold": threshold, "checked": now}
    save_state(state, state_dir)
    return {"threshold": threshold, "clear": clear, "sustain_min": sustain_min,
            "active": active, "events": events, "ts": int(now)}


def _emit(data: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return
    for row in data.get("rows", []):
        if row.get("error"):
            print(f"{row['path']}: {row['error']}")
            continue
        print(f"{row['path']}: {row['percent']}% used, {row['free'] / 1e9:.1f}G free "
              f"/ {row['total'] / 1e9:.1f}G")
    for item in data.get("candidates", []):
        print(f"candidate {item['name']} {item['bytes'] / 1e6:.1f}MB")
    for event in data.get("events", []):
        print(f"{event['event']} {event.get('path', '')} "
              f"{event.get('percent', '')}%".strip())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="录像目录现状/清理/水位告警")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("usage", help="录像目录 + 剩余空间")
    p.add_argument("--path", action="append")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("cleanup", help="删除 N 天前的成片（默认 dry-run）")
    p.add_argument("--days", type=int, default=14)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--root")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("guard", help="水位持续告警（事件输出）")
    p.add_argument("--threshold", type=float, default=90)
    p.add_argument("--sustain-min", type=float, default=10)
    p.add_argument("--clear", type=float, default=None)
    p.add_argument("--path", action="append")
    p.add_argument("--state-dir")
    p.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "usage":
        data = usage(args.path)
        _emit(data, args.json)
        return 0
    if args.cmd == "cleanup":
        try:
            data = cleanup(args.days, apply=args.apply,
                           root=Path(args.root) if args.root else None)
        except ValueError as exc:
            print(f"cleanup refused: {exc}", file=sys.stderr)
            return 2
        _emit(data, args.json)
        print(f"{'freed' if args.apply else 'would free'} {data['bytes'] / 1e6:.1f}MB "
              f"({len(data['candidates'])} files)", file=sys.stderr)
        return 0
    data = guard(threshold=args.threshold, sustain_min=args.sustain_min,
                 clear=args.clear, paths=args.path, state_dir=args.state_dir)
    _emit(data, args.json)
    return 1 if data["active"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
