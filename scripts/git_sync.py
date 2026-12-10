#!/usr/bin/python3
"""定期从 GitHub 远端拉取 main 并重启 8010（kunyu-app.service）。

设计约束（与 AGENTS.md §2/§8 一致）：
- 只做 fast-forward：本地有未推送提交（ahead/diverged）时不动，交给人处理。
- 工作树有已跟踪文件的改动时不拉取，避免覆盖他人正在改的东西。
- 与发布代理/分支看门狗共用 /root/kunyu-release/lock，同一时间只允许一个重启者。
- 会议进行中、正在跑门禁、舞台页正被人看着时不重启，下一轮再试。
- 重启后轮询 /api/host/status；失败则回滚到拉取前的提交并再次重启。

用法：
  python3 -I scripts/git_sync.py             # 正常一轮（timer 调用）
  python3 -I scripts/git_sync.py --dry-run   # 只 fetch + 报告，不 merge/不重启
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REMOTE = os.getenv("KUNYU_GIT_SYNC_REMOTE", "backup")
BRANCH = os.getenv("KUNYU_GIT_SYNC_BRANCH", "main")
SERVICE = os.getenv("KUNYU_GIT_SYNC_SERVICE", "kunyu-app.service")
RELEASE_DIR = Path(os.getenv("KUNYU_RELEASE_STATE_DIR", "/root/kunyu-release"))
STATE_DIR = Path(os.getenv("KUNYU_GIT_SYNC_STATE_DIR", "/var/lib/kunyu-git-sync"))
API = os.getenv("KUNYU_GIT_SYNC_API", "https://127.0.0.1:8010/api/")
HEALTH_TIMEOUT = int(os.getenv("KUNYU_GIT_SYNC_HEALTH_TIMEOUT", "60"))
# 已安装的远端仓库可能没有 origin；pull 走 backup（ssh alias github-kunyu）。
EXTERNAL_GATES = re.compile(r"optimization_gate\.py|agent_text_gate\.py|stage_acceptance_gate\.py")


def git(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(ROOT), *args],
        capture_output=True, text=True, timeout=timeout,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})


def head() -> str:
    return git("rev-parse", "HEAD").stdout.strip()


def api(path: str) -> dict:
    ctx = ssl._create_unverified_context()
    with urllib.request.urlopen(API + path, timeout=5, context=ctx) as resp:
        doc = json.load(resp)
    if doc.get("code") != 0 or not isinstance(doc.get("data"), dict):
        raise ValueError("invalid api payload: " + path)
    return doc["data"]


def blocker() -> str | None:
    """返回不重启的原因；None 表示可以安全重启。"""
    try:
        host = api("host/status")
        show = api("show/state")
    except Exception as exc:  # 8010 不可达时不动，避免和人工操作/重启撞车
        return f"8010 status unavailable: {exc.__class__.__name__}"
    brain = host.get("brain") or {}
    if host.get("running"):
        return "meeting active"
    if brain.get("state") in ("discussing", "closing"):
        return f"brain {brain['state']}"
    meeting = (show.get("meeting") or {})
    if meeting.get("running"):
        return "show meeting active"
    viewport = (show.get("stage") or {}).get("viewport") or {}
    if viewport.get("visible"):
        return "stage page visible"
    for line in subprocess.run(["ps", "-eo", "args="], capture_output=True, text=True).stdout.splitlines():
        if EXTERNAL_GATES.search(line) and "git_sync.py" not in line:
            return "gate running: " + line.strip()[:80]
    return None


def health_ok(deadline: float) -> bool:
    while time.time() < deadline:
        try:
            api("host/status")
            return True
        except Exception:
            time.sleep(2)
    return False


def save_state(**fields) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / "last.json"
    data = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **fields}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp, path)


def restart_and_check(previous: str, target: str, revision: str) -> int:
    print(f"restart {SERVICE} {previous[:10]} -> {target[:10]}", flush=True)
    subprocess.run(["systemctl", "restart", SERVICE], check=True)
    if health_ok(time.time() + HEALTH_TIMEOUT):
        (ROOT / "VERSION").write_text(target + "\n")
        save_state(result="updated", previous=previous, head=target, revision=revision)
        print(f"ok: 8010 healthy at {target[:10]}", flush=True)
        return 0
    print(f"health check failed; rolling back to {previous[:10]}", flush=True)
    subprocess.run(["git", "-C", str(ROOT), "reset", "--hard", previous], check=True)
    subprocess.run(["systemctl", "restart", SERVICE], check=False)
    (ROOT / "VERSION").write_text(previous + "\n")
    save_state(result="rollback", previous=previous, head=previous, attempted=target)
    print("rolled back", flush=True)
    return 1


def run(dry_run: bool, force: bool) -> int:
    if (RELEASE_DIR / "HOLD").exists():
        print("skip: release HOLD present", flush=True)
        save_state(result="hold")
        return 0
    if git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() != BRANCH:
        print(f"skip: not on {BRANCH}", flush=True)
        return 0
    dirty = git("status", "--porcelain", "--untracked-files=no").stdout.strip()
    if dirty and not dry_run:
        paths = len(dirty.splitlines())
        print(f"skip: working tree has local changes ({paths} paths)", flush=True)
        save_state(result="dirty", head=head(), paths=paths)
        return 0

    fetch = git("fetch", "--no-tags", "--prune", "--no-write-fetch-head", REMOTE, BRANCH)
    if fetch.returncode != 0:
        print(f"skip: fetch {REMOTE} failed: {fetch.stderr.strip()[:200]}", flush=True)
        return 0
    target = git("rev-parse", f"refs/remotes/{REMOTE}/{BRANCH}").stdout.strip()
    current = head()
    if target == current:
        print(f"up to date at {current[:10]}", flush=True)
        save_state(result="noop", head=current)
        return 0

    local_newer = git("merge-base", "--is-ancestor", current, target).returncode != 0
    if local_newer:
        print(f"skip: local {current[:10]} is not an ancestor of {REMOTE}/{BRANCH} "
              f"{target[:10]} (unpushed or diverged commits)", flush=True)
        save_state(result="diverged", head=current, remote=target)
        return 0

    log = git("log", "--oneline", f"{current}..{target}").stdout.strip()
    print(f"new commits on {REMOTE}/{BRANCH}: {len(log.splitlines())}\n{log[:800]}", flush=True)
    if dry_run:
        print("dry-run: would ff-merge and restart", flush=True)
        return 0

    with (RELEASE_DIR / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("deferred: another restart owner is running (release agent)", flush=True)
            save_state(result="deferred", reason="lock busy", head=current, remote=target)
            return 0
        if subprocess.run(["systemctl", "is-active", "--quiet", SERVICE]).returncode != 0:
            print("deferred: service not active", flush=True)
            save_state(result="deferred", reason="service inactive", head=current, remote=target)
            return 0
        why = None if force else blocker()
        if why:
            print(f"deferred: {why}", flush=True)
            save_state(result="deferred", reason=why, head=current, remote=target)
            return 0
        merged = git("merge", "--ff-only", f"{REMOTE}/{BRANCH}")
        if merged.returncode != 0:
            print(f"skip: ff merge failed: {merged.stderr.strip()[:200]}", flush=True)
            save_state(result="merge-failed", head=current, remote=target)
            return 0
        revision = git("rev-list", "--count", f"{current}..{target}").stdout.strip()
        return restart_and_check(current, target, revision)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="只 fetch 并报告，不合并、不重启")
    ap.add_argument("--force", action="store_true",
                    help="忽略“有人在看画面/门禁运行中”等保护，立即部署（HOLD 仍生效）")
    args = ap.parse_args()
    return run(args.dry_run, args.force)


if __name__ == "__main__":
    raise SystemExit(main())
