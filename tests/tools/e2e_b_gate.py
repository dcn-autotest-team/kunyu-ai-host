#!/usr/bin/env python3
"""E2E-B cache-miss gate (and E2E-A cache-hit mode) on an isolated app.

``--mode miss`` (default) reproduces E2E-B: private cache with the KB-answer
clip removed.  ``--mode hit`` keeps the whole fixed cache and is the isolated
form of E2E-A, so the gate never drives the production 8010 stage (and never
disturbs a live show).  Both modes point ``BENCH_API``/``KUNYU_LOG_FILE`` at
the isolated instance and write ``tests/baseline/gates/<id>.json/.GATE.md``.

Usage:
    venv/bin/python tests/tools/e2e_b_gate.py --id E2E-B-20261208
    venv/bin/python tests/tools/e2e_b_gate.py --mode hit --id E2E-A-20261208
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Tuple

ROOT = Path(__file__).resolve().parents[2]
GATES = ROOT / "tests" / "baseline" / "gates"


def _load_av_module():
    import importlib.util
    path = ROOT / "tests" / "tools" / "av_sync_gate.py"
    spec = importlib.util.spec_from_file_location("av_sync_gate", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def remove_miss_clips(cache_root: Path, marker: str) -> int:
    removed = 0
    for meta in (cache_root / "clips").glob("*/*/meta.json"):
        try:
            if marker in meta.read_text(encoding="utf-8"):
                shutil.rmtree(meta.parent)
                removed += 1
        except Exception:
            continue
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="E2E-B cache-miss gate")
    parser.add_argument("--id", default="E2E-B-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    parser.add_argument("--miss-text", default="联调验收定在周三")
    parser.add_argument("--baseline", default="tests/baseline/20261206_m01")
    parser.add_argument("--target-final-audio", type=float, default=3.2)
    parser.add_argument("--target-opening-audio", type=float, default=0.5)
    # E2E-A（全缓存）复用同一套隔离环境：--mode hit 不删 clip，验证缓存命中。
    parser.add_argument("--mode", choices=["miss", "hit"], default="miss",
                        help="miss=E2E-B 删指定 KB clip；hit=E2E-A 保留全缓存")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--keep-runtime", action="store_true")
    args = parser.parse_args()

    import yaml
    av = _load_av_module()
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    avatar = cfg.get("avatar_id") or "wave_stage_man"
    cache_src = ROOT / "meeting_host" / "cache" / "clips" / avatar
    if not cache_src.is_dir():
        print(f"FAIL: no fixed cache for avatar={avatar} at {cache_src}; "
              "run fixed_cache_prebuild first", flush=True)
        return 2

    port = args.port or av.free_port(8016, 8020)
    base = f"https://127.0.0.1:{port}"
    runtime = av.setup_runtime(port, avatar)
    cache_dst = runtime / "meeting_host" / "cache" / "clips" / avatar
    shutil.copytree(cache_src, cache_dst, dirs_exist_ok=True)
    removed = 0
    if args.mode == "miss":
        removed = remove_miss_clips(runtime / "meeting_host" / "cache", args.miss_text)
    print(f"[e2e-{args.mode}] avatar={avatar} cache={len(list(cache_dst.iterdir()))} clips, "
          f"removed {removed} miss clip(s) for {args.miss_text!r}", flush=True)
    if args.mode == "miss" and removed == 0:
        print("FAIL: miss clip not found; E2E-B cannot prove a live miss", flush=True)
        shutil.rmtree(runtime, ignore_errors=True)
        return 2

    proc = av.start_app(runtime, port, video_policy=None)
    try:
        if not av.wait_status(base, 90):
            print("FAIL: isolated app did not become ready", flush=True)
            return 2
        print(f"[e2e-b] isolated app ready at {base}", flush=True)
        env = os.environ.copy()
        env.update({
            "BENCH_API": base,
            "KUNYU_LOG_FILE": str(runtime / "evidence" / "logs" / "livetalking.log"),
            "KUNYU_E2E_PCM_TIMING": "1",
        })
        cmd = [
            sys.executable, str(ROOT / "scripts" / "optimization_gate.py"),
            "--components", "e2e", "--skip-unit",
            "--timestamp", args.id,
            "--target-final-audio", str(args.target_final_audio),
            "--target-opening-audio", str(args.target_opening_audio),
            "--baseline", args.baseline,
        ]
        print(f"[e2e-b] gate: {' '.join(cmd)}", flush=True)
        rc = subprocess.call(cmd, cwd=str(ROOT), env=env)
        out_json = GATES / f"{args.id}.json"
        if out_json.exists():
            data = json.loads(out_json.read_text(encoding="utf-8"))
            status = data.get("status")
            failures = data.get("failures") or []
            print(f"[e2e-b] gate status={status} failures={failures}", flush=True)
            return 0 if rc == 0 and status in ("PASS", "SKIP") else 1
        print(f"[e2e-b] no gate json at {out_json}", flush=True)
        return rc or 1
    finally:
        av.stop_app(proc)
        if not args.keep_runtime:
            shutil.rmtree(runtime, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
