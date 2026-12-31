#!/usr/bin/python3
"""定期从 GitHub 远端拉取 main 并重启 8010（kunyu-app.service）。

设计约束（与 AGENTS.md §2/§8 一致）：
- 只做 fast-forward：本地有未推送提交（ahead/diverged）时不动，交给人处理。
- 工作树有已跟踪文件的改动时不拉取，避免覆盖他人正在改的东西。
- 与发布代理/分支看门狗共用 /root/kunyu-release/lock，同一时间只允许一个重启者。
- 会议进行中、正在跑门禁、舞台页正被人看着时不重启，下一轮再试。
- 重启失败或 host/status 未就绪：先设发布 HOLD，安全回滚一次，验证恢复；人工检查后再解除 HOLD。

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

sys.path.insert(0, str(ROOT))
from scripts import restart_gate  # noqa: E402  (single idle predicate + queue, #190)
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


def current_branch() -> str:
    return git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def worktree_clean() -> bool:
    res = git("status", "--porcelain", "--untracked-files=no")
    return res.returncode == 0 and not res.stdout.strip()


def api(path: str) -> dict:
    ctx = ssl._create_unverified_context()
    with urllib.request.urlopen(API + path, timeout=5, context=ctx) as resp:
        doc = json.load(resp)
    if doc.get("code") != 0 or not isinstance(doc.get("data"), dict):
        raise ValueError("invalid api payload: " + path)
    return doc["data"]


def blocker() -> str | None:
    """返回不重启的原因；None 表示可以安全重启。

    The predicate lives in ``scripts/restart_gate.py`` so every restart driver
    shares one implementation (#190). ``api`` and ``EXTERNAL_GATES`` are passed
    through so the existing tests keep patching this module.
    """
    return restart_gate.busy_reason(api_fn=api, gates=EXTERNAL_GATES)


def _hold_present() -> bool:
    return (RELEASE_DIR / "HOLD").exists()


def _meeting_blocker(force: bool = False) -> str | None:
    """Check the latest real meeting/stage state; unknown always blocks.

    ``--force`` may skip advisory "someone is watching / gate is running"
    reasons, but never HOLD, an active meeting, or an unreachable API.
    """
    try:
        why = blocker()
    except Exception as exc:
        return f"safety state unavailable: {type(exc).__name__}"
    if not why:
        return None
    if force and (
            why in ("stage page visible", "stage media connected")
            or why.startswith("gate running")):
        return None
    return why


def _safety_blocker(force: bool = False) -> str | None:
    if _hold_present():
        return "release HOLD present"
    why = _meeting_blocker(force=force)
    if why:
        return why
    # A human may create HOLD while blocker() is waiting on the API.
    return "release HOLD present" if _hold_present() else None


def _state_changed(expected_head: str) -> str | None:
    if current_branch() != BRANCH:
        return f"not on {BRANCH}"
    if head() != expected_head:
        return "working HEAD changed"
    if not worktree_clean():
        return "worktree or index changed"
    return None


def _acquire_lock():
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    fp = (RELEASE_DIR / "lock").open("a")
    try:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fp.close()
        return None
    return fp


def _release_lock(fp) -> None:
    if fp is None:
        return
    try:
        fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
    finally:
        fp.close()


def health_ok(deadline: float) -> bool:
    while time.time() < deadline:
        try:
            status = api("host/status")
            if (type(status.get("running")) is bool
                    and (status.get("brain") is None or isinstance(status["brain"], dict))):
                return True
        except Exception:
            pass
        time.sleep(2)
    return False


def save_state(*, filename="last.json", **fields) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / filename
    data = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **fields}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp, path)


def restart_healthy() -> bool:
    try:
        result = subprocess.run(["systemctl", "restart", SERVICE], check=False,
                                timeout=max(120, HEALTH_TIMEOUT))
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"restart failed: {type(exc).__name__}", flush=True)
        return False
    return result.returncode == 0 and health_ok(time.time() + HEALTH_TIMEOUT)


def restart_and_check(previous: str, target: str, revision: str,
                      force: bool = False) -> int:
    # Re-check the latest safety state and Git state right before restarting.
    why = _safety_blocker(force)
    if not why:
        why = _state_changed(target)
    if why:
        print(f"activation deferred: {why}", flush=True)
        save_state(result="activation-deferred", previous=previous, head=head(),
                   attempted=target, reason=why)
        return 0

    print(f"restart {SERVICE} {previous[:10]} -> {target[:10]}", flush=True)
    if restart_healthy():
        (ROOT / "VERSION").write_text(target + "\n")
        save_state(result="updated", previous=previous, head=target, revision=revision)
        print(f"ok: 8010 healthy at {target[:10]}", flush=True)
        restart_gate.record(source="git-sync",
                            reason=f"deploy {previous[:10]} -> {target[:10]}",
                            ok=True, head=target,
                            log_path=RELEASE_DIR / "restarts.jsonl")
        # The deploy restart satisfies any queued branch-watch request.
        restart_gate.clear_pending()
        return 0

    # The timer executes this script from the working tree. Restoring an
    # older checkout can also restore older timer code, so use the HOLD file
    # already respected by both deployment owners, rather than an in-memory
    # flag or a new convention the rolled-back script might not understand.
    hold = RELEASE_DIR / "HOLD"
    operator_hold = hold.exists()
    if not operator_hold:
        try:
            with hold.open("x") as fp:
                fp.write(f"git-sync: {target} failed restart or health check; inspect before retry\n")
        except FileExistsError:
            operator_hold = True  # someone created it between check and create
    print(f"deployment paused; attempting one rollback to {previous[:10]}", flush=True)

    # Never overwrite a concurrent edit or a HEAD another owner moved, and
    # never issue the recovery restart unless the latest safety state is idle.
    why = None
    if operator_hold:
        why = "release HOLD present"
    else:
        why = _meeting_blocker(force=False)
    if not why and current_branch() != BRANCH:
        why = f"not on {BRANCH}"
    if not why and head() != target:
        why = "working HEAD changed"
    if not why and not worktree_clean():
        why = "worktree or index changed"
    if not why:
        reset = git("reset", "--keep", previous)
        if reset.returncode != 0:
            why = "worktree could not be restored without overwriting changes"
        elif head() != previous:
            why = "HEAD did not return to previous release"
    if not why:
        why = _meeting_blocker(force=False)
    if not why:
        if not restart_healthy():
            why = "previous release failed restart or health check"
        else:
            (ROOT / "VERSION").write_text(previous + "\n")

    result = "rollback-failed" if why else "rollback"
    fields = dict(result=result, previous=previous, head=head(), attempted=target)
    if why:
        fields["reason"] = why
        print(f"!! recovery not verified: {why}", flush=True)
    else:
        print("rolled back and healthy", flush=True)
    restart_gate.record(source="git-sync",
                        reason=f"deploy {previous[:10]} -> {target[:10]} ({result})",
                        ok=why is None, head=head(),
                        log_path=RELEASE_DIR / "restarts.jsonl",
                        extra={"attempted": target, "error": why or ""})
    save_state(filename="last-recovery.json", **fields)  # survives subsequent HOLD ticks
    save_state(**fields)
    print(f"inspect {SERVICE} and last-recovery.json before lifting {hold}", flush=True)
    return 1


def _consume_queued(current: str, force: bool) -> int:
    lock = _acquire_lock()
    if lock is None:
        print("deferred: another restart owner is running (release agent)", flush=True)
        save_state(result="deferred", reason="lock busy", head=current)
        return 0
    try:
        why = _safety_blocker(force)
        if why:
            print(f"deferred: {why}", flush=True)
            save_state(result="deferred", reason=why, head=current)
            return 0
        if subprocess.run(["systemctl", "is-active", "--quiet", SERVICE]).returncode != 0:
            print("deferred: service not active", flush=True)
            save_state(result="deferred", reason="service inactive", head=current)
            return 0
        changed = _state_changed(current)
        if changed:
            print(f"deferred: {changed}", flush=True)
            save_state(result="deferred", reason=changed, head=current)
            return 0
        applied = restart_gate.consume(
            locked=True, api_fn=api, log_path=RELEASE_DIR / "restarts.jsonl")
        if applied and applied.get("status") == "ok":
            print(f"queued restart applied: {applied.get('request')}", flush=True)
            save_state(result="restarted", head=current,
                       reason=applied["request"].get("reason"))
            return 0
        if applied and applied.get("status") == "failed":
            print(f"queued restart failed: {applied.get('reason')}", flush=True)
            save_state(result="restart-failed", head=current,
                       reason=applied.get("reason"))
            return 1
        if applied:
            why = applied.get("reason") or applied.get("status")
            print(f"deferred: {why}", flush=True)
            save_state(result="deferred", reason=why, head=current)
            return 0
        print(f"up to date at {current[:10]}", flush=True)
        save_state(result="noop", head=current)
        return 0
    finally:
        _release_lock(lock)


def run(dry_run: bool, force: bool) -> int:
    if _hold_present():
        print("skip: release HOLD present", flush=True)
        if not dry_run:
            save_state(result="hold")
        return 0
    if current_branch() != BRANCH:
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
        if dry_run:
            print(f"up to date at {current[:10]} (dry-run; queued restart untouched)",
                  flush=True)
            return 0
        return _consume_queued(current, force)

    local_newer = git("merge-base", "--is-ancestor", current, target).returncode != 0
    if local_newer:
        print(f"skip: local {current[:10]} is not an ancestor of {REMOTE}/{BRANCH} "
              f"{target[:10]} (unpushed or diverged commits)", flush=True)
        if not dry_run:
            save_state(result="diverged", head=current, remote=target)
        return 0

    log = git("log", "--oneline", f"{current}..{target}").stdout.strip()
    print(f"new commits on {REMOTE}/{BRANCH}: {len(log.splitlines())}\n{log[:800]}", flush=True)
    if dry_run:
        print("dry-run: would ff-merge and restart", flush=True)
        return 0

    lock = _acquire_lock()
    if lock is None:
        print("deferred: another restart owner is running (release agent)", flush=True)
        save_state(result="deferred", reason="lock busy", head=current, remote=target)
        return 0
    try:
        if subprocess.run(["systemctl", "is-active", "--quiet", SERVICE]).returncode != 0:
            print("deferred: service not active", flush=True)
            save_state(result="deferred", reason="service inactive", head=current, remote=target)
            return 0
        why = _safety_blocker(force)
        if why:
            print(f"deferred: {why}", flush=True)
            save_state(result="deferred", reason=why, head=current, remote=target)
            return 0
        changed = _state_changed(current)
        if changed:
            print(f"deferred: {changed}", flush=True)
            save_state(result="deferred", reason=changed, head=current, remote=target)
            return 0
        merged = git("merge", "--ff-only", target)
        if merged.returncode != 0:
            print(f"skip: ff merge failed: {merged.stderr.strip()[:200]}", flush=True)
            save_state(result="merge-failed", head=current, remote=target)
            return 0
        revision = git("rev-list", "--count", f"{current}..{target}").stdout.strip()
        why = _safety_blocker(force)
        if not why:
            why = _state_changed(target)
        if why:
            print(f"activation deferred after merge: {why}", flush=True)
            save_state(result="activation-deferred", previous=current, head=head(),
                       attempted=target, reason=why)
            return 0
        return restart_and_check(current, target, revision, force=force)
    finally:
        _release_lock(lock)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="只 fetch 并报告，不合并、不重启")
    ap.add_argument("--force", action="store_true",
                    help="忽略“有人在看画面/门禁运行中”等保护，立即部署（HOLD/会议/未知仍阻止）")
    args = ap.parse_args()
    return run(args.dry_run, args.force)


if __name__ == "__main__":
    raise SystemExit(main())
