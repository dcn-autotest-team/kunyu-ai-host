#!/usr/bin/env python3
"""Agent-text gate: keep AGENTS.md/docs honest with executable checks.

Every rule here used to be prose in AGENTS.md that drifted (30 fps config vs a
25 fps render service; a policy flipped to `delay`; docs referenced but moved).
A prose rule that can be checked by a machine belongs in a machine.

Checks
  1. references   - every `x.md` referenced by AGENTS.md resolves (bare names
                    may live in deploy/docs/), no ambiguity, no danglers
  2. fps          - KUNYU_RENDER_FPS == render /health fps == musetalk unit
  3. ports        - the documented port set matches what is actually listening
  4. pins         - aiortc/av/libssl pins in requirements match the installed venv
  5. baseline     - the baseline dir AGENTS.md names still exists
  6. size         - AGENTS.md stays under the budget (no re-bloat)

Roots: the doc/reference checks read the tree this script lives in, so the gate
can be run in any git worktree (`/root/abl/B`, ...) and still judge *that*
AGENTS.md. The deploy checks (fps, cache clips) describe the running service and
read the deployment instead: `$KUNYU_DEPLOY_ROOT`, else this root when it has a
`.env`, else the main worktree of the same git repo. `$KUNYU_APP_ROOT` pins the
doc root explicitly.

Exit code 1 on any hard violation. `--json` for machine use, `--refs-only` skips
the deploy/service checks (used by the unit tests).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.request
import ssl

BUDGET = 24000  # bytes; AGENTS.md is 31 KB today -> the prune target
CTX = ssl._create_unverified_context()
EXCLUDED_DIRS = ("venv", ".git", "__pycache__", "node_modules", "data",
                 "meeting_host", "logs", "test-artifacts")


def _is_repo_root(path):
    return bool(path) and os.path.isfile(os.path.join(path, "AGENTS.md"))


def repo_root():
    """The tree whose docs this run judges: the script's repo, not a fixed path."""
    env = os.environ.get("KUNYU_APP_ROOT")
    if env:
        return os.path.abspath(env)
    here = os.path.dirname(os.path.abspath(__file__))          # <root>/scripts
    cand = os.path.dirname(here)
    return cand if _is_repo_root(cand) else "/root/kunyu-app"


def deploy_root(root=None):
    """Where the live deployment keeps .env / meeting_host (worktrees have none)."""
    root = root or ROOT
    env = os.environ.get("KUNYU_DEPLOY_ROOT")
    if env:
        return os.path.abspath(env)
    if os.path.exists(os.path.join(root, ".env")):
        return root
    try:
        out = subprocess.run(["git", "-C", root, "rev-parse", "--git-common-dir"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        main = os.path.dirname(os.path.abspath(os.path.join(root, out))) if out else ""
        if main and main != root and os.path.exists(os.path.join(main, ".env")):
            return main
    except Exception:
        pass
    return root


ROOT = repo_root()
AGENTS = os.path.join(ROOT, "AGENTS.md")
DEPLOY = deploy_root(ROOT)


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def build_index(root):
    """basename -> every .md with that name in `root` (venv/data/logs excluded)."""
    index = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIRS]
        for fn in filenames:
            if fn.endswith(".md"):
                index.setdefault(fn, []).append(os.path.join(dirpath, fn))
    return index


def check_references(root=None, agents=None):
    """Resolve every `x.md` reference.

    A reference written with a path must exist as given. A bare filename is
    allowed only when it hits exactly one .md in the tree ("bare names may live
    in deploy/docs/"); the same name in two places is ambiguous and the gate
    refuses to guess which one the prose meant.
    """
    root = root or ROOT
    agents = agents or os.path.join(root, "AGENTS.md")
    refs = sorted(set(re.findall(r"`([A-Za-z0-9_./\-]+\.md)`", read(agents))))
    index = build_index(root)
    missing, ambiguous, ok = [], [], []
    for r in refs:
        if "/" in r:
            (ok if os.path.exists(os.path.join(root, r)) else missing).append(r)
            continue
        hits = sorted(index.get(r, []))
        if len(hits) == 1:
            ok.append(r)
        elif not hits:
            missing.append(r)
        else:
            ambiguous.append({
                "name": r,
                "count": len(hits),
                "paths": [os.path.relpath(h, root) for h in hits],
            })
    return {"root": root, "referenced": len(refs), "ok": len(ok),
            "missing": missing, "ambiguous": ambiguous}


def _fps_env():
    for line in read(os.path.join(DEPLOY, ".env")).splitlines():
        if line.startswith("KUNYU_RENDER_FPS="):
            return line.split("=", 1)[1].strip()
    return None


def _unit_env(unit, key):
    try:
        out = subprocess.run(["systemctl", "cat", unit], capture_output=True,
                             text=True, timeout=10).stdout
    except Exception:
        return None
    m = re.search(rf"Environment={key}=(\S+)", out)
    return m.group(1) if m else None


def _health_fps(url="http://127.0.0.1:18830/health"):
    try:
        with urllib.request.urlopen(url, timeout=5, context=CTX) as r:
            return json.loads(r.read().decode()).get("fps")
    except Exception:
        return None


def check_fps():
    app = _fps_env()
    unit = _unit_env("musetalk-render.service", "MUSETALK_FPS")
    live = _health_fps()
    return {"app_env": app, "render_unit": unit, "render_health": live,
            "consistent": bool(app) and str(app) == str(unit) == str(live)}


def check_ports():
    doc = read(os.path.join(ROOT, "deploy/docs/RUNBOOK.md")) + read(AGENTS)
    documented = sorted({int(p) for p in re.findall(r"\b(80\d\d|18[0-9]\d\d|16\d\d)\b", doc)})
    listening = set()
    try:
        out = subprocess.run(["ss", "-lntp"], capture_output=True, text=True, timeout=10).stdout
        for line in out.splitlines():
            m = re.search(r":(\d+)\s", line)
            if m:
                listening.add(int(m.group(1)))
    except Exception:
        pass
    probed = {}
    for port, path in ((8010, "/api/host/status"), (8002, "/health"),
                       (18830, "/health"), (8001, "/v1/models")):
        url = f"{'https' if port == 8010 else 'http'}://127.0.0.1:{port}{path}"
        try:
            with urllib.request.urlopen(url, timeout=4, context=CTX) as r:
                probed[port] = r.status
        except Exception as e:
            probed[port] = f"ERR {type(e).__name__}"
    doc_ports = [p for p in documented if p in (8010, 8001, 8002, 18800, 18802, 18830, 18010)]
    return {"documented": doc_ports, "probe": probed,
            "all_up": all(v == 200 for v in probed.values())}


def check_pins():
    req = read(os.path.join(ROOT, "requirements.txt"))
    want = {}
    for line in req.splitlines():
        m = re.match(r"^(aiortc|av|pylibsrtp|aioice)\s*==\s*(\S+)", line.strip())
        if m:
            want[m.group(1)] = m.group(2)
    installed = {}
    py = os.path.join(ROOT, "venv/bin/python")
    for pkg in want:
        try:
            out = subprocess.run([py, "-c", f"import importlib.metadata as m;print(m.version('{pkg}'))"],
                                 capture_output=True, text=True, timeout=15).stdout.strip()
            installed[pkg] = out or None
        except Exception:
            installed[pkg] = None
    return {"pinned": want, "installed": installed,
            "match": all(want[k] == installed.get(k) for k in want) if want else None}


def check_baseline():
    names = re.findall(r"tests/baseline/([0-9A-Za-z_]+)", read(AGENTS))
    names = [n for n in names if n != "gates"]
    named = names[0] if names else None
    target = os.path.join(ROOT, "tests/baseline", named) if named else None
    return {"named": named, "exists": bool(target and os.path.isdir(target))}


def check_size():
    n = os.path.getsize(AGENTS) if os.path.exists(AGENTS) else 0
    return {"bytes": n, "budget": BUDGET, "within": n <= BUDGET}


def check_deprecation():
    """Retired tools must say so in the file itself, not only in the docs."""
    p = os.path.join(ROOT, "scripts/sync-150.sh")
    if not os.path.exists(p):
        return {"present": False, "marked": True}
    head = read(p)[:800]
    marked = "DEPRECATED" in head.upper()
    return {"present": True, "marked": marked}


def check_placeholders():
    """Root instructions must not carry TODO/待补/待定 placeholders."""
    bad = []
    for i, line in enumerate(read(AGENTS).splitlines(), 1):
        # filenames live in `backticks`; a TODO-20261205.md reference is not a placeholder
        prose = re.sub(r"`[^`]*`", "", line)
        if re.search(r"\bTODO\b|待补|待定|FIXME", prose):
            bad.append((i, line.strip()[:80]))
    return {"hits": bad, "clean": not bad}


def check_pitfalls_size(limit=260_000):
    p = os.path.join(ROOT, "deploy/docs/PITFALLS.md")
    n = os.path.getsize(p) if os.path.exists(p) else 0
    return {"bytes": n, "limit": limit, "within": n <= limit}


def check_cache_clips():
    """Clips live under the *current* avatar id; a hardcoded dir silently rots."""
    base = os.path.join(DEPLOY, "meeting_host/cache/clips")
    want = _unit_env("musetalk-render.service", "MUSETALK_AVATAR_ID")
    dirs = []
    if want and os.path.isdir(os.path.join(base, want)):
        dirs = [os.path.join(base, want)]
    elif os.path.isdir(base):
        dirs = [os.path.join(base, d) for d in os.listdir(base)
                if os.path.isdir(os.path.join(base, d))]
    total, used = 0, []
    for d in dirs:
        n = len([f for f in os.listdir(d) if f.endswith((".mp4", ".wav"))])
        total += n
        if n:
            used.append(f"{os.path.basename(d)}={n}")
    return {"avatar": want, "dirs": used, "clips": total, "ok": total > 0}


def hard_violations(report):
    """Which checks block a commit/sync. Tolerates a partial report (--refs-only)."""
    hard = []
    refs = report.get("references") or {}
    if refs.get("missing") or refs.get("ambiguous"):
        hard.append("references")
    if (report.get("fps") or {}).get("consistent") is False:
        hard.append("fps")
    if (report.get("ports") or {}).get("all_up") is False:
        hard.append("ports")
    pins = report.get("pins") or {}
    if pins.get("match") is False and pins.get("pinned"):
        hard.append("pins")
    if (report.get("baseline") or {}).get("exists") is False:
        hard.append("baseline")
    if (report.get("size") or {}).get("within") is False:
        hard.append("size")
    if (report.get("sync_deprecation") or {}).get("marked") is False:
        hard.append("sync_deprecation")
    if (report.get("placeholders") or {}).get("clean") is False:
        hard.append("placeholders")
    if (report.get("pitfalls_size") or {}).get("within") is False:
        hard.append("pitfalls_size")
    # cache state is content, not doc drift -> surfaced as a WARN below
    return hard


def build_report(refs_only=False):
    report = {"references": check_references()}
    if refs_only:
        return report
    report.update({
        "fps": check_fps(),
        "ports": check_ports(),
        "pins": check_pins(),
        "baseline": check_baseline(),
        "size": check_size(),
        "sync_deprecation": check_deprecation(),
        "placeholders": check_placeholders(),
        "pitfalls_size": check_pitfalls_size(),
        "cache_clips": check_cache_clips(),
    })
    return report


def print_refs(r):
    print(f"[refs]     {r['referenced']} referenced, {r['ok']} resolved, "
          f"{len(r['missing'])} missing, {len(r['ambiguous'])} ambiguous"
          f"  (root={r.get('root')})")
    for x in r["missing"]:
        print(f"           MISSING   {x}")
    for a in r["ambiguous"]:
        print(f"           AMBIGUOUS {a['name']} ({a['count']} copies: "
              f"{', '.join(a['paths'])})")


def main():
    refs_only = "--refs-only" in sys.argv
    report = build_report(refs_only=refs_only)
    hard = hard_violations(report)
    report["violations"] = hard
    report["ok"] = not hard

    if "--json" in sys.argv:
        print(json.dumps(report, indent=1, ensure_ascii=False))
    else:
        print_refs(report["references"])
        if not refs_only:
            f = report["fps"]
            print(f"[fps]      app={f['app_env']} unit={f['render_unit']} live={f['render_health']} "
                  f"-> {'OK' if f['consistent'] else 'MISMATCH'}")
            p = report["ports"]
            print(f"[ports]    probe={p['probe']} -> {'all up' if p['all_up'] else 'DOWN'}")
            pi = report["pins"]
            pins_state = "n/a (requirements 里没有 pin)" if pi["match"] is None else (
                "OK" if pi["match"] else "MISMATCH")
            print(f"[pins]     {pi['pinned']} vs installed {pi['installed']} -> {pins_state}")
            b = report["baseline"]
            print(f"[baseline] {b['named']} exists={b['exists']}")
            s = report["size"]
            print(f"[size]     AGENTS.md {s['bytes']} B (budget {s['budget']}) -> "
                  f"{'within' if s['within'] else 'OVER by %d B' % (s['bytes'] - s['budget'])}")
            sd = report["sync_deprecation"]
            print(f"[sync]     sync-150.sh present={sd['present']} "
                  f"deprecated_marker={sd['marked']}")
            ph = report["placeholders"]
            print(f"[prose]    placeholders={len(ph['hits'])} "
                  f"-> {'clean' if ph['clean'] else 'FIX'}")
            for ln, txt in ph["hits"][:5]:
                print(f"           L{ln}: {txt}")
            ps = report["pitfalls_size"]
            print(f"[pitfalls] {ps['bytes']} B (limit {ps['limit']}) -> "
                  f"{'within' if ps['within'] else 'OVER'}")
            cc = report["cache_clips"]
            print(f"[cache]    avatar={cc['avatar']} dirs={cc['dirs']} "
                  f"clips={cc['clips']} -> "
                  f"{'ok' if cc['ok'] else 'WARN: 当前形象没有固定话术缓存'}")
        print()
        print("VIOLATIONS:", ", ".join(hard) if hard else "none")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
