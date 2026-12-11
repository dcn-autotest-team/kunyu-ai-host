#!/usr/bin/env python3
"""每日汇总：把 E2E / 修复 / 产品 / 会话待办 / 看板告警压成一份日报，推到主控会话。

用法：
  python3 -I scripts/daily_digest.py --dry-run   # 只打印
  python3 -I scripts/daily_digest.py --apply     # 推给主控（zcode --resume）
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

WORKSPACE = Path(os.environ.get("KUNYU_AGENT_WORKSPACE", "/root/kunyu-app"))
DB = os.environ.get("KUNYU_AGENT_DB", "/root/.zcode/cli/db/db.sqlite")
STATE_DIR = Path(os.environ.get("KUNYU_DAILY_STATE", "/var/lib/kunyu-daily-report"))
SESSION_FILE = Path(os.environ.get("KUNYU_ORCH_FILE", "/var/lib/kunyu-orchestrator/session_id"))
ZCODE_BIN = os.environ.get("KUNYU_ZCODE_BIN", "/root/.zcode/server/bin/zcode")
PROVIDER_ROOT = Path("/root/.zcode/v2/runtime/provider")


def provider_env() -> dict[str, str]:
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


def latest(pattern: str) -> Path | None:
    files = sorted(WORKSPACE.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def summary_line(path: Path | None, needle: str) -> str:
    if not path:
        return ""
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if needle in line:
            return line.strip().strip("-* ")
    return ""


def open_impossible() -> tuple[int, list[str]]:
    path = latest("test-artifacts/e2e/IMPOSSABLE-*.md")
    if not path:
        return 0, []
    text = path.read_text(encoding="utf-8", errors="ignore")
    entries = re.findall(r"^## (IMP-\d+[^\n]*)\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    open_items = []
    for title, _ in entries:
        if "FIXED" in title or "已收口" in title:
            continue
        open_items.append(title.strip())
    return len(open_items), open_items


def session_todos() -> list[tuple[str, str, int]]:
    if not Path(DB).exists():
        return []
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
    now = int(time.time() * 1000)
    rows = conn.execute(
        "select s.id, s.title, max(m.time_created) t from session s "
        "left join message m on m.session_id=s.id "
        "where s.directory=? and s.parent_id is null and s.time_deleted is null "
        "group by s.id having t>? order by t desc limit 20",
        (str(WORKSPACE), now - 24 * 3600_000)).fetchall()
    out = []
    for sid, title, _ in rows:
        n = conn.execute("select count(*) from todo where session_id=? and status<>'completed'",
                         (sid,)).fetchone()[0]
        if n:
            out.append(((title or sid)[:40], sid, n))
    return out


def watcher_stats() -> tuple[int, int, int]:
    path = Path("/var/lib/kunyu-agent-watch/decisions.jsonl")
    if not path.exists():
        return 0, 0, 0
    since = (time.time() - 24 * 3600) * 1000
    sent = alerts = reports = 0
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()[-500:]:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        ts = d.get("at", "")
        try:
            when = time.mktime(time.strptime(ts, "%Y-%m-%dT%H:%M:%S")) * 1000
        except ValueError:
            when = 0
        if when < since:
            continue
        if d.get("sent"):
            sent += 1
        if d.get("alert_sent"):
            alerts += 1
        if d.get("kind") == "report" and (d.get("report") or {}).get("ok"):
            reports += 1
    return sent, alerts, reports


def build_digest() -> str:
    issues = latest("test-artifacts/e2e/ISSUES-*.md")
    closure = latest("test-artifacts/e2e/CLOSURE-*.md")
    product = latest("test-artifacts/product/*.md")
    imp_n, imp_items = open_impossible()
    sent, alerts, reports = watcher_stats()
    todos = session_todos()

    lines = [f"# 鲲语日报 {time.strftime('%Y-%m-%d')}", ""]
    line = summary_line(issues, "问题总计")
    if line:
        lines.append("- 验收：" + line)
    if closure:
        line = summary_line(closure, "已收口") or summary_line(closure, "FIXED")
        if line:
            lines.append("- 修复：" + line[:160])
    lines.append(f"- 未收口 IMPOSSABLE：{imp_n} 条" + ("（" + "；".join(imp_items[:3]) + "）" if imp_items else ""))
    if todos:
        lines.append("- 会话待办：")
        for title, sid, n in todos[:8]:
            lines.append(f"  - {title}（{sid}）：{n} 项")
    else:
        lines.append("- 会话待办：无")
    lines.append(f"- 看板 24h：回推 {sent} / 告警 {alerts} / 收口汇报 {reports}")
    if product:
        lines.append(f"- 最近产品报告：{product.name}")
    lines += ["", "请向用户汇报以上进展；不要修改文件。"]
    return "\n".join(lines)


def orchestrator() -> str:
    try:
        return SESSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--send-timeout", type=int, default=600)
    args = parser.parse_args(argv)

    digest = build_digest()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "last.md").write_text(digest, encoding="utf-8")
    if not args.apply:
        print(digest)
        return 0

    sid = orchestrator()
    if not sid:
        print("缺少主控会话 id", file=sys.stderr)
        return 2
    try:
        proc = subprocess.run(
            [ZCODE_BIN, "--cwd", str(WORKSPACE), "--resume", sid,
             "-p", "[每日汇总] 请把下面这份日报原样向用户汇报，不要修改文件：\n\n" + digest,
             "--mode", "yolo", "--json"],
            capture_output=True, text=True, timeout=args.send_timeout, env=provider_env())
    except subprocess.TimeoutExpired:
        print("日报推送超时", file=sys.stderr)
        return 1
    out = (proc.stdout or "").strip()
    ok = proc.returncode == 0 and "{" in out
    record = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "ok": ok, "returncode": proc.returncode}
    with (STATE_DIR / "runs.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    print("日报已推送" if ok else "日报推送失败：" + (out or proc.stderr or "")[-300:])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
