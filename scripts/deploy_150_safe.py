#!/usr/bin/python3
"""Deploy guard for 150: never restart kunyu-app while a meeting is running.

Minimal stdlib-only wrapper around the usual manual deploy sequence:

  cd /root/kunyu-app
  python3 scripts/deploy_150_safe.py            # fetch backup/main, ff-merge, restart
  python3 scripts/deploy_150_safe.py --dry-run  # only fetch + report, no merge/restart
  python3 scripts/deploy_150_safe.py --force    # override meeting/state guard

Exit codes:
  0  deployed (or dry-run plan ok) and host/status healthy
  1  git/restart/health failure
  2  blocked: a meeting is running (nothing fetched/merged/restarted unless
     the merge already happened before the pre-restart re-check)
  3  blocked: /api/show/state unreachable or unparseable (fail-closed)
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SERVICE = "kunyu-app"
DEFAULT_API = "https://127.0.0.1:8010"
DEFAULT_REMOTE = "backup/main"
HEALTH_TIMEOUT = 30.0
HEALTH_INTERVAL = 1.0
RELEASE_DIR = Path(os.getenv("KUNYU_RELEASE_STATE_DIR", "/root/kunyu-release"))
HOLD_FILE = RELEASE_DIR / "HOLD"
LOCK_FILE = RELEASE_DIR / "lock"


def hold_present() -> str | None:
    hold = Path(os.getenv("KUNYU_RELEASE_HOLD_FILE", str(HOLD_FILE)))
    return f"release HOLD present: {hold}" if hold.exists() else None


class DeployLock:
    """Shared flock with git_sync / release_agent so two owners never restart."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path or os.getenv("KUNYU_RELEASE_LOCK_FILE", str(LOCK_FILE)))
        self.fp = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fp = self.path.open("a")
        try:
            fcntl.flock(self.fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.fp.close()
            self.fp = None
            return False
        return True

    def release(self) -> None:
        if self.fp is None:
            return
        try:
            fcntl.flock(self.fp.fileno(), fcntl.LOCK_UN)
        finally:
            self.fp.close()
            self.fp = None


def restart_gate_blocker(api_url: str, force: bool = False) -> str | None:
    if force:
        return None
    try:
        from scripts import restart_gate
        base = api_url.rstrip("/") + "/api/"
        return restart_gate.busy_reason(
            api_fn=lambda path: restart_gate.api(path, base=base))
    except Exception as exc:  # fail-closed
        return f"restart gate unavailable: {type(exc).__name__}"


def parse_state(doc: dict) -> dict:
    """Extract the meeting/lease view from a /api/show/state payload."""
    if not isinstance(doc, dict) or doc.get("code") != 0 or not isinstance(doc.get("data"), dict):
        raise ValueError("invalid show/state payload")
    data = doc["data"]
    meeting = data.get("meeting")
    if not isinstance(meeting, dict) or not isinstance(meeting.get("running"), bool):
        raise ValueError("show/state missing boolean data.meeting.running")
    return {
        "running": meeting["running"],
        "phase": meeting.get("phase"),
        "started_at": meeting.get("started_at"),
        "title": meeting.get("title") or meeting.get("item_title"),
        "lease": data.get("lease"),
    }


def guard_decision(state: dict | None, *, force: bool = False,
                   error: str | None = None) -> tuple[int, str]:
    """Decide whether the deploy may proceed: (exit_code, message).

    0 = allow, 2 = meeting running, 3 = state unavailable (fail-closed).
    ``--force`` overrides both blocks but still reports what it overrode.
    """
    if state is None:
        reason = error or "state unavailable"
        if force:
            return 0, f"force: ignoring unavailable meeting state ({reason})"
        return 3, (f"REFUSING deploy: cannot determine meeting state ({reason}); "
                   "fail-closed. Retry when the API is reachable or pass --force.")
    if not isinstance(state.get("running"), bool):
        if force:
            return 0, "force: ignoring malformed meeting state"
        return 3, "REFUSING deploy: meeting state malformed; fail-closed."
    if state["running"]:
        details = [
            f"phase={state.get('phase')!r}",
            f"started_at={state.get('started_at')!r}",
        ]
        if state.get("title"):
            details.append(f"title={state['title']!r}")
        if state.get("lease"):
            details.append(f"lease={state['lease']}")
        line = "meeting RUNNING (" + ", ".join(details) + ")"
        if force:
            return 0, f"force: overriding guard; {line}"
        return 2, (f"REFUSING deploy: {line}. "
                   "Wait for the meeting to end or pass --force.")
    return 0, f"meeting idle (phase={state.get('phase')!r})"


def _opener() -> urllib.request.OpenerDirector:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    # Empty ProxyHandler ignores HTTP(S)_PROXY env for the local loopback API.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                       urllib.request.HTTPSHandler(context=ctx))


def fetch_meeting_state(api_url: str, timeout: float = 5.0) -> dict:
    url = api_url.rstrip("/") + "/api/show/state"
    with _opener().open(url, timeout=timeout) as resp:
        doc = json.load(resp)
    return parse_state(doc)


def check_guard(api_url: str, *, force: bool = False, label: str = "pre-deploy") -> tuple[int, str]:
    try:
        state = fetch_meeting_state(api_url)
        err = None
    except Exception as exc:  # unreachable, bad HTTP, bad JSON, bad shape
        state = None
        err = f"{type(exc).__name__}: {exc}"
    code, msg = guard_decision(state, force=force, error=err)
    return code, f"[{label}] {msg}"


def run_cmd(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=120)


def git(*args: str) -> subprocess.CompletedProcess:
    return run_cmd(["git", *args])


def head_sha() -> str:
    res = git("rev-parse", "HEAD")
    if res.returncode != 0:
        raise RuntimeError(f"git rev-parse HEAD failed: {res.stderr.strip()}")
    return res.stdout.strip()


def split_remote(value: str) -> tuple[str, str]:
    if "/" in value:
        remote, branch = value.split("/", 1)
    else:
        remote, branch = value, "main"
    if not remote or not branch:
        raise ValueError(f"invalid --remote value: {value!r}")
    return remote, branch


def poll_health(api_url: str, timeout: float = HEALTH_TIMEOUT,
                interval: float = HEALTH_INTERVAL) -> bool:
    url = api_url.rstrip("/") + "/api/host/status"
    deadline = time.monotonic() + timeout
    while True:
        try:
            with _opener().open(url, timeout=5.0) as resp:
                if resp.status == 200:
                    json.load(resp)
                    return True
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


def deploy(api_url: str, remote_arg: str, *, force: bool, dry_run: bool) -> int:
    remote, branch = split_remote(remote_arg)
    ref = f"{remote}/{branch}"

    hold = hold_present()
    if hold:
        print(f"REFUSING deploy: {hold}", flush=True)
        return 2

    # 1. Pre-deploy guard: nothing touches git or systemctl when blocked.
    code, msg = check_guard(api_url, force=force, label="pre-deploy")
    print(msg, flush=True)
    if code != 0:
        return code
    why = restart_gate_blocker(api_url, force=force)
    if why:
        print(f"[pre-deploy] REFUSING deploy: {why}", flush=True)
        return 2

    lock = DeployLock()
    if not dry_run and not lock.acquire():
        print("error: another restart owner holds the shared lock", flush=True)
        return 1
    try:
        return _deploy_locked(api_url, remote, ref, force=force, dry_run=dry_run)
    finally:
        if not dry_run:
            lock.release()


def _deploy_locked(api_url: str, remote: str, ref: str, *, force: bool,
                   dry_run: bool) -> int:
    try:
        old_head = head_sha()
    except RuntimeError as exc:
        print(f"error: {exc}", flush=True)
        return 1

    status = git("status", "--porcelain", "--untracked-files=no")
    if status.returncode != 0 or status.stdout.strip():
        print("error: working tree has local changes; refusing to merge", flush=True)
        return 1

    fetched = git("fetch", "-q", remote)
    if fetched.returncode != 0:
        print(f"error: git fetch {remote} failed: {fetched.stderr.strip()}", flush=True)
        return 1

    if dry_run:
        plan = f"would merge --ff-only {ref} and restart {SERVICE}"
        print(f"[dry-run] HEAD={old_head[:10]} {plan}; nothing changed.", flush=True)
        return 0

    merged = git("merge", "--ff-only", ref)
    if merged.returncode != 0:
        out = (merged.stderr or merged.stdout).strip()
        print(f"error: git merge --ff-only {ref} failed: {out}", flush=True)
        return 1
    new_head = head_sha()

    # 2. Re-check immediately before restart (a meeting may have started
    # while git was working), still fail-closed.
    code, msg = check_guard(api_url, force=force, label="pre-restart")
    print(msg, flush=True)
    if code == 0:
        why = restart_gate_blocker(api_url, force=force)
        if why:
            code, msg = 2, f"[pre-restart] REFUSING deploy: {why}"
            print(msg, flush=True)
    if code != 0:
        reverted = ""
        if new_head != old_head and git("reset", "--hard", old_head).returncode == 0:
            reverted = f" (HEAD rolled back to {old_head[:10]})"
        print(f"HEAD now {old_head[:10]} -> {new_head[:10]}, {SERVICE} NOT restarted{reverted}.",
              flush=True)
        return code

    restarted = run_cmd(["systemctl", "restart", SERVICE])
    if restarted.returncode != 0:
        err = (restarted.stderr or "").strip()
        git("reset", "--hard", old_head)
        print(f"error: systemctl restart {SERVICE} failed: {err}; HEAD restored to "
              f"{old_head[:10]}", flush=True)
        return 1

    healthy = poll_health(api_url)
    print(f"HEAD {old_head[:10]} -> {new_head[:10]}", flush=True)
    if healthy:
        print(f"ok: {SERVICE} restarted and {api_url}/api/host/status is HTTP 200 "
              f"at {new_head[:10]}.", flush=True)
        return 0
    rollback = git("reset", "--hard", old_head)
    restart_back = run_cmd(["systemctl", "restart", SERVICE]) if rollback.returncode == 0 else None
    recovered = bool(restart_back and restart_back.returncode == 0
                     and poll_health(api_url, timeout=min(HEALTH_TIMEOUT, 15.0)))
    print(f"error: {SERVICE} restarted but {api_url}/api/host/status not healthy "
          f"within {int(HEALTH_TIMEOUT)}s; rollback to {old_head[:10]} "
          f"{'ok' if recovered else 'FAILED'}.", flush=True)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safe deploy for 150 (meeting-aware guard).")
    parser.add_argument("--remote", default=DEFAULT_REMOTE,
                        help=f"remote/ref to fast-forward to (default: {DEFAULT_REMOTE})")
    parser.add_argument("--force", action="store_true",
                        help="override meeting/state guard (still enforces git fast-forward)")
    parser.add_argument("--dry-run", action="store_true",
                        help="check guard + fetch only; do not merge or restart")
    parser.add_argument("--api-url", default=DEFAULT_API,
                        help=f"local API base URL (default: {DEFAULT_API})")
    args = parser.parse_args(argv)
    try:
        return deploy(args.api_url, args.remote, force=args.force, dry_run=args.dry_run)
    except ValueError as exc:
        print(f"error: {exc}", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
