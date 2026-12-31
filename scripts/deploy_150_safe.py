#!/usr/bin/python3
"""Deploy guard for 150: never restart kunyu-app while a meeting is running.

Minimal stdlib-only wrapper around the usual manual deploy sequence:

  cd /root/kunyu-app
  python3 scripts/deploy_150_safe.py            # fetch backup/main, ff-merge, restart
  python3 scripts/deploy_150_safe.py --dry-run  # only fetch + report, no merge/restart
  python3 scripts/deploy_150_safe.py --force    # kept for CLI compat; never bypasses HOLD/safety

Exit codes:
  0  deployed (or dry-run plan ok) and host/status healthy
  1  git/restart/health failure, lock busy, or rollback failed/skipped
  2  blocked: HOLD present or a meeting/stage/gate is busy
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
RECOVERY_FILENAME = "deploy_150_safe_recovery.json"
_INITIAL_RELEASE_DIR = RELEASE_DIR
_INITIAL_HOLD_FILE = HOLD_FILE
_INITIAL_LOCK_FILE = LOCK_FILE


def _state_dir() -> Path:
    env = os.getenv("KUNYU_RELEASE_STATE_DIR")
    if env:
        return Path(env)
    return Path(RELEASE_DIR)


def _hold_path() -> Path:
    env = os.getenv("KUNYU_RELEASE_HOLD_FILE")
    if env:
        return Path(env)
    if HOLD_FILE != _INITIAL_HOLD_FILE:
        return Path(HOLD_FILE)
    return _state_dir() / "HOLD"


def _lock_path() -> Path:
    env = os.getenv("KUNYU_RELEASE_LOCK_FILE")
    if env:
        return Path(env)
    if LOCK_FILE != _INITIAL_LOCK_FILE:
        return Path(LOCK_FILE)
    hold_env = os.getenv("KUNYU_RELEASE_HOLD_FILE")
    if hold_env:
        return Path(hold_env).parent / "lock"
    if HOLD_FILE != _INITIAL_HOLD_FILE:
        return Path(HOLD_FILE).parent / "lock"
    return _state_dir() / "lock"


def _recovery_path() -> Path:
    return Path(os.getenv(
        "KUNYU_DEPLOY_SAFE_RECOVERY_FILE",
        str(_hold_path().parent / RECOVERY_FILENAME)))


def hold_present() -> str | None:
    hold = _hold_path()
    return f"release HOLD present: {hold}" if hold.exists() else None


def persist_hold(reason: str) -> tuple[bool, str]:
    """Create the release HOLD once; never overwrite an existing operator HOLD."""
    hold = _hold_path()
    try:
        hold.parent.mkdir(parents=True, exist_ok=True)
        with hold.open("x", encoding="utf-8") as fp:
            fp.write(reason.rstrip() + "\n")
        return True, str(hold)
    except FileExistsError:
        return False, str(hold)
    except OSError as exc:
        print(f"warning: could not persist release HOLD {hold}: {exc}", flush=True)
        return False, str(hold)


def write_recovery(fields: dict) -> Path | None:
    """Persist failure/rollback evidence so a failed recovery keeps its details."""
    path = _recovery_path()
    payload = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "service": SERVICE,
        **fields,
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n",
                       encoding="utf-8")
        os.replace(tmp, path)
        return path
    except OSError as exc:
        print(f"warning: could not persist recovery evidence to {path}: {exc}", flush=True)
        return None


def _record_recovery_event(*, ok: bool, reason: str, head: str, extra: dict | None = None) -> None:
    """Best-effort line in restarts.jsonl next to the recovery JSON."""
    try:
        from scripts import restart_gate
        restart_gate.record(
            source="deploy-150-safe", reason=reason, ok=ok, head=head,
            log_path=_hold_path().parent / "restarts.jsonl", extra=extra)
    except Exception:
        pass


class DeployLock:
    """Shared flock with git_sync / release_agent so two owners never restart."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path is not None else _lock_path()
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
    """Return the single idle predicate's reason, failing closed.

    ``force`` is accepted for backward-compatible call sites but deliberately
    ignored: a meeting, visible stage, connected media, running gate or
    unreachable API must block a restart even when --force was passed.
    """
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
    ``--force`` never overrides the safety guard; it is only still reported.
    """
    note = " (--force cannot bypass safety checks)" if force else ""
    if state is None:
        reason = error or "state unavailable"
        return 3, (f"REFUSING deploy: cannot determine meeting state ({reason}); "
                   f"fail-closed{note}. Retry when the API is reachable.")
    if not isinstance(state.get("running"), bool):
        return 3, f"REFUSING deploy: meeting state malformed; fail-closed{note}."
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
        return 2, (f"REFUSING deploy: {line}. "
                   f"Wait for the meeting to end{note}.")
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


def _current_head() -> str | None:
    try:
        return head_sha()
    except Exception:
        return None


def _worktree_clean() -> bool:
    try:
        res = git("status", "--porcelain", "--untracked-files=no")
    except Exception:
        return False
    return res.returncode == 0 and not res.stdout.strip()


def _restore_old_head(old_head: str, expected_head: str) -> tuple[bool, str]:
    """Restore old_head only when this deploy's clean HEAD is still current."""
    current = _current_head()
    if current != expected_head:
        return False, (f"working HEAD changed ({current or 'unknown'} != "
                       f"{expected_head[:10]})")
    if not _worktree_clean():
        return False, "worktree or index changed"
    try:
        reset = git("reset", "--keep", old_head)
    except Exception as exc:
        return False, f"git reset --keep {old_head[:10]} raised {type(exc).__name__}: {exc}"
    if reset.returncode != 0:
        detail = (reset.stderr or reset.stdout or "").strip()
        return False, f"git reset --keep {old_head[:10]} failed: {detail}"
    if _current_head() != old_head:
        return False, f"HEAD did not return to {old_head[:10]}"
    return True, ""


def service_state() -> str | None:
    try:
        res = run_cmd(["systemctl", "is-active", SERVICE])
    except Exception:
        return None
    lines = (getattr(res, "stdout", "") or "").strip().splitlines()
    return lines[0].strip() if lines else None


def _service_clearly_down() -> bool:
    """Only an explicitly inactive/failed unit is safe to recover blindly."""
    return service_state() in ("inactive", "failed")


def rollback_safety_blocker(api_url: str) -> str | None:
    """Why an automatic rollback restart is unsafe (None means safe).

    Normally both the meeting-state guard and the shared restart predicate
    must confirm the venue is idle. If the API is unreachable because the unit
    is explicitly inactive/failed, one recovery restart is still allowed;
    active/unreachable or unknown state stays manual for a human.
    """
    code, msg = check_guard(api_url, force=False, label="pre-rollback")
    if code == 0:
        why = restart_gate_blocker(api_url, force=False)
        if not why:
            return None
        if why.startswith("8010 status unavailable") and _service_clearly_down():
            return None
        return why
    if code == 3 and _service_clearly_down():
        return None
    return msg


def split_remote(value: str) -> tuple[str, str]:
    if "/" in value:
        remote, branch = value.split("/", 1)
    else:
        remote, branch = value, "main"
    if not remote or not branch:
        raise ValueError(f"invalid --remote value: {value!r}")
    return remote, branch


def health_payload_ok(doc: object) -> bool:
    """Accept only a real host/status ready payload, not any HTTP 200 JSON."""
    if not isinstance(doc, dict) or doc.get("code") != 0:
        return False
    data = doc.get("data")
    if not isinstance(data, dict) or not data:
        return False
    if type(data.get("running")) is not bool:
        return False
    if "brain" not in data:
        return False
    brain = data.get("brain")
    if brain is not None and not isinstance(brain, dict):
        return False
    if "tts_backend" in data:
        tts_backend = data.get("tts_backend")
        if not isinstance(tts_backend, str) or not tts_backend.strip():
            return False
    return True


def poll_health(api_url: str, timeout: float = HEALTH_TIMEOUT,
                interval: float = HEALTH_INTERVAL) -> bool:
    url = api_url.rstrip("/") + "/api/host/status"
    deadline = time.monotonic() + timeout
    while True:
        try:
            with _opener().open(url, timeout=5.0) as resp:
                if resp.status == 200:
                    doc = json.load(resp)
                    if health_payload_ok(doc):
                        return True
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


def _rollback_after_restart_failure(old_head: str, new_head: str, err: str) -> int:
    """The new unit never started: restore the old HEAD if our worktree is clean.

    No second restart is issued here (the unit did not come up). HOLD + evidence
    still force a human to inspect before retrying; a concurrent edit is kept.
    """
    hold_reason = (
        f"deploy_150_safe: restart failed after {SERVICE} "
        f"{old_head[:10]} -> {new_head[:10]}; inspect before lifting HOLD")
    hold_created, hold_path = persist_hold(hold_reason)
    print(f"deployment paused: HOLD={hold_path} "
          f"({'created' if hold_created else 'preserved existing'})", flush=True)
    reset_ok, why = _restore_old_head(old_head, new_head)
    result = "restart-failed-rolled-back" if reset_ok else "restart-failed-rollback-failed"
    current = _current_head() or ""
    evidence = {
        "result": result,
        "cause": "restart failed",
        "detail": err[:2000],
        "reason": why or f"HEAD restored to {old_head[:10]}",
        "old_head": old_head,
        "new_head": new_head,
        "current_head": current,
        "hold_path": hold_path,
        "hold_created": hold_created,
        "rollback_attempted": True,
        "rollback_reset_ok": reset_ok,
        "rollback_health_ok": False,
    }
    path = write_recovery(evidence)
    if reset_ok:
        print(f"error: systemctl restart {SERVICE} failed: {err}; HEAD restored to "
              f"{old_head[:10]}", flush=True)
    else:
        print(f"error: systemctl restart {SERVICE} failed: {err}; rollback FAILED: "
              f"{why}", flush=True)
    print(f"head={current or 'unknown'} old={old_head[:10]} new={new_head[:10]} "
          f"evidence={path or 'unavailable'}", flush=True)
    _record_recovery_event(
        ok=False,
        reason=f"deploy {old_head[:10]} -> {new_head[:10]} ({result}: {why or 'restored'})",
        head=current,
        extra={"old_head": old_head, "new_head": new_head,
               "rollback_reset_ok": reset_ok, "rollback_health_ok": False})
    return 1


def _recover_failed_deploy(api_url: str, old_head: str, new_head: str, *,
                           cause: str, detail: str = "") -> int:
    """Persist HOLD + evidence, then attempt at most one safe rollback restart."""
    hold_reason = (
        f"deploy_150_safe: {cause} after {SERVICE} restart "
        f"{old_head[:10]} -> {new_head[:10]}; inspect before lifting HOLD")
    hold_created, hold_path = persist_hold(hold_reason)
    print(f"deployment paused: HOLD={hold_path} "
          f"({'created' if hold_created else 'preserved existing'})", flush=True)

    evidence = {
        "result": "recovery-pending",
        "cause": cause,
        "detail": str(detail)[:2000],
        "old_head": old_head,
        "new_head": new_head,
        "hold_path": hold_path,
        "hold_created": hold_created,
        "rollback_attempted": False,
        "rollback_reset_ok": False,
        "rollback_health_ok": False,
    }
    write_recovery(evidence)

    def finish(result: str, reason: str, *, reset_ok: bool = False,
               health_ok: bool = False, extra: dict | None = None) -> int:
        evidence.update({
            "result": result,
            "reason": reason,
            "current_head": _current_head() or "",
            "rollback_reset_ok": reset_ok,
            "rollback_health_ok": health_ok,
        })
        if extra:
            evidence.update(extra)
        path = write_recovery(evidence)
        print(f"{result}: {reason}", flush=True)
        print(f"head={evidence['current_head'] or 'unknown'} "
              f"old={old_head[:10]} new={new_head[:10]} "
              f"evidence={path or 'unavailable'}", flush=True)
        _record_recovery_event(
            ok=(result == "rollback-ok"),
            reason=f"deploy {old_head[:10]} -> {new_head[:10]} ({result}: {reason})",
            head=evidence["current_head"],
            extra={"old_head": old_head, "new_head": new_head,
                   "rollback_reset_ok": reset_ok,
                   "rollback_health_ok": health_ok})
        return 1

    # Never overwrite a concurrent edit or a HEAD another owner moved.
    current = _current_head()
    if current != new_head:
        return finish("rollback-skipped",
                      f"working HEAD changed ({current or 'unknown'} != {new_head[:10]})")
    if not _worktree_clean():
        return finish("rollback-skipped", "worktree or index changed")

    safety = rollback_safety_blocker(api_url)
    if safety:
        return finish("rollback-skipped", f"unsafe to restart automatically: {safety}")

    evidence["rollback_attempted"] = True
    write_recovery(evidence)
    reset_ok, why = _restore_old_head(old_head, new_head)
    if not reset_ok:
        return finish("rollback-failed", why)
    print(f"rollback: HEAD restored to {old_head[:10]}; restarting {SERVICE}", flush=True)

    try:
        restarted = run_cmd(["systemctl", "restart", SERVICE])
    except Exception as exc:
        return finish("rollback-failed",
                      f"systemctl restart {SERVICE} raised {type(exc).__name__}: {exc}",
                      reset_ok=True)
    if restarted.returncode != 0:
        err = (getattr(restarted, "stderr", "") or
               getattr(restarted, "stdout", "") or "").strip()
        return finish("rollback-failed",
                      f"systemctl restart {SERVICE} failed: {err}",
                      reset_ok=True,
                      extra={"rollback_returncode": restarted.returncode})
    healthy = poll_health(api_url, timeout=min(HEALTH_TIMEOUT, 15.0))
    if healthy:
        return finish("rollback-ok", f"rollback to {old_head[:10]} is healthy",
                      reset_ok=True, health_ok=True)
    return finish("rollback-failed",
                  f"rollback to {old_head[:10]} restarted but health check failed",
                  reset_ok=True, health_ok=False)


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
        # A human may create HOLD while we were waiting for the lock / guard.
        hold = hold_present()
        if hold:
            print(f"[locked] REFUSING deploy: {hold}", flush=True)
            return 2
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

    if not _worktree_clean():
        print("error: working tree has local changes; refusing to merge", flush=True)
        return 1

    try:
        fetched = git("fetch", "-q", remote)
    except Exception as exc:
        print(f"error: git fetch {remote} failed: {type(exc).__name__}: {exc}", flush=True)
        return 1
    if fetched.returncode != 0:
        print(f"error: git fetch {remote} failed: {fetched.stderr.strip()}", flush=True)
        return 1

    # HOLD may have been created while fetch was in flight; never merge then.
    hold = hold_present()
    if hold:
        print(f"[post-fetch] REFUSING deploy: {hold}", flush=True)
        return 2

    if dry_run:
        plan = f"would merge --ff-only {ref} and restart {SERVICE}"
        print(f"[dry-run] HEAD={old_head[:10]} {plan}; nothing changed.", flush=True)
        return 0

    # Guard against a concurrent HEAD/index move between fetch and merge.
    if _current_head() != old_head or not _worktree_clean():
        print("error: working tree changed before merge; refusing to merge", flush=True)
        return 1

    try:
        merged = git("merge", "--ff-only", ref)
    except Exception as exc:
        print(f"error: git merge --ff-only {ref} failed: {type(exc).__name__}: {exc}",
              flush=True)
        return 1
    if merged.returncode != 0:
        out = (merged.stderr or merged.stdout).strip()
        print(f"error: git merge --ff-only {ref} failed: {out}", flush=True)
        return 1
    try:
        new_head = head_sha()
    except RuntimeError as exc:
        print(f"error: after merge, {exc}", flush=True)
        return 1

    # 2. Re-check HOLD + meeting/stage/gate state immediately before restart.
    # A meeting may have started or a human may have dropped HOLD during merge,
    # still fail-closed and restore HEAD if we already merged.
    hold = hold_present()
    if hold:
        code, msg = 2, f"[pre-restart] REFUSING deploy: {hold}"
    else:
        code, msg = check_guard(api_url, force=force, label="pre-restart")
        if code == 0:
            why = restart_gate_blocker(api_url, force=force)
            if why:
                code, msg = 2, f"[pre-restart] REFUSING deploy: {why}"
    print(msg, flush=True)
    if code != 0:
        reverted = ""
        if new_head != old_head:
            ok, why = _restore_old_head(old_head, new_head)
            in_clean = "HEAD rolled back" if ok else f"HEAD rollback FAILED: {why}"
            reverted = f" ({in_clean} to {old_head[:10]})"
        print(f"HEAD now {old_head[:10]} -> {new_head[:10]}, {SERVICE} NOT restarted"
              f"{reverted}.", flush=True)
        return code

    # Last-chance checks right before the irreversible operation.
    hold = hold_present()
    if hold:
        ok, why = _restore_old_head(old_head, new_head) if new_head != old_head else (True, "")
        reverted = "HEAD rolled back" if ok else f"HEAD rollback FAILED: {why}"
        print(f"[pre-restart] REFUSING deploy: {hold} ({reverted} to {old_head[:10]}).",
              flush=True)
        return 2
    if _current_head() != new_head or not _worktree_clean():
        print("error: working tree changed after merge; refusing to restart", flush=True)
        return 1

    try:
        restarted = run_cmd(["systemctl", "restart", SERVICE])
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        return _rollback_after_restart_failure(old_head, new_head, err)
    if restarted.returncode != 0:
        err = (restarted.stderr or restarted.stdout or "").strip()
        return _rollback_after_restart_failure(old_head, new_head, err)

    healthy = poll_health(api_url)
    print(f"HEAD {old_head[:10]} -> {new_head[:10]}", flush=True)
    if healthy:
        print(f"ok: {SERVICE} restarted and {api_url}/api/host/status is HTTP 200 "
              f"at {new_head[:10]}.", flush=True)
        return 0
    print(f"error: {SERVICE} restarted but {api_url}/api/host/status not healthy "
          f"within {int(HEALTH_TIMEOUT)}s", flush=True)
    return _recover_failed_deploy(api_url, old_head, new_head,
                                  cause="health check failed",
                                  detail=f"{api_url}/api/host/status not healthy "
                                         f"within {int(HEALTH_TIMEOUT)}s")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safe deploy for 150 (meeting-aware guard).")
    parser.add_argument("--remote", default=DEFAULT_REMOTE,
                        help=f"remote/ref to fast-forward to (default: {DEFAULT_REMOTE})")
    parser.add_argument("--force", action="store_true",
                        help="accepted for CLI compatibility; cannot bypass HOLD/meeting/stage safety gates")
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
