#!/usr/bin/python3
"""单一重启闸门：一处判空闲，一处执行重启，其它链路只排队。

背景（#190）：`kunyu-git-sync`、`kunyu-branch-watch`、`kunyu-release-agent`
各自会重启 8010，而“空闲”判据并不一致——branch-watch 少了“舞台页可见 /
数字人在连”两项，于是观众正在看舞台时也会被重启。本模块把判据和重启动作
收敛到这里：

* :func:`busy_reason` —— 唯一空闲判据（会议中、brain discussing/closing、
  演出会议运行、舞台页可见、舞台媒体已连接、门禁进程在跑、8010 不可达）。
* :func:`request` / :func:`pending` —— 其它链路（branch-watch）只写队列，
  不直接 ``systemctl restart``。
* :func:`consume` —— 闸门持有者（git-sync 定时器）在每个 tick 消费队列，
  空闲时最多每 ``KUNYU_RESTART_MIN_INTERVAL_SEC`` 秒重启一次。
* :func:`apply` —— 真正执行重启并做 `/api/host/status` 健康检查；持
  ``/root/kunyu-release/lock``，与发布代理互斥。
* :func:`record` / :func:`recent_restarts` —— 每次重启的“时间/来源/原因/
  结果”落到 ``restarts.jsonl``，供 ``--report`` 统计 24h 次数。

只读用法（不重启）::

    python3 -I scripts/restart_gate.py --busy
    python3 -I scripts/restart_gate.py --pending --json
    python3 -I scripts/restart_gate.py --report --hours 24 --threshold 10

写入用法（timer 内部）::

    python3 -I scripts/restart_gate.py --request --source branch-watch --reason "new branch pr/x"
"""
from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import subprocess
from contextlib import nullcontext
import sys
import time
import urllib.request
import uuid
from pathlib import Path

try:  # Linux/systemd only; importing the module on Windows must still work for tests.
    import fcntl
except ImportError:  # pragma: no cover - Windows import guard
    fcntl = None

ROOT = Path(__file__).resolve().parents[1]
RELEASE_DIR = Path(os.getenv("KUNYU_RELEASE_STATE_DIR", "/root/kunyu-release"))
QUEUE_DIR = Path(os.getenv("KUNYU_RESTART_QUEUE_DIR", "/var/lib/kunyu-restart/queue"))
LOG_PATH = Path(os.getenv("KUNYU_RESTART_LOG", "/root/kunyu-release/restarts.jsonl"))
SERVICE = os.getenv("KUNYU_RESTART_SERVICE", "kunyu-app.service")
API = os.getenv("KUNYU_RESTART_API", "https://127.0.0.1:8010/api/")
HEALTH_TIMEOUT = int(os.getenv("KUNYU_RESTART_HEALTH_TIMEOUT", "60"))
MIN_INTERVAL_SEC = int(os.getenv("KUNYU_RESTART_MIN_INTERVAL_SEC", "1800"))
MAX_PENDING = int(os.getenv("KUNYU_RESTART_MAX_PENDING", "32"))

# The three gates that must never be interrupted. Callers may pass their own
# compiled pattern (git_sync keeps its module-level one for tests/back-compat).
EXTERNAL_GATES = re.compile(
    r"optimization_gate\.py|agent_text_gate\.py|stage_acceptance_gate\.py")


def api(path: str, base: str = "", timeout: float = 5) -> dict:
    base = base or API
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(base + path, timeout=timeout, context=ctx) as resp:
        doc = json.load(resp)
    if doc.get("code") != 0 or not isinstance(doc.get("data"), dict):
        raise ValueError("invalid api payload: " + path)
    return doc["data"]


def _media_wanted(avatar: dict) -> bool:
    """True when the connected media is actually wanted by someone (#309/#313).

    ``avatar.desired == "disconnected"`` means nobody asked for the digital
    human; a leftover stage tab can still hold a WebRTC session and keep
    ``conn == "connected"`` forever, which used to defer every auto-deploy tick.
    A restart only costs those viewers a short reconnect (measured 1-3s, the
    stage page re-attaches by itself), so an explicit disconnect intent is not a
    blocker. Unknown/missing ``desired`` stays conservative and blocks.
    """
    desired = avatar.get("desired")
    return not (isinstance(desired, str) and desired.strip().lower() == "disconnected")


def busy_reason(*, api_fn=None, gates=None, base: str = "", ps_args=None):
    """Return the single defer reason, or ``None`` when a restart is safe.

    ``api_fn``/``gates`` are seams for the existing git-sync tests; production
    callers use the defaults. The wording is kept stable because
    ``/var/lib/kunyu-git-sync/last.json`` and operators read it.
    """
    api_fn = api_fn or (lambda path: api(path, base=base))
    try:
        host = api_fn("host/status")
        show = api_fn("show/state")
    except Exception as exc:  # 8010 down: never race a human or a reboot
        return f"8010 status unavailable: {exc.__class__.__name__}"
    brain = host.get("brain") or {}
    if host.get("running"):
        return "meeting active"
    if brain.get("state") in ("discussing", "closing"):
        return f"brain {brain['state']}"
    meeting = show.get("meeting") or {}
    if meeting.get("running"):
        return "show meeting active"
    stage = show.get("stage") or {}
    viewport = stage.get("viewport") or {}
    # A closed page leaves viewport.visible behind; only a page that still has a
    # live WS (stage.online fresh) is a real viewer (#309 follow-up).
    if viewport.get("visible") and stage.get("online"):
        return "stage page visible"
    # A standby page without media is harmless; never restart while it is
    # actually rendering a wanted avatar (this is the branch-watch gap in #190).
    # Leftover sessions (desired=disconnected) still reconnect by themselves.
    avatar = show.get("avatar") or {}
    if stage.get("online") and avatar.get("conn") == "connected" and _media_wanted(avatar):
        return "stage media connected"
    gates = gates or EXTERNAL_GATES
    try:
        lines = subprocess.run(
            ps_args or ["ps", "-eo", "args="],
            capture_output=True, text=True, timeout=10).stdout.splitlines()
    except Exception as exc:
        # Cannot confirm whether a gate is running: fail closed instead of
        # treating the stage as idle.
        return f"gate process list unavailable: {type(exc).__name__}"
    for line in lines:
        if gates.search(line) and "git_sync.py" not in line and "restart_gate.py" not in line:
            return "gate running: " + line.strip()[:80]
    return None


def stage_only_reason(*, api_fn=None, base: str = ""):
    """Cheap subset used by callers that already checked the meeting state."""
    api_fn = api_fn or (lambda path: api(path, base=base))
    try:
        show = api_fn("show/state")
    except Exception as exc:
        return f"8010 status unavailable: {exc.__class__.__name__}"
    stage_show = show.get("stage") or {}
    viewport = stage_show.get("viewport") or {}
    if viewport.get("visible") and stage_show.get("online"):
        return "stage page visible"
    avatar = show.get("avatar") or {}
    stage = show.get("stage") or {}
    if stage.get("online") and avatar.get("conn") == "connected" and _media_wanted(avatar):
        return "stage media connected"
    return None


def health_ok(deadline: float, *, api_fn=None, sleep=time.sleep, clock=time.time) -> bool:
    api_fn = api_fn or api
    while clock() < deadline:
        try:
            status = api_fn("host/status")
            if (type(status.get("running")) is bool
                    and (status.get("brain") is None or isinstance(status["brain"], dict))):
                return True
        except Exception:
            pass
        sleep(2)
    return False


def record(*, source: str, reason: str, ok: bool, kind: str = "restart",
           head: str = "", log_path=None, now=None, extra=None) -> Path:
    path = Path(log_path or LOG_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": round(float(now if now is not None else time.time()), 3),
             "kind": kind, "source": source, "reason": str(reason)[:200],
             "ok": bool(ok), "head": head}
    if extra:
        entry.update(extra)
    with path.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
    return path


def recent_restarts(*, hours: float = 24, log_path=None, now=None) -> list:
    path = Path(log_path or LOG_PATH)
    if not path.is_file():
        return []
    now = float(now if now is not None else time.time())
    since = now - float(hours) * 3600
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = entry.get("ts")
        if type(ts) not in (int, float) or ts < since or ts > now + 60:
            continue
        out.append(entry)
    return sorted(out, key=lambda e: e["ts"])


def _queue_files(queue_dir=None) -> list:
    root = Path(queue_dir or QUEUE_DIR)
    if not root.is_dir():
        return []
    return sorted(p for p in root.glob("*.json") if p.is_file() and not p.is_symlink())


def pending(*, queue_dir=None) -> list:
    out = []
    for path in _queue_files(queue_dir):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(item, dict) and item.get("source") and item.get("reason"):
            item["path"] = str(path)
            out.append(item)
    return sorted(out, key=lambda i: i.get("ts") or 0)


def request(source: str, reason: str, *, detail: str = "", queue_dir=None,
            now=None) -> Path | None:
    """Enqueue a restart request. Duplicate source+reason is ignored."""
    root = Path(queue_dir or QUEUE_DIR)
    existing = pending(queue_dir=root)
    if any(i["source"] == source and i["reason"] == reason for i in existing):
        return None
    if len(existing) >= MAX_PENDING:
        raise RuntimeError(f"restart queue full ({MAX_PENDING})")
    root.mkdir(parents=True, exist_ok=True)
    ts = float(now if now is not None else time.time())
    name = f"{int(ts * 1000):016d}-{uuid.uuid4().hex[:8]}.json"
    path = root / name
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"ts": ts, "source": source, "reason": str(reason)[:200],
                               "detail": str(detail)[:400]}, ensure_ascii=False,
                              sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def _clear(items) -> None:
    for item in items:
        path = item.get("path") if isinstance(item, dict) else str(item)
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            pass


def clear_pending(*, queue_dir=None, reason: str = "") -> int:
    pending_items = pending(queue_dir=queue_dir)
    if reason:
        pending_items = [i for i in pending_items if reason in i.get("reason", "")]
    _clear(pending_items)
    return len(pending_items)


def _lock(lock_dir, timeout=0):
    if fcntl is None:
        return _NoLock()
    root = Path(lock_dir or RELEASE_DIR)
    root.mkdir(parents=True, exist_ok=True)
    return _FileLock(root / "lock", timeout=timeout)


class _NoLock:
    def __enter__(self):
        return True

    def __exit__(self, *exc):
        return False


class _FileLock:
    def __init__(self, path: Path, timeout: float = 0):
        self.path = path
        self.timeout = timeout
        self.fp = None
        self.acquired = False

    def __enter__(self):
        self.fp = self.path.open("a")
        if not self.timeout:
            try:
                fcntl.flock(self.fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.acquired = True
                return True
            except BlockingIOError:
                self.fp.close()
                return False
        deadline = time.time() + self.timeout
        while True:
            try:
                fcntl.flock(self.fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.acquired = True
                return True
            except BlockingIOError:
                if time.time() >= deadline:
                    self.fp.close()
                    return False
                time.sleep(0.2)

    def __exit__(self, *exc):
        if not self.acquired:
            return False
        try:
            fcntl.flock(self.fp.fileno(), fcntl.LOCK_UN)
        finally:
            self.fp.close()
        return False


def apply(*, source: str, reason: str, force: bool = False,
          timeout: int | None = None, api_fn=None, runner=None, health=None,
          lock_dir=None, log_path=None, now=None, locked: bool = False) -> dict:
    """Restart the service once, behind the shared lock and the single predicate.

    ``locked=True`` is for callers (release_agent) that already hold the shared
    ``/root/kunyu-release/lock`` via their own RunLock; taking it again in the
    same process would always be rejected as "another restart owner".
    """
    timeout = HEALTH_TIMEOUT if timeout is None else int(timeout)
    lock_ctx = nullcontext(True) if locked else _lock(lock_dir)
    with lock_ctx as acquired:
        if acquired is False:
            return {"status": "deferred", "reason": "another restart owner is running"}
        why = None if force else busy_reason(api_fn=api_fn)
        if why:
            return {"status": "deferred", "reason": why}
        runner = runner or (lambda: subprocess.run(
            ["systemctl", "restart", SERVICE], check=False,
            timeout=max(120, timeout)))
        try:
            rc = runner().returncode
        except Exception as exc:
            record(source=source, reason=reason, ok=False, log_path=log_path,
                   now=now, extra={"error": type(exc).__name__})
            return {"status": "failed", "reason": f"{type(exc).__name__}: {exc}"}
        ok = rc == 0
        if ok:
            check = health or (lambda deadline: health_ok(deadline, api_fn=api_fn))
            ok = bool(check(time.time() + timeout))
        record(source=source, reason=reason, ok=ok, log_path=log_path, now=now,
               extra={"returncode": rc})
        return {"status": "ok" if ok else "failed",
                "returncode": rc,
                "reason": "" if ok else "restart or health check failed"}


def consume(*, queue_dir=None, lock_dir=None, log_path=None, api_fn=None,
            runner=None, health=None, now=None, min_interval=None,
            locked: bool = False) -> dict | None:
    """Pop the oldest queued request and restart when idle and not rate-limited."""
    requests = pending(queue_dir=queue_dir)
    if not requests:
        return None
    interval = MIN_INTERVAL_SEC if min_interval is None else int(min_interval)
    now = float(now if now is not None else time.time())
    if interval > 0:
        last = recent_restarts(hours=48, log_path=log_path, now=now)
        if last and now - last[-1]["ts"] < interval:
            return None
    item = requests[0]
    result = apply(source=item.get("source", ""), reason=item.get("reason", ""),
                   api_fn=api_fn, runner=runner, health=health, locked=locked,
                   lock_dir=lock_dir, log_path=log_path, now=now)
    if result.get("status") in ("ok", "failed"):
        _clear([item])
    return {**result, "request": {k: item.get(k) for k in ("source", "reason", "ts")}}


def report(*, hours: float = 24, threshold: int = 10, log_path=None, now=None) -> dict:
    entries = recent_restarts(hours=hours, log_path=log_path, now=now)
    by_source = {}
    for e in entries:
        by_source.setdefault(e.get("source") or "unknown", []).append(e)
    alarms = [e for e in entries if e.get("ok") is False
              or (e.get("kind") == "deferred")]
    return {"hours": hours, "threshold": threshold,
            "count": len(entries), "over_threshold": len(entries) > threshold,
            "failed": alarms, "by_source": by_source,
            "pending": pending()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Kunyu 单一重启闸门（只读/排队）")
    ap.add_argument("--busy", action="store_true", help="只打印当前空闲判据")
    ap.add_argument("--pending", action="store_true", help="列出排队中的重启请求")
    ap.add_argument("--report", action="store_true", help="统计窗口内重启次数")
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--threshold", type=int, default=10)
    ap.add_argument("--request", action="store_true", help="写一条重启请求（不执行）")
    ap.add_argument("--clear", action="store_true", help="清空排队请求")
    ap.add_argument("--source", default="cli")
    ap.add_argument("--reason", default="manual")
    ap.add_argument("--queue-dir")
    ap.add_argument("--log-path")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.busy:
        why = busy_reason()
        print(json.dumps({"idle": why is None, "reason": why}, ensure_ascii=False)
              if args.json else ("idle" if why is None else f"busy: {why}"))
        return 0 if why is None else 3
    if args.request:
        path = request(args.source, args.reason, queue_dir=args.queue_dir)
        print(json.dumps({"queued": bool(path), "path": str(path) if path else None},
                         ensure_ascii=False))
        return 0
    if args.clear:
        print(json.dumps({"cleared": clear_pending(queue_dir=args.queue_dir)}))
        return 0
    if args.pending:
        data = pending(queue_dir=args.queue_dir)
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return 0
    if args.report:
        data = report(hours=args.hours, threshold=args.threshold, log_path=args.log_path)
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return 1 if data["over_threshold"] else 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
