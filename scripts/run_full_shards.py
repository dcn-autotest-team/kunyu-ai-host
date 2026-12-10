"""把全量单测按“预计耗时”动态分片并行跑（默认 4 片）。

背景：2026-12-10 全量 1816 用例串行 954s，其中 82% 是 Playwright 浏览器用例，
而机器 128 核基本空转。实测 12 个浏览器模块串行 257s → 3 进程并行 92s（2.8×）。

分片依据（不用历史数据也能大致均衡）：
- 浏览器模块（源码含 playwright）：每个用例按 ~3s 计（含启动/等待）
- 纯单元模块：每个用例按 ~0.15s 计
- 贪心装箱：把最重的模块先分给当前负载最小的分片

用法：
  venv/bin/python scripts/run_full_shards.py                 # 4 片
  venv/bin/python scripts/run_full_shards.py --shards 8
  venv/bin/python scripts/run_full_shards.py --list          # 只打印分片计划
  venv/bin/python scripts/run_full_shards.py --only-browser  # 只跑浏览器模块（调试用）

退出码：0 全部通过；1 有失败/错误。每片的完整输出在 reports/shards/<i>.log。
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "shards"


def discover() -> list[Path]:
    return sorted(p for p in (ROOT / "tests").rglob("test_*.py")
                  if "tools" not in p.parts and "__pycache__" not in p.parts)


def module_name(path: Path) -> str:
    return ".".join(path.relative_to(ROOT).with_suffix("").parts)


def weight(path: Path) -> float:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 1.0
    tests = len(re.findall(r"^\s*(?:async )?def test_", text, re.M))
    browser = "playwright" in text
    return max(1.0, tests * (3.0 if browser else 0.15))


def plan(paths: list[Path], shards: int) -> list[list[Path]]:
    buckets: list[list[Path]] = [[] for _ in range(shards)]
    loads = [0.0] * shards
    for path in sorted(paths, key=weight, reverse=True):
        i = loads.index(min(loads))
        buckets[i].append(path)
        loads[i] += weight(path)
    return buckets


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shards", type=int, default=int(os.getenv("KUNYU_CI_SHARDS", "4")))
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--only-browser", action="store_true")
    ap.add_argument("--python", default=sys.executable)
    args = ap.parse_args(argv)

    paths = discover()
    if args.only_browser:
        paths = [p for p in paths if "playwright" in p.read_text(encoding="utf-8", errors="replace")]
    shards = max(1, args.shards)
    buckets = plan(paths, shards)
    totals = [sum(weight(p) for p in b) for b in buckets]

    if args.list:
        for i, (bucket, load) in enumerate(zip(buckets, totals), 1):
            print(f"--- shard {i} (~{load:.0f}s 估算, {len(bucket)} 模块)")
            for p in bucket:
                print("   ", module_name(p))
        return 0

    OUT.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "TORCH_DEVICE_BACKEND_AUTOLOAD": "0", "PYTHONUNBUFFERED": "1"}
    started = time.time()
    procs: list[tuple[int, subprocess.Popen, object]] = []
    for i, bucket in enumerate(buckets, 1):
        log = (OUT / f"{i}.log").open("w", encoding="utf-8")
        cmd = [args.python, "-m", "unittest", *[module_name(p) for p in bucket]]
        proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)
        procs.append((i, proc, log))
        print(f"shard {i}/{shards}: {len(bucket)} 模块，估算 {totals[i-1]:.0f}s", flush=True)

    failed: list[int] = []
    for i, proc, log in procs:
        rc = proc.wait()
        log.close()
        text = (OUT / f"{i}.log").read_text(encoding="utf-8", errors="replace")
        ran = re.findall(r"^Ran (\d+) tests? in ([\d.]+)s", text, re.M)
        summary = f"{ran[-1][0]} tests / {ran[-1][1]}s" if ran else "无汇总行"
        # 只信 unittest 自己的汇总行：门禁/工具自身的 “FAIL: …” 输出不算失败，
        # 否则会出现 “rc=0 失败=5” 这种假计数。
        summary_line = re.search(r"^FAILED \((failures=\d+.*?)\)$", text, re.M)
        if summary_line:
            bad = sum(int(n) for n in re.findall(r"=\s*(\d+)", summary_line.group(1)))
        elif re.search(r"^OK", text, re.M):
            bad = 0
        else:
            bad = len(re.findall(r"^(?:FAIL|ERROR): ", text, re.M))
        print(f"shard {i}: rc={rc} {summary} 失败={bad}")
        if rc != 0:
            failed.append(i)

    wall = time.time() - started
    print(f"\n总耗时 {wall:.0f}s（{shards} 片并行）；失败分片: {failed or '无'}")
    if failed:
        for i in failed:
            print(f"  见 {OUT / f'{i}.log'}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
