#!/usr/bin/env python3
"""产品/体验常驻巡检：定时唤醒常驻 PM 会话，做增量评审、更新点子池、必要时派执行单。

会话 id 存在 /var/lib/kunyu-product-review/session_id；每次 --apply 用
`zcode --resume <sid> -p <巡检指令>` 唤醒一轮。

闸门：
- `/root/kunyu-release/HOLD` 存在 → 跳过；
- 会议进行中（host.running / show meeting.running）→ 跳过（巡检会派单，会议中不许动）；
- 该会话最近 15 分钟有活动或仍有未完成回合 → 跳过（别打断它自己的工作）。

用法：
  python3 -I scripts/product_review_tick.py --dry-run     # 看会发什么
  python3 -I scripts/product_review_tick.py --apply       # 真唤醒
  python3 -I scripts/product_review_tick.py --list        # 只打印状态
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import ssl
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

DB = os.environ.get("KUNYU_AGENT_DB", "/root/.zcode/cli/db/db.sqlite")
WORKSPACE = os.environ.get("KUNYU_AGENT_WORKSPACE", "/root/kunyu-app")
STATE_DIR = Path(os.environ.get("KUNYU_PM_STATE", "/var/lib/kunyu-product-review"))
SESSION_FILE = STATE_DIR / "session_id"
LAST_FILE = STATE_DIR / "last.json"
ZCODE_BIN = os.environ.get("KUNYU_ZCODE_BIN", "/root/.zcode/server/bin/zcode")
APP_BASE = os.environ.get("KUNYU_APP_BASE", "https://127.0.0.1:8010")
HOLD = Path(os.environ.get("KUNYU_RELEASE_HOLD", "/root/kunyu-release/HOLD"))
BUSY_WINDOW_MS = 15 * 60_000
PROVIDER_ROOT = Path("/root/.zcode/v2/runtime/provider")


def provider_env() -> dict[str, str]:
    """CLI 4.2.0 launcher 找不到内置 provider 配置时，显式指到 v2 runtime 的 endpoint 配置。"""
    env = os.environ.copy()
    if env.get("ZCODE_BUILTIN_PROVIDER_CONFIG_FILE") or not PROVIDER_ROOT.is_dir():
        return env
    candidates = [p for p in PROVIDER_ROOT.rglob("zcode-builtin.json") if "endpoint-" in str(p)]
    if candidates:
        try:
            env["ZCODE_BUILTIN_PROVIDER_CONFIG_FILE"] = str(
                max(candidates, key=lambda p: p.stat().st_mtime))
        except OSError:
            pass
    return env


def now_ms() -> int:
    return int(time.time() * 1000)


def session_id() -> str:
    env = os.environ.get("KUNYU_PM_SESSION", "")
    if env:
        return env
    try:
        return SESSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def save_session_id(sid: str) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    SESSION_FILE.write_text(sid + "\n", encoding="utf-8")


def load_last() -> dict[str, Any]:
    try:
        return json.loads(LAST_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_last(data: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LAST_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def meeting_running() -> tuple[bool, str]:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    probed = 0
    for path, pick in (("/api/host/status", lambda d: bool(d.get("running"))),
                       ("/api/show/state", lambda d: bool((d.get("meeting") or {}).get("running")))):
        try:
            with urllib.request.urlopen(APP_BASE + path, timeout=2, context=ctx) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            probed += 1
            if pick(payload.get("data") or {}):
                return True, path
        except Exception:
            continue
    if probed < 2:
        return True, "status unavailable"
    return False, ""


def session_busy(conn: sqlite3.Connection, sid: str) -> tuple[bool, str]:
    row = conn.execute(
        "select count(*) c from turn_usage where session_id=? and completed_at is null", (sid,)).fetchone()
    if row and int(row["c"]):
        return True, "有未完成回合"
    row = conn.execute("select max(time_created) t from message where session_id=?", (sid,)).fetchone()
    if row and row["t"] and int(row["t"]) > now_ms() - BUSY_WINDOW_MS:
        return True, "最近 15 分钟有活动"
    return False, ""


def git_state() -> dict[str, Any]:
    def run(*args: str) -> str:
        try:
            return subprocess.run(["git", "-C", WORKSPACE, *args], capture_output=True,
                                  text=True, timeout=10).stdout.strip()
        except Exception:
            return ""
    status = run("status", "--porcelain")
    return {
        "head": run("rev-parse", "--short", "HEAD"),
        "changed": len([ln for ln in status.splitlines() if ln.strip()]),
        "recent_commits": run("log", "--oneline", "-5"),
    }


def build_prompt(round_no: int, last: dict[str, Any]) -> str:
    last_at = last.get("at", "（首次）")
    last_head = last.get("head", "（未知）")
    return f"""[定时产品巡检 #{round_no}] 上次巡检：{last_at}；上次 HEAD：{last_head}。

按常驻产品经理职责做增量巡检：
1) 读 test-artifacts/pm/ 里最近的 REVIEW/IDEAS，别重复已记录的条目；
2) 看自上次以来的变化：git log -5、git diff --stat、未提交文件清单；
3) 读 test-artifacts/e2e/ISSUES-*.md / CLOSURE-*.md / IMPOSSABLE-*.md 与 /var/lib/kunyu-agent-watch/decisions.jsonl 最近 50 行，判断新改动是否引入新的心智负担或回归；
4) 有新问题时追加到 test-artifacts/pm/REVIEW-{time.strftime('%Y%m%d')}.md，新点子进 IDEAS.md；
5) 满足“问题明确 + 验收可测 + 不改产品方向”的，按派单规则最多派 2 个执行会话（用 CreateSession），并在 DISPATCH-{time.strftime('%Y%m%d')}.md 记录；
6) 需要用户决策的写进 REVIEW 的「需用户决策」区，不擅自开工。

边界：会议进行中或 HOLD 时只读评审、不派单；不 commit/push；不改产品代码。
收尾一行：已收口：巡检 #{round_no}，新增 N 条评审，派单 N 个。"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--force", action="store_true", help="忽略忙碌/会议闸门（HOLD 仍生效）")
    parser.add_argument("--send-timeout", type=int, default=1800)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    sid = session_id()
    if not sid:
        print("缺少 PM 会话 id：先 echo <sess_...> > /var/lib/kunyu-product-review/session_id", file=sys.stderr)
        return 2

    state = load_last()
    round_no = int(state.get("round", 0)) + 1
    busy, why = (False, "")
    busy, why = meeting_running() if not args.force else (False, "")
    if not args.force:
        conn = connect()
        sbusy, swhy = session_busy(conn, sid)
        if sbusy:
            busy, why = True, swhy
    skip = ""
    if HOLD.exists():
        skip = "发布 HOLD 生效"
    elif busy:
        skip = why or "忙碌"
    elif not args.apply and not (args.list or args.dry_run):
        skip = "未加 --apply"

    prompt = build_prompt(round_no, state)
    if args.list:
        print(json.dumps({"session": sid, "round": round_no, "skip": skip,
                          "last": state, "prompt": prompt}, ensure_ascii=False, indent=1))
        return 0

    if skip or args.dry_run:
        print(f"巡检 #{round_no} 跳过：{skip or 'dry-run'}")
        if args.dry_run:
            print(prompt)
        return 0

    started = time.time()
    try:
        proc = subprocess.run(
            [ZCODE_BIN, "--cwd", WORKSPACE, "--resume", sid, "-p", prompt,
             "--mode", "yolo", "--json"],
            capture_output=True, text=True, timeout=args.send_timeout,
            env=provider_env())
    except subprocess.TimeoutExpired:
        print(f"巡检 #{round_no} 超时（{args.send_timeout}s）", file=sys.stderr)
        return 1
    out = (proc.stdout or "").strip()
    ok = proc.returncode == 0 and "{" in out
    response = ""
    if ok:
        try:
            payload = json.loads(out[out.find("{"):out.rfind("}") + 1])
            response = str(payload.get("response", ""))[:400]
        except ValueError:
            ok = False
            response = out[-400:]
    record = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "round": round_no,
              "ok": ok, "elapsed": int(time.time() - started), "response": response}
    if ok:
        save_last({"round": round_no, **git_state(), "at": record["at"]})
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with (STATE_DIR / "ticks.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    if args.json:
        print(json.dumps(record, ensure_ascii=False, indent=1))
    else:
        print(f"巡检 #{round_no} {'完成' if ok else '失败'}：{response[-200:]}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
