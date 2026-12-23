#!/usr/bin/env python3
"""并行会话收口看板：定期扫描 ZCode 会话，判定"说了但没做完"的任务并回推继续指令。

数据源（只读）：/root/.zcode/cli/db/db.sqlite
  session / message / part / todo / turn_usage / session_input

判定（任一命中即"未收口"）：
  1. 该会话仍有 pending / in_progress 的 todo；
  2. 最后一条助手文本里出现明确的待办措辞（需要你确认 / 下一步 / 后续 / 未覆盖 / 还没 …）；
  3. 有 admitted 状态但迟迟没被消费的用户输入。

回推（仅 --apply）：zcode --cwd <workspace> --resume <sid> -p <继续指令> --json

安全闸门（缺一不发）：
  - 会话必须是本工作区 top-level、未归档未删除；
  - 最近 min-idle-min 分钟内没有在跑的回合；
  - 会议进行中（host.running / show meeting.running）一律只扫不发；
  - 同一会话冷却 cooldown-min、每日上限 daily-cap；
  - 每轮最多 max-nudges 条。

只读体检：
  python3 -I scripts/agent_closure_watch.py --list
  python3 -I scripts/agent_closure_watch.py --dry-run
"""

from __future__ import annotations

import argparse
import hashlib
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
STATE_PATH = Path(os.environ.get("KUNYU_AGENT_WATCH_STATE", "/var/lib/kunyu-agent-watch/state.json"))
ZCODE_BIN = os.environ.get("KUNYU_ZCODE_BIN", "/root/.zcode/server/bin/zcode")
PROVIDER_ROOT = Path("/root/.zcode/v2/runtime/provider")


def provider_env() -> dict[str, str]:
    """CLI 4.2.0 的 launcher 找不到内置 provider 配置，需要显式指到 v2 runtime。
    每次运行时自动找最新的 endpoint zcode-builtin.json，避免版本升级后写死路径失效。"""
    env = os.environ.copy()
    if env.get("ZCODE_BUILTIN_PROVIDER_CONFIG_FILE"):
        return env
    if PROVIDER_ROOT.is_dir():
        candidates = [p for p in PROVIDER_ROOT.rglob("zcode-builtin.json") if "endpoint-" in str(p)]
        if candidates:
            try:
                newest = max(candidates, key=lambda p: p.stat().st_mtime)
                env["ZCODE_BUILTIN_PROVIDER_CONFIG_FILE"] = str(newest)
            except OSError:
                pass
    return env
APP_BASE = os.environ.get("KUNYU_APP_BASE", "https://127.0.0.1:8010")
HOLD = Path(os.environ.get("KUNYU_RELEASE_HOLD", "/root/kunyu-release/HOLD"))
ORCH_FILE = Path(os.environ.get("KUNYU_ORCH_FILE", "/var/lib/kunyu-orchestrator/session_id"))
INBOX_DIR = Path(os.environ.get("KUNYU_ORCH_INBOX", "/var/lib/kunyu-orchestrator/inbox"))
OUTBOX = Path(os.environ.get("KUNYU_AGENT_OUTBOX", "/var/lib/kunyu-agent-watch/outbox"))
ALERT_COOLDOWN_MS = 60 * 60_000

# 只认"明确在等用户/明确留了活"的措辞；泛化的"还没/后续/下一步"会把历史总结误判成待办。
PENDING_MARKERS = (
    "需要你确认", "等你确认", "等你决定", "需要你决定", "等你回复", "等你一句话", "等你拍板",
)
CLOSED_MARKERS = ("已收口", "已全部完成", "全部完成并验证")
# 会话主动向主控求助/交接的标记；工具不可用时写在最终回复第一行。
NEED_MARKER = "[NEED-ORCHESTRATOR]"


def now_ms() -> int:
    return int(time.time() * 1000)


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def load_state() -> dict[str, Any]:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"sessions": {}}


def save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE_PATH)


def append_decision(record: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with (STATE_PATH.parent / "decisions.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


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
        # Cannot confirm meeting state: fail closed so the board skips a tick.
        return True, "status unavailable"
    return False, ""


def last_text(conn: sqlite3.Connection, sid: str, limit: int = 3) -> str:
    """只看助手文本；用户消息里引用的“已收口 / [NEED-ORCHESTRATOR]”不能算会话自己的表态。"""
    rows = conn.execute(
        "select p.data from part p join message m on m.id=p.message_id "
        "where p.session_id=? and json_extract(m.data,'$.role')='assistant' "
        "and json_extract(p.data,'$.type')='text' "
        "order by p.time_created desc limit ?", (sid, limit)).fetchall()
    chunks = []
    for row in rows:
        try:
            chunks.append(str(json.loads(row["data"]).get("text") or ""))
        except ValueError:
            continue
    return "\n".join(chunks)


def open_turn(conn: sqlite3.Connection, sid: str) -> sqlite3.Row | None:
    return conn.execute(
        "select status, started_at from turn_usage where session_id=? and completed_at is null "
        "order by started_at desc limit 1", (sid,)).fetchone()


def last_activity_ms(conn: sqlite3.Connection, sid: str) -> int:
    """会话真实活动时间：最后一条消息 / 最后一轮 / 最后一条输入，取最大。
    不用 session.time_updated——标题更新、界面刷新都会碰它，会把旧会话算成"刚刚活跃"。"""
    candidates = []
    row = conn.execute("select max(time_created) t from message where session_id=?", (sid,)).fetchone()
    if row and row["t"]:
        candidates.append(int(row["t"]))
    row = conn.execute("select max(started_at) t from turn_usage where session_id=?", (sid,)).fetchone()
    if row and row["t"]:
        candidates.append(int(row["t"]))
    row = conn.execute("select max(time_created) t from session_input where session_id=?", (sid,)).fetchone()
    if row and row["t"]:
        candidates.append(int(row["t"]))
    return max(candidates) if candidates else 0


def superseded_by_fork(conn: sqlite3.Connection, sid: str, activity: int) -> bool:
    """本会话有更晚活跃的子会话（fork）时不再打扰：工作已经在新分支继续。
    subagent 子会话（id 前缀 sess_subagent_）是执行单元，不是 fork，不能据此跳过父会话。"""
    row = conn.execute(
        "select max(time_updated) t from session where parent_id=? and time_deleted is null "
        "and id not like 'sess_subagent_%'", (sid,)).fetchone()
    return bool(row and row["t"] and int(row["t"]) > activity)


def pending_todos(conn: sqlite3.Connection, sid: str) -> list[str]:
    rows = conn.execute(
        "select content, status from todo where session_id=? and status<>'completed' "
        "order by position", (sid,)).fetchall()
    return [f"{row['content']}（{row['status']}）" for row in rows]


def stuck_inputs(conn: sqlite3.Connection, sid: str, older_than_ms: int) -> int:
    row = conn.execute(
        "select count(*) c from session_input where session_id=? and status='admitted' "
        "and time_created<?", (sid, older_than_ms)).fetchone()
    return int(row["c"])


def marker_hits(text: str) -> list[str]:
    return [m for m in PENDING_MARKERS if m in text]


def scan(conn: sqlite3.Connection, args: argparse.Namespace) -> list[dict[str, Any]]:
    cutoff = now_ms() - args.window_hours * 3600_000
    stale_before = now_ms() - args.min_idle_min * 60_000
    sessions = conn.execute(
        "select id, title, time_updated, last_outcome from session "
        "where directory=? and parent_id is null and time_archived is null and time_deleted is null "
        "and time_updated>=? order by time_updated desc",
        (WORKSPACE, cutoff)).fetchall()
    found: list[dict[str, Any]] = []
    for row in sessions:
        sid = row["id"]
        if args.only and sid != args.only:
            continue
        if open_turn(conn, sid) is not None:
            continue  # 正在跑，不发
        last_activity = last_activity_ms(conn, sid)
        if not last_activity or last_activity > stale_before:
            continue
        if superseded_by_fork(conn, sid, last_activity):
            continue  # 工作已挪到更新的 fork 会话，不打扰旧分支
        text = last_text(conn, sid, limit=1)
        closed = any(m in text for m in CLOSED_MARKERS)
        need = NEED_MARKER in text and not closed
        if closed and not need:
            continue
        todos = pending_todos(conn, sid)
        hits = marker_hits(text)
        stuck = stuck_inputs(conn, sid, stale_before)
        if not (todos or hits or stuck or need):
            continue
        reasons = []
        if need:
            reasons.append("会话主动请求主控交互（" + NEED_MARKER + "）")
        if todos:
            reasons.append("待办未完成：" + "；".join(todos[:3]))
        if hits:
            reasons.append("最后回复出现待办措辞：" + "、".join(hits[:4]))
        if stuck:
            reasons.append(f"有 {stuck} 条已受理但未消费的输入")
        snippet = " ".join(text.split())[-160:]
        found.append({
            "session_id": sid,
            "title": row["title"] or "",
            "idle_min": int((now_ms() - last_activity) / 60_000),
            "last_outcome": row["last_outcome"],
            "reasons": reasons,
            "recent_text": snippet,
        })
    return found


def nudge_prompt(item: dict[str, Any]) -> str:
    reasons = "；".join(item["reasons"])
    return (
        "[自动收口看板] 本会话有未收口项：" + reasons + "。\n"
        "请直接继续完成剩余工作，不要因为模型自身的不确定而停下；"
        "若确实被用户决策阻塞，只回复一个具体问题。\n"
        "完成或已确认收口后，回复一行：已收口：<一条可核对的证据>。"
    )


def resume_running(sid: str) -> bool:
    """同一会话已有 resume 进程在跑时不要再生一个。
    AGENTS §10：并发投递会让同一会话同时跑两回合、互相覆盖文件（2026-12-12 实测
    发生过 orchestrator 的重复回合 reset 掉他人未提交改动）。"""
    needle = sid.encode()
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            argv = Path(f"/proc/{name}/cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if b"--resume" in argv and needle in argv:
            return True
    return False


def send_prompt(sid: str, prompt: str, args: argparse.Namespace) -> dict[str, Any]:
    """异步投递：spawn 一个 CLI 回合后立即返回。
    CLI 回合可能跑几分钟，同步等待会把看板 service 拖到 timeout（曾发生 05:17 卡 15 分钟）。
    返回值只代表"已 spawn"，实际结果看 outbox 日志；会话侧仍会收到 user 消息。"""
    if resume_running(sid):
        return {"ok": False, "pid": None, "elapsed": 0,
                "response": "skip: same session already has a running resume"}
    OUTBOX.mkdir(parents=True, exist_ok=True)
    log = OUTBOX / f"{sid}-{int(time.time() * 1000)}.log"
    cmd = [ZCODE_BIN, "--cwd", WORKSPACE, "--resume", sid,
           "-p", prompt, "--mode", "yolo", "--json"]
    with log.open("wb") as fh:
        proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT,
                                env=provider_env(), start_new_session=True, close_fds=True)
    return {"ok": True, "pid": proc.pid, "elapsed": 0, "response": f"async log {log}"}


def send_nudge(item: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    return send_prompt(item["session_id"], nudge_prompt(item), args)


def last_user_text(conn: sqlite3.Connection, sid: str) -> str:
    row = conn.execute(
        "select id from message where session_id=? and json_extract(data,'$.role')='user' "
        "order by time_created desc limit 1", (sid,)).fetchone()
    if not row:
        return ""
    chunks = []
    for part in conn.execute("select data from part where message_id=? and "
                             "json_extract(data,'$.type')='text'", (row["id"],)).fetchall():
        try:
            chunks.append(str(json.loads(part["data"]).get("text") or ""))
        except ValueError:
            continue
    return "\n".join(chunks)


def notify_target(conn: sqlite3.Connection, exclude: set[str]) -> str:
    """挑用户最近在用的 top-level 会话：最后一条 user 消息最新的那个。
    看板自己投递的提示（[自动收口看板]/[收口看板]）不算用户消息，避免自己汇报给自己。"""
    rows = conn.execute(
        "select s.id, max(m.time_created) t from session s join message m on m.session_id=s.id "
        "where s.directory=? and s.parent_id is null and s.time_archived is null "
        "and s.time_deleted is null and json_extract(m.data,'$.role')='user' "
        "group by s.id order by t desc limit 12", (WORKSPACE,)).fetchall()
    for row in rows:
        sid = row["id"]
        if sid in exclude or open_turn(conn, sid) is not None:
            continue
        if last_user_text(conn, sid).lstrip().startswith(("[自动收口看板]", "[收口看板]")):
            continue
        return sid
    return ""


def report_prompt(done: list[dict[str, Any]], open_items: list[dict[str, Any]]) -> str:
    lines = ["[收口看板] 以下是最终结果。请先向用户陈述这份结果；"
             "若用户此前明确布置了后续编排（例如启动新的测试/修复会话），按该指令继续；"
             "否则不要修改任何文件、不要调用工具。", ""]
    if done:
        lines.append("已完成：")
        for item in done:
            lines.append(f"- {item['title'] or item['session_id']}：{item['evidence']}")
    if open_items:
        lines.append("仍未收口：")
        for item in open_items:
            lines.append(f"- {item['title'] or item['session_id']}：{'；'.join(item['reasons'])}")
    return "\n".join(lines)


def orchestrator_session() -> str:
    env = os.environ.get("KUNYU_ORCHESTRATOR_SESSION", "")
    if env:
        return env
    try:
        return ORCH_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def alert_prompt(item: dict[str, Any]) -> str:
    return (
        "[会话告警] 有一个会话提前停了："
        f"{item['title'] or item['session_id']}（{item['session_id']}）。\n"
        "判定原因：" + "；".join(item["reasons"]) + "\n"
        f"最后一段输出：{item['recent_text']}\n\n"
        "已自动给它回推了一条「继续完成」的指令。"
        "若它需要方向、决策或资源，请用 SendToSession 与它交互；"
        "不需要的话，只需向用户说明一句即可，不要改文件。"
    )


def text_hash(text: str) -> str:
    return hashlib.sha1(" ".join(text.split()).encode("utf-8", "ignore")).hexdigest()


def drain_inbox(conn: sqlite3.Connection, args: argparse.Namespace) -> list[dict[str, Any]]:
    """会话主动投递的文件通知：/var/lib/kunyu-orchestrator/inbox/*。
    一个 tick 只发一条聚合消息，避免一次 spawn 多个回合；送达后整体移到 delivered/。"""
    orch = orchestrator_session()
    done: list[dict[str, Any]] = []
    if not orch or open_turn(conn, orch) is not None or not INBOX_DIR.is_dir():
        return done
    files = sorted(p for p in INBOX_DIR.iterdir() if p.is_file() and not p.name.startswith("."))
    if not files:
        return done
    chunks = []
    for path in files[:6]:
        try:
            chunks.append(f"### {path.name}\n{path.read_text(encoding='utf-8')[:700]}")
        except OSError:
            continue
    if not chunks:
        return done
    prompt = ("[会话文件通知]\n" + "\n\n".join(chunks) +
              "\n\n请判断是否需要与对应会话交互：需要方向/决策就 SendToSession 回它；"
              "否则向用户简要说明一句即可。")
    result = send_prompt(orch, prompt, args)
    for path in files[:6]:
        append_decision({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": "inbox",
                         "file": path.name, "ok": result["ok"],
                         "response": result.get("response", "")})
        done.append({"file": path.name, "ok": result["ok"]})
        if result["ok"]:
            delivered = INBOX_DIR / "delivered"
            delivered.mkdir(parents=True, exist_ok=True)
            path.replace(delivered / path.name)
    return done


def completion_items(conn: sqlite3.Connection, state: dict[str, Any],
                     args: argparse.Namespace) -> list[dict[str, Any]]:
    """检测刚说“已收口/全部完成”的会话；同一段文本只通知一次。"""
    now = now_ms()
    cutoff = now - args.window_hours * 3600_000
    rows = conn.execute(
        "select id, title from session where directory=? and parent_id is null "
        "and time_archived is null and time_deleted is null and time_updated>=? "
        "order by time_updated desc", (WORKSPACE, cutoff)).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        sid = row["id"]
        if args.only and sid != args.only:
            continue
        if open_turn(conn, sid) is not None:
            continue
        text = last_text(conn, sid, limit=1)
        if not any(m in text for m in CLOSED_MARKERS):
            continue
        h = text_hash(text)
        entry = state["sessions"].get(sid) or {}
        if entry.get("notified_hash") == h:
            continue
        activity = last_activity_ms(conn, sid)
        if not entry and activity and now - activity > 30 * 60_000:
            state["sessions"].setdefault(sid, {})["notified_hash"] = h
            continue
        out.append({"session_id": sid, "title": row["title"] or "",
                    "hash": h, "snip": " ".join(text.split())[-160:]})
    return out


def completion_prompt(item: dict[str, Any]) -> str:
    return (
        "[会话完成] " + (item["title"] or item["session_id"]) + f"（{item['session_id']}）刚收口。\n"
        "最后一段输出：" + item["snip"] + "\n\n"
        "请判断是否需要接续/验收：需要就 SendToSession 与它交互；"
        "不需要就向用户简报一句，不要改文件。"
    )


def completion_digest(items: list[dict[str, Any]]) -> str:
    lines = ["[会话完成] 以下会话刚收口："]
    for item in items[:6]:
        lines.append(f"- {item['title'] or item['session_id']}：{item['snip']}")
    lines.append("请判断是否需要接续/验收：需要就 SendToSession 与它们交互；"
                 "不需要就向用户简报一句，不要改文件。")
    return "\n".join(lines)


def state_for(state: dict[str, Any], sid: str) -> dict[str, Any]:
    entry = state["sessions"].setdefault(sid, {"last_nudge_ms": 0, "day": "", "count": 0})
    day = time.strftime("%Y-%m-%d")
    if entry.get("day") != day:
        entry.update(day=day, count=0)
    return entry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="真的投递继续指令（默认只扫不发）")
    parser.add_argument("--list", action="store_true", help="只打印扫描结果")
    parser.add_argument("--dry-run", action="store_true", help="扫描并打印将发送的内容")
    parser.add_argument("--only", default="", help="只处理指定 session id")
    parser.add_argument("--max-nudges", type=int, default=1, help="每轮最多发送条数")
    parser.add_argument("--min-idle-min", type=int, default=10)
    parser.add_argument("--cooldown-min", type=int, default=30)
    parser.add_argument("--daily-cap", type=int, default=3)
    parser.add_argument("--window-hours", type=int, default=2,
                        help="只看最近 N 小时活跃的会话；更早的视为历史/已放弃，不打扰")
    parser.add_argument("--send-timeout", type=int, default=600)
    parser.add_argument("--no-notify", action="store_true", help="不向用户会话推送最终结果")
    parser.add_argument("--notify-session", default="", help="指定汇报到哪个会话；默认取用户最近在用的")
    parser.add_argument("--report-cooldown-min", type=int, default=30, help="两次汇报最小间隔")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    conn = connect()
    items = scan(conn, args)
    state = load_state()
    busy, busy_source = meeting_running()
    sent = 0
    alerts_sent = 0
    results = []
    for item in items:
        entry = state_for(state, item["session_id"])
        newly = bool(args.apply and not entry.get("flag_notified"))
        if args.apply:
            entry.update(title=item["title"], reasons=item["reasons"], unfinished=True)
        skip = ""
        if HOLD.exists():
            skip = "发布 HOLD 生效"
        elif busy:
            skip = f"会议进行中（{busy_source}）"
        elif not args.apply and not (args.list or args.dry_run):
            skip = "未加 --apply"
        elif sent >= args.max_nudges:
            skip = "达到本轮发送上限"
        elif entry.get("last_nudge_ms", 0) > now_ms() - args.cooldown_min * 60_000:
            skip = "冷却中"
        elif entry.get("count", 0) >= args.daily_cap:
            skip = "达到当日上限"
        record = {**item, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "skip": skip, "sent": False}
        if not skip and args.apply:
            result = send_nudge(item, args)
            record.update(sent=result["ok"], send=result, prompt=nudge_prompt(item))
            if result["ok"]:
                entry.update(last_nudge_ms=now_ms(), count=entry.get("count", 0) + 1)
                sent += 1
        # 会话刚被判定"提前停了"时，主动通知主控会话，让它决定是否与该会话交互。
        if newly and args.apply and alerts_sent == 0:
            orch = orchestrator_session()
            if (orch and orch != item["session_id"] and open_turn(conn, orch) is None
                    and now_ms() - int(entry.get("alerted_ms", 0)) >= ALERT_COOLDOWN_MS):
                alert = send_prompt(orch, alert_prompt(item), args)
                record.update(alert_sent=alert["ok"], alert=alert)
                if alert["ok"]:
                    entry["alerted_ms"] = now_ms()
                    entry["flag_notified"] = True
                    alerts_sent += 1
                    append_decision({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": "alert",
                                     "item": {k: item[k] for k in ("session_id", "title", "reasons")},
                                     "alert": alert})
        results.append(record)
        append_decision(record)

    # 收口检测：上一轮记为未收口的会话，这一轮不再出现 → 认为已结束，攒成一条"最终结果"。
    current = {item["session_id"] for item in items}
    settled = []
    if args.apply:
        for sid, entry in state["sessions"].items():
            if not entry.get("unfinished") or sid in current:
                continue
            text = last_text(conn, sid, limit=1)
            closed_line = next((ln.strip() for ln in text.splitlines()
                                if any(m in ln for m in CLOSED_MARKERS)), "")
            if not closed_line and pending_todos(conn, sid):
                continue  # 只是暂时扫不到，仍算未收口
            entry["unfinished"] = False
            entry["flag_notified"] = False
            entry["resolved_ms"] = now_ms()
            settled.append({"session_id": sid, "title": entry.get("title", ""),
                            "evidence": closed_line or "已无未完成待办"})

    # 文件通知 + 独立完成通知（覆盖“会话做完了但从未被标记未收口”的情况）。
    inbox: list[dict[str, Any]] = []
    completion: list[dict[str, Any]] = []
    if args.apply:
        inbox = drain_inbox(conn, args)
        settled_ids = {s["session_id"] for s in settled}
        candidates = []
        for c in completion_items(conn, state, args):
            entry = state_for(state, c["session_id"])
            if c["session_id"] in settled_ids:
                entry["notified_hash"] = c["hash"]  # 已由收口报告覆盖，不重复打扰
                continue
            if now_ms() - int(entry.get("last_notify_ms", 0)) < 5 * 60_000:
                continue
            candidates.append(c)
        orch = orchestrator_session()
        if candidates and orch and open_turn(conn, orch) is None:
            result = send_prompt(orch, completion_digest(candidates), args)
            if result["ok"]:
                for c in candidates:
                    entry = state_for(state, c["session_id"])
                    entry["notified_hash"] = c["hash"]
                    entry["last_notify_ms"] = now_ms()
                    completion.append({"session_id": c["session_id"], "ok": True})
            append_decision({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": "completion",
                             "items": [{"session_id": c["session_id"], "title": c["title"]}
                                       for c in candidates],
                             "ok": result["ok"], "response": result.get("response", "")})

    open_items = [{"session_id": i["session_id"], "title": i["title"], "reasons": i["reasons"]} for i in items]
    state.setdefault("pending_reports", []).extend(settled)

    report = None
    if not args.no_notify and args.apply and state["pending_reports"] and not busy and not HOLD.exists():
        if now_ms() - int(state.get("last_report_ms", 0)) >= args.report_cooldown_min * 60_000:
            target = args.notify_session or notify_target(conn, {i["session_id"] for i in items})
            if target:
                done = [r for r in state["pending_reports"] if r.get("evidence")]
                blocked = [i for i in items if state_for(state, i["session_id"]).get("count", 0) >= args.daily_cap]
                prompt = report_prompt(done, blocked)
                result = send_prompt(target, prompt, args)
                report = {"target": target, "ok": result["ok"], "response": result.get("response", "")}
                if result["ok"]:
                    state["pending_reports"] = []
                    state["last_report_ms"] = now_ms()
                append_decision({"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                 "kind": "report", "report": report})
    save_state(state)

    if args.json:
        print(json.dumps({"busy": busy, "busy_source": busy_source, "sent": sent,
                          "items": results, "settled": settled, "report": report},
                         ensure_ascii=False, indent=1))
        return 0
    print(f"扫描 {len(items)} 条未收口会话；会议{'进行中' if busy else '空闲'}；已发送 {sent} 条；"
          f"本轮收口 {len(settled)} 条；汇报{'已推送' if report and report['ok'] else '未推送'}")
    for r in results:
        print(f"- {r['session_id']} {r['title']} idle={r['idle_min']}min "
              f"{'SENT' if r['sent'] else ('SKIP ' + r['skip'] if r['skip'] else 'DRY-RUN')}")
        print("  原因：" + "；".join(r["reasons"]))
        if args.dry_run and not r["skip"]:
            print("  将发送：" + nudge_prompt(r).replace("\n", " / "))
    for s in settled:
        print(f"  已收口：{s['title'] or s['session_id']} — {s['evidence']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
