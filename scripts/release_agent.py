#!/usr/bin/env python3
"""鲲语发布代理：PR 队列扫描 → 逐个合并 + 门禁 → 夜间全量验证 + 发布。

由 systemd timer 每 10 分钟调用一次（``run``）。单个 10 分钟窗口内做三件事：

1. **扫描**远端 ``pr/*`` 分支和本地未合入 ``main`` 的分支（排除黑名单）。
2. **合并**：把候选分支逐个合入隔离克隆（``STATE_DIR/integration``）里的
   ``release/integration``，每合一个就在克隆里跑该 PR 的门禁；失败立即
   ``reset --hard`` 回退该 PR 并记录 blocked（分支 head 变化后才会重试）。
3. **发布**：只在夜间窗口（默认 22:00 Asia/Shanghai）、队列为空、主分支
   静默足够久、工作区干净、没有会议时，才做全量验证并把
   ``release/integration`` 快进到生产 ``main``，写发布说明、打 tag、重启
   8010、推送 GitHub。

安全约定（fail-closed）：

* 工作区有未提交改动 → 不合并、不发布，只写报告（用户 2026-12-07 选定）。
* ``/api/host/status`` 显示 running / meeting_id / discussing / closing → 跳过。
* 已有 ``optimization_gate`` / E2E 在跑 → 跳过，避免污染别人的性能测量。
* ``STATE_DIR/HOLD`` 存在 → 全部跳过（人工闸门）。
* 任何一步失败都不提交、不打 tag、不推送、不重启；发布重启后健康检查失败
   会 ``git reset --hard`` 回滚到发布前的提交并再次重启。

用法::

    scripts/release_agent.py run                 # timer 入口
    scripts/release_agent.py run --dry-run       # 只扫描/规划，不写 git、不重启
    scripts/release_agent.py scan                # 只打印队列
    scripts/release_agent.py status              # 最近一次报告 + timer 状态
    scripts/release_agent.py release --force     # 人工立即发布（仍要求绿门禁+空闲）

所有产物（报告/门禁证据/日志/锁）都在 ``STATE_DIR``（默认
``/root/kunyu-release``），不污染生产工作区。
"""
from __future__ import annotations

import argparse
import fcntl
import fnmatch
import json
import logging
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = str(ROOT / "venv" / "bin" / "python")

# ── 运行参数（全部可用环境变量覆盖） ───────────────────────────────────────
STATE_DIR = Path(os.getenv("KUNYU_RELEASE_STATE_DIR", "/root/kunyu-release"))
BRANCH = os.getenv("KUNYU_RELEASE_BRANCH", "main")
REMOTE = os.getenv("KUNYU_RELEASE_REMOTE", "backup")
INTEGRATION_BRANCH = os.getenv("KUNYU_RELEASE_INTEGRATION_BRANCH", "release/integration")
PR_REFSPEC = os.getenv(
    "KUNYU_RELEASE_PR_REFSPEC", "+refs/heads/pr/*:refs/remotes/upstream/pr/*")
BASELINE = os.getenv("KUNYU_RELEASE_BASELINE", "tests/baseline/20261208_t16_30fps")

sys.path.insert(0, str(ROOT))
from scripts import restart_gate  # noqa: E402  (shared restart history, #190)
TZ_NAME = os.getenv("KUNYU_RELEASE_TZ", "Asia/Shanghai")
WINDOW_START = os.getenv("KUNYU_RELEASE_WINDOW_START", "22:00")
QUIET_MIN = int(os.getenv("KUNYU_RELEASE_QUIET_MIN", "45"))
E2E_PORT = int(os.getenv("KUNYU_RELEASE_E2E_PORT", "8020"))
E2E_MISS_TEXT = os.getenv("KUNYU_RELEASE_E2E_MISS_TEXT", "联调验收定在周三")
SKIP_E2E = os.getenv("KUNYU_RELEASE_SKIP_E2E", "0") == "1"
# 普通 PR 默认不跑全量单元测试：全量 discover 会扫 180+ 模块（约 1/3 是浏览器/
# Playwright 用例），而 fast lane 的目标是几十秒内给出回归信号。发布前
# release_verify() 仍无条件跑一次全量；需要临时恢复旧的“每 PR 全量”时显式设
# KUNYU_RELEASE_PR_FULL_UNIT=1。
FULL_UNIT_PER_PR = os.getenv("KUNYU_RELEASE_PR_FULL_UNIT", "0") == "1"

BRANCH_BLOCKLIST = (
    "main",
    "product/v1-hardening",
    "release-*",
    "deploy-*",
    "pre-merge-*",
    "sync-150-main",
    "wip-*",
    "backup-*",
    INTEGRATION_BRANCH,
)

# 受 Performance Baseline 门禁约束的路径（AGENTS.md §8）。
MANAGED_PREFIXES = (
    "host/",
    "tts/",
    "avatars/",
    "server/host_routes.py",
    "server/routes.py",
    "server/show",
    "llm.py",
    "app.py",
    "config.py",
    "meeting_host/cache/",
    "deploy/docker/",
    "deploy/tts/",
    "scripts/optimization_gate.py",
    "scripts/bench_baseline.py",
    "tests/baseline/",
)

# A PR must not be able to rewrite the harness/baseline that gates itself.
PROTECTED_GATE_PREFIXES = (
    "scripts/optimization_gate.py",
    "scripts/bench_baseline.py",
    "scripts/rules_gate.py",
    "scripts/agent_text_gate.py",
    "scripts/ci.sh",
    "tests/baseline/",
)

FIVE_GATE_LABEL = [
    "dry-run",
    "unit-only",
    "components(asr,tts,llm,render)",
    "E2E-A 全缓存(0.5/0.5)",
    "E2E-B 缓存 miss(3.2/0.5)",
]

SERVICE = os.getenv("KUNYU_RELEASE_SERVICE", "kunyu-app")
API = os.getenv("KUNYU_RELEASE_API", "https://127.0.0.1:8010").rstrip("/")


# ── 基础工具 ──────────────────────────────────────────────────────────────
def now_local() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(TZ_NAME))
    except Exception:  # pragma: no cover - 时区数据缺失时按 UTC+8
        return datetime.now(timezone(timedelta(hours=8)))


def iso(dt: datetime | None = None) -> str:
    return (dt or now_local()).isoformat(timespec="seconds")


def slugify(text: str, limit: int = 48) -> str:
    """把分支名/时间戳压成文件名安全的一段。"""
    s = re.sub(r"[^0-9A-Za-z._-]+", "-", text).strip("-._")
    return (s or "run")[:limit]


def ensure_state() -> None:
    for sub in ("logs", "reports", "gates"):
        (STATE_DIR / sub).mkdir(parents=True, exist_ok=True)


def git(*args: str, timeout: float = 300, check: bool = False) -> subprocess.CompletedProcess:
    p = subprocess.run(
        ["git", *args], cwd=str(ROOT), capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed ({p.returncode}): {p.stderr.strip()[:400]}")
    return p


def git_out(*args: str, timeout: float = 300) -> str:
    return git(*args, timeout=timeout, check=True).stdout.strip()


def git_clone(*args: str, cwd: Path, timeout: float = 300, check: bool = False):
    p = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd} ({p.returncode}): {p.stderr.strip()[:400]}")
    return p


def http_json(url: str, timeout: float = 8) -> dict:
    ctx = ssl._create_unverified_context()
    with urllib.request.urlopen(url, timeout=timeout, context=ctx) as resp:
        return json.loads(resp.read().decode("utf-8"))


def host_status() -> dict | None:
    try:
        return http_json(API + "/api/host/status")
    except Exception:
        return None


def meeting_active(status: dict | None) -> bool:
    """与 scripts/bench_baseline.py ensure_idle 同口径：只看 running/state。

    ``meeting_id`` 在空闲时也可能是 ``default``（历史会话残留），不能作为“会议中”
    的判据，否则所有跑批都会被误跳过。
    """
    if not status:
        return False
    data = status.get("data") or {}
    brain = data.get("brain") or {}
    return bool(data.get("running")) or brain.get("state") in ("discussing", "closing")


def release_host_blocker(status: dict | None) -> str | None:
    """Only a successful, well-formed host response can confirm idle."""
    if status is None:
        return "8010 /api/host/status unreachable"
    data = status.get("data") if isinstance(status, dict) else None
    if (not isinstance(data, dict) or status.get("code") != 0
            or type(data.get("running")) is not bool
            or (data.get("brain") is not None and not isinstance(data["brain"], dict))):
        return "8010 /api/host/status invalid"
    return "a meeting is active" if meeting_active(status) else None


def release_safety_blocker() -> str | None:
    if (STATE_DIR / "HOLD").exists():
        return "HOLD marker present"
    return release_host_blocker(host_status())


def gate_process_running() -> str | None:
    """返回正在跑的 python 门禁/E2E 进程（排除 shell 包装和自己的进程）。

    注意不能直接用 ``pgrep -af`` 的整行：其它 agent 的看门狗 bash 循环命令行里
    也含有 ``optimization_gate`` 字样，会把所有窗口都误判成“门禁在跑”。
    """
    try:
        pids = subprocess.run(
            ["pgrep", "-f",
             r"optimization_gate\.py|run_host_scenario\.py|show_control_gate\.py"],
            capture_output=True, text=True, timeout=5).stdout.split()
    except Exception:
        return None
    me = str(os.getpid())
    for pid in pids:
        if pid == me:
            continue
        try:
            comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(
                b"\x00", b" ").decode("utf-8", "replace").strip()
        except Exception:
            continue
        if not comm.startswith("python"):
            continue
        if "release_agent.py" in cmdline:
            continue
        return f"{pid} {cmdline[:160]}"
    return None


def checked_out_branches() -> set[str]:
    """主仓库里被 worktree checkout 的分支（视为活跃工作，不自动合并）。"""
    p = git("worktree", "list", "--porcelain")
    if p.returncode != 0:
        return set()
    branches = set()
    for line in p.stdout.splitlines():
        if line.startswith("branch refs/heads/"):
            branches.add(line.split("refs/heads/", 1)[1])
    return branches


def read_config_value(key: str) -> str:
    """从部署 config.yaml 读一个顶层标量（不做完整 YAML 解析）。"""
    path = ROOT / "config.yaml"
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return ""
    m = re.search(rf"^{re.escape(key)}\s*:\s*(.+?)\s*(?:#.*)?$", text, re.M)
    return (m.group(1).strip().strip("'\"") if m else "")


# ── 纯逻辑（单元测试覆盖） ─────────────────────────────────────────────────
SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")


def parse_semver(tag: str) -> tuple[int, int, int] | None:
    m = SEMVER_RE.match(tag or "")
    return tuple(int(x) for x in m.groups()) if m else None  # type: ignore[return-value]


def classify_commit(subject: str) -> str:
    """conventional commit 类型：feat/fix/perf/docs/chore/test/...，非规范返回 other。"""
    m = re.match(r"^([A-Za-z][A-Za-z0-9_-]*)(\([^)]*\))?!?:", subject or "")
    return m.group(1).lower() if m else "other"


def is_breaking(subject: str) -> bool:
    return bool(re.match(r"^[A-Za-z][A-Za-z0-9_-]*(\([^)]*\))?!:", subject or ""))


def bump_version(last_tag: str, subjects: list[str], bodies: list[str] | None = None) -> str | None:
    """按 conventional commits 决定下一个版本；无变更返回 None。"""
    if not subjects:
        return None
    cur = parse_semver(last_tag) or (0, 0, 0)
    major, minor, patch = cur
    breaking = any(is_breaking(s) for s in subjects) or any(
        "BREAKING CHANGE" in (b or "") for b in (bodies or []))
    kinds = {classify_commit(s) for s in subjects}
    if breaking:
        return f"v{major + 1}.0.0"
    if "feat" in kinds:
        return f"v{major}.{minor + 1}.0"
    return f"v{major}.{minor}.{patch + 1}"


def is_blocked_branch(name: str, extra: str = "") -> bool:
    patterns = list(BRANCH_BLOCKLIST)
    if extra:
        patterns += [p.strip() for p in extra.split(",") if p.strip()]
    short = name.split("/", 1)[-1] if name.startswith("remotes/") else name
    for pat in patterns:
        if "*" in pat:
            if fnmatch.fnmatch(short, pat) or fnmatch.fnmatch(name, pat):
                return True
        elif short == pat or name == pat:
            return True
    return False


def touches_managed(paths: list[str]) -> bool:
    for p in paths:
        for prefix in MANAGED_PREFIXES:
            if p == prefix or p.startswith(prefix):
                return True
    return False


def protected_gate_changes(paths: list[str]) -> list[str]:
    """Return changed paths that would let a PR alter its own gate evidence."""
    return sorted(p for p in paths
                  if any(p == prefix or p.startswith(prefix)
                         for prefix in PROTECTED_GATE_PREFIXES))


def parse_hhmm(text: str) -> int:
    m = re.match(r"^(\d{1,2}):(\d{2})$", text.strip())
    if not m:
        raise ValueError(f"bad HH:MM: {text!r}")
    h, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= minute <= 59):
        raise ValueError(f"bad HH:MM: {text!r}")
    return h * 60 + minute


def in_release_window(now: datetime, start: str = WINDOW_START) -> bool:
    minutes = now.hour * 60 + now.minute
    return minutes >= parse_hhmm(start)


def quiet_enough(now: datetime, last_commit_epoch: float, quiet_min: int = QUIET_MIN) -> bool:
    return (now.timestamp() - float(last_commit_epoch)) >= quiet_min * 60


def render_release_notes(*, version: str, date: str, base: str, head: str,
                         prs: list[dict], commits: list[tuple[str, str]],
                         evidence: list[dict], config: dict[str, str],
                         previous_version: str) -> str:
    groups: dict[str, list[tuple[str, str]]] = {}
    for sha, subject in commits:
        groups.setdefault(classify_commit(subject), []).append((sha, subject))
    order = ["feat", "fix", "perf", "docs", "test", "chore", "other"]
    titles = {"feat": "新功能", "fix": "修复", "perf": "性能", "docs": "文档",
              "test": "测试", "chore": "维护", "other": "其他"}
    lines = [
        f"# 鲲语 AI 会议主持 — {version} 发布（{date}）",
        "",
        f"> 状态：**{version} 发布**；上一版本 `{previous_version}`。",
        f"> 代码坐标：`{head[:8]}`（`{version}` annotated tag），基线 `{base}`。",
        f"> 生产配置：avatar `{config.get('avatar_id', '?')}` / voice `{config.get('REF_FILE', '?')}`"
        f" / tts `{config.get('tts', '?')}` / llm `{config.get('llm_model', '?')}`。",
        "> 本文件由 `scripts/release_agent.py` 自动生成；验证证据见文末。",
        "",
        "## 1. 本版变更",
        "",
    ]
    if not groups:
        lines.append("- 无代码变更。")
    for kind in order:
        rows = groups.get(kind)
        if not rows:
            continue
        lines.append(f"### {titles.get(kind, kind)}")
        lines.append("")
        for sha, subject in rows:
            lines.append(f"- `{sha}` {subject}")
        lines.append("")
    if prs:
        lines += ["## 2. 合并的 PR / 分支", "", "| 分支 | 提交 | 门禁 |", "|---|---|---|"]
        for pr in prs:
            lines.append(f"| `{pr.get('ref')}` | `{str(pr.get('sha'))[:8]}` | {pr.get('gate', '-')} |")
        lines.append("")
    lines += [
        "## 3. 发布前验证（全部门禁 + 全量测试 + UI）",
        "",
        "| 检查 | 结果 | 证据 |",
        "|---|---|---|",
    ]
    for item in evidence:
        lines.append(f"| {item.get('name')} | **{item.get('status')}** | `{item.get('artifact', '-')}` |")
    lines += [
        "",
        "## 4. 部署与回滚",
        "",
        "- 发布动作：`systemctl restart kunyu-app` 后轮询 `https://127.0.0.1:8010/api/host/status`；",
        "- 回滚：`git reset --hard <上一版本 tag>`（本轮为 "
        f"`{previous_version}`）+ `systemctl restart kunyu-app`；",
        "- 数据（纪要/KB/admin.db）不随代码回滚，需要单独恢复。",
        "",
    ]
    return "\n".join(lines)


# ── 报告与日志 ────────────────────────────────────────────────────────────
class Report:
    def __init__(self, run_id: str):
        self.run_id = run_id
        self.data: dict = {
            "id": run_id,
            "started": iso(),
            "result": "RUNNING",
            "reason": "",
            "preflight": {},
            "scan": {"candidates": [], "skipped": []},
            "merges": [],
            "gates": [],
            "release": None,
            "next": "",
        }

    def gate(self, name: str, status: str, artifact: str = "", note: str = "") -> None:
        self.data["gates"].append(
            {"name": name, "status": status, "artifact": artifact, "note": note})

    def finish(self, result: str, reason: str = "", next_action: str = "") -> None:
        self.data.update(result=result, reason=reason, next=self.data["next"] or next_action)
        self.data["finished"] = iso()

    def write(self) -> Path:
        ensure_state()
        out = STATE_DIR / "reports" / self.run_id
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.json").write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        md = self._markdown()
        (out / "report.md").write_text(md, encoding="utf-8")
        (STATE_DIR / "latest.md").write_text(md, encoding="utf-8")
        (STATE_DIR / "latest.json").write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        return out

    def _markdown(self) -> str:
        d = self.data
        lines = [
            f"# 发布代理运行报告 {d['id']}",
            "",
            f"- 结果：**{d['result']}**" + (f"（{d['reason']}）" if d.get("reason") else ""),
            f"- 开始：{d['started']}　结束：{d.get('finished', '-')}",
            f"- 时区：{TZ_NAME}　窗口起点：{WINDOW_START}　静默：{QUIET_MIN} 分钟",
            "",
            "## 前置检查",
            "",
        ]
        for k, v in (d.get("preflight") or {}).items():
            lines.append(f"- {k}: `{v}`")
        lines += ["", "## 队列", ""]
        cands = d["scan"].get("candidates") or []
        if cands:
            lines += ["| 分支 | 提交 | 相对 main |", "|---|---|---|"]
            for c in cands:
                lines.append(f"| `{c['ref']}` | `{c['sha'][:8]}` | +{c['ahead']} |")
        else:
            lines.append("- （空）")
        skipped = d["scan"].get("skipped") or []
        if skipped:
            lines += ["", "跳过："] + [f"- `{s}`" for s in skipped]
        lines += ["", "## 合并与门禁", ""]
        if d["merges"]:
            lines += ["| 分支 | 结果 | 说明 |", "|---|---|---|"]
            for m in d["merges"]:
                lines.append(f"| `{m['ref']}` | {m['result']} | {m.get('note', '')} |")
        else:
            lines.append("- 本轮无合并。")
        lines += ["", "## 门禁明细", ""]
        if d["gates"]:
            lines += ["| 检查 | 结果 | 证据 | 说明 |", "|---|---|---|---|"]
            for g in d["gates"]:
                lines.append(
                    f"| {g['name']} | **{g['status']}** | `{g.get('artifact', '-')}` | {g.get('note', '')} |")
        else:
            lines.append("- 本轮未跑门禁。")
        rel = d.get("release")
        if rel:
            lines += ["", "## 发布", ""]
            for k, v in rel.items():
                lines.append(f"- {k}: `{v}`")
        lines += ["", "## 下一步", "", d.get("next") or "-", ""]
        return "\n".join(lines)


def setup_logging() -> logging.Logger:
    ensure_state()
    log = logging.getLogger("release_agent")
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    fh = RotatingFileHandler(STATE_DIR / "logs" / "agent.log",
                             maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
    log.addHandler(fh)
    log.addHandler(sh)
    return log


class Busy(Exception):
    pass


_RUN_LOCK_HELD: set[str] = set()


def _run_lock_key(path: Path) -> str:
    try:
        return str(Path(path).resolve())
    except OSError:
        return str(path)


class RunLock:
    """非阻塞 flock；systemd oneshot 之外的并发（人工运行）也会被挡住。"""

    def __init__(self, path: Path):
        self.path = path
        self.fh = None

    def __enter__(self):
        ensure_state()
        self.fh = open(self.path, "w")
        try:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.fh.close()
            self.fh = None
            raise Busy("another release_agent run holds the lock")
        self.fh.write(f"{os.getpid()} {iso()}\n")
        self.fh.flush()
        _RUN_LOCK_HELD.add(_run_lock_key(self.path))
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        finally:
            self.fh.close()
            self.fh = None
            _RUN_LOCK_HELD.discard(_run_lock_key(self.path))


# ── 隔离克隆（PR 合并与门禁都在这里，只有发布才碰生产工作区） ───────────────
class Integration:
    def __init__(self, log: logging.Logger):
        self.log = log
        self.path = STATE_DIR / "integration"
        self.remote = REMOTE

    # -- setup ---------------------------------------------------------
    def ensure(self) -> None:
        if (self.path / ".git").exists():
            self._ensure_exclude()
            self.link_runtime()
            return
        if self.path.exists():
            shutil.rmtree(self.path)
        self.log.info("create integration clone at %s", self.path)
        git("clone", "--shared", "--quiet", str(ROOT), str(self.path), check=True)
        git_clone("config", "user.name", "kunyu-release", cwd=self.path, check=True)
        git_clone("config", "user.email", "release@kuntai.local", cwd=self.path, check=True)
        remote_url = git_out("remote", "get-url", self.remote)
        git_clone("remote", "add", "upstream", remote_url, cwd=self.path)
        self._ensure_exclude()
        self.link_runtime()
        # 以当前生产 main 为起点建立集成分支
        git_clone("checkout", "-B", INTEGRATION_BRANCH, BRANCH, cwd=self.path, check=True)

    def _ensure_exclude(self) -> None:
        exclude = self.path / ".git" / "info" / "exclude"
        lines = ["/config.yaml", "/.env", "/VERSION", "/certs/", "/meeting_host/",
                 "/data/", "/logs/", "/optimization/", "/models/", "/evidence/",
                 "/tests/baseline/20*", "/web/baseline/local"]
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        have = set(text.splitlines())
        missing = [line for line in lines if line not in have]
        if not missing:
            return
        with exclude.open("a", encoding="utf-8") as fh:
            fh.write("\n# release_agent: 部署专属文件/运行目录不进 git status\n")
            fh.write("\n".join(missing) + "\n")

    def link_runtime(self) -> None:
        # 门禁/测试依赖一些“部署本地、不进 git”的目录（optimization 质量证据、
        # 声纹 vendor、模型、形象、配置、证书）。用软链让克隆具备与生产一致的
        # 运行时，同时保持克隆的 git status 干净。目录可能“部分被 git 跟踪”，
        # 所以按条目补齐，而不是整目录替换。
        files = {
            "config.yaml": ROOT / "config.yaml",
            ".env": ROOT / ".env",
            "VERSION": ROOT / "VERSION",
        }
        for rel, src in files.items():
            dst = self.path / rel
            if dst.exists() or dst.is_symlink() or not src.exists():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.symlink_to(src)
        for rel in ("certs", "data/avatars", "optimization", "models", "evidence",
                    "tests/baseline", "web/baseline", "web/assets/vendor/ort"):
            src = ROOT / rel
            if src.is_dir():
                skip = {"gates"} if rel == "tests/baseline" else set()
                self._link_tree(src, self.path / rel, depth=2, skip=skip)
        for rel in ("data/actions", "meeting_host/minutes", "meeting_host/tmp",
                    "meeting_host/show", "meeting_host/gates", "logs"):
            (self.path / rel).mkdir(parents=True, exist_ok=True)
        actions = self.path / "data" / "actions" / "actions.json"
        if not actions.exists():
            actions.write_text("[]\n", encoding="utf-8")

    def _link_tree(self, src_dir: Path, dst_dir: Path, depth: int,
                   skip: set[str] | None = None) -> None:
        dst_dir.mkdir(parents=True, exist_ok=True)
        skip = skip or set()
        for child in src_dir.iterdir():
            if child.name == "__pycache__" or child.name in skip:
                continue
            target = dst_dir / child.name
            if target.exists() or target.is_symlink():
                if child.is_dir() and target.is_dir() and depth > 1:
                    self._link_tree(child, target, depth - 1, skip)
                continue
            target.symlink_to(child)

    def git(self, *args: str, timeout: float = 300, check: bool = False):
        return git_clone(*args, cwd=self.path, timeout=timeout, check=check)

    def out(self, *args: str, timeout: float = 300) -> str:
        return self.git(*args, timeout=timeout, check=True).stdout.strip()

    # -- sync ----------------------------------------------------------
    def sync_from_main(self) -> None:
        # 清掉上一轮 UI 门禁遗留的未跟踪证据，避免挡住 merge。
        self.git("clean", "-fd", "tests/baseline/gates")
        self.git("fetch", "--prune", "--quiet", "origin",
                 f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
        p = self.git("merge", "--ff-only", f"origin/{BRANCH}")
        if p.returncode != 0:
            # main 与集成分支分叉（理论上不该发生）：显式合并一次。
            p = self.git("merge", "--no-ff", "-m", f"sync(main): merge origin/{BRANCH}",
                         f"origin/{BRANCH}")
            if p.returncode != 0:
                raise RuntimeError(f"cannot sync main into integration: {p.stderr[:300]}")

    def fetch_pr_refs(self) -> None:
        p = self.git("fetch", "--prune", "--quiet", "upstream", PR_REFSPEC)
        if p.returncode != 0 and not re.search(
                r"couldn't find remote ref|not our ref|no such ref", p.stderr, re.I):
            self.log.warning("fetch pr refs failed: %s", p.stderr.strip()[:300])

    # -- scan ----------------------------------------------------------
    def scan(self) -> tuple[list[dict], list[str]]:
        self.fetch_pr_refs()
        refs = []
        for r in self.out("for-each-ref",
                          "--format=%(refname:short)%09%(objectname)%09%(committerdate:unix)",
                          "refs/remotes/origin", "refs/remotes/upstream").splitlines():
            parts = r.split("\t")
            if len(parts) == 3:
                refs.append({"ref": parts[0], "sha": parts[1], "ctime": float(parts[2])})
        candidates, skipped = [], []
        active = checked_out_branches() if \
            os.getenv("KUNYU_RELEASE_SKIP_ACTIVE_WORKTREES", "1") == "1" else set()
        for item in refs:
            name = item["ref"]
            short = name.split("/", 1)[1] if "/" in name else name
            if name in (f"origin/{BRANCH}", f"upstream/{BRANCH}", INTEGRATION_BRANCH) \
                    or short in (BRANCH, INTEGRATION_BRANCH):
                continue
            if is_blocked_branch(short, os.getenv("KUNYU_RELEASE_BRANCH_BLACKLIST", "")):
                skipped.append(f"{name} (blacklist)")
                continue
            if name.startswith("origin/") and short in active:
                # 另一个 worktree 正在用它干活，不是“已提交的 PR”。
                skipped.append(f"{name} (checked out in a worktree)")
                continue
            if self.git("merge-base", "--is-ancestor", item["sha"], INTEGRATION_BRANCH).returncode == 0:
                continue  # 已合入
            ahead = self.out("rev-list", "--count", f"{INTEGRATION_BRANCH}..{item['sha']}")
            if int(ahead or 0) == 0:
                continue
            item["ref"] = short if name.startswith("origin/") else name
            item["ahead"] = int(ahead)
            candidates.append(item)
        candidates.sort(key=lambda c: (c["ctime"], c["ref"]))
        return candidates, skipped

    # -- merge ---------------------------------------------------------
    def changed_paths(self, pre: str, post: str = "HEAD") -> list[str]:
        return self.out("diff", "--name-only", pre, post).splitlines()

    def merge_candidate(self, cand: dict) -> tuple[bool, str, list[str]]:
        pre = self.out("rev-parse", "HEAD")
        p = self.git("merge", "--no-ff", "-m", f"merge(pr): {cand['ref']}", cand["sha"])
        if p.returncode != 0:
            self.git("merge", "--abort")
            self.git("reset", "--hard", pre)
            return False, "merge conflict", []
        return True, "", self.changed_paths(pre)

    def rollback_to(self, sha: str) -> None:
        self.git("reset", "--hard", sha)
        self.git("clean", "-fd", "tests/baseline/gates")

    def amend_with_artifacts(self, files: list[Path]) -> None:
        rel = [str(p.relative_to(self.path)) for p in files if p.exists()]
        if not rel:
            return
        self.git("add", *rel)
        self.git("commit", "--amend", "--no-edit")


# ── 门禁执行 ──────────────────────────────────────────────────────────────
class Gates:
    def __init__(self, integ: Integration, report: Report, log: logging.Logger):
        self.integ = integ
        self.report = report
        self.log = log
        self.out_root = STATE_DIR / "gates" / report.run_id

    def _run(self, cmd: list[str], *, cwd: Path, env_extra: dict | None = None,
             timeout: float = 3600, log_name: str = "gate.log") -> tuple[int, Path]:
        self.out_root.mkdir(parents=True, exist_ok=True)
        log_path = self.out_root / log_name
        log_path.parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env.update({"TORCH_DEVICE_BACKEND_AUTOLOAD": "0"})
        env.update(env_extra or {})
        with log_path.open("w", encoding="utf-8") as fh:
            p = subprocess.run(cmd, cwd=str(cwd), env=env, stdout=fh,
                               stderr=subprocess.STDOUT, timeout=timeout)
        return p.returncode, log_path

    def _gate(self, ts: str, args: list[str], *, env_extra: dict | None = None,
              name: str = "", timeout: float = 3600) -> dict:
        out_dir = self.out_root / ts
        cmd = [PYTHON, str(self.integ.path / "scripts/optimization_gate.py"),
               *args, "--baseline", str(self.integ.path / BASELINE),
               "--timestamp", ts, "--output-dir", str(out_dir)]
        rc, log_path = self._run(cmd, cwd=self.integ.path, env_extra=env_extra,
                                 timeout=timeout, log_name=f"{ts}.log")
        is_dry_run = "--dry-run" in args
        unit_required = (not is_dry_run) and "--skip-unit" not in args
        status, note = gate_outcome(out_dir, ts, rc, log_path,
                                    components=_gate_expected_components(args),
                                    unit_required=unit_required,
                                    allow_dry_run_log=is_dry_run)
        artifact = out_dir / f"{ts}.GATE.md"
        if not artifact.exists():
            artifact = log_path
        self.report.gate(name or ts, status, str(artifact), note)
        return {"name": name or ts, "status": status, "rc": rc,
                "out_dir": out_dir, "ts": ts, "note": note, "log": log_path}

    def text_gate(self, prefix: str, *, refs_only: bool) -> bool:
        """AGENTS/docs 引用与现网一致性门（agent_text_gate.py）。

        PR 快车道用 refs_only：只验文档引用/基线目录/依赖 pin，不探 8010 等在线服务；
        发布前（release_verify）跑全量，包含 fps/端口/服务探活。
        """
        args = ["--refs-only"] if refs_only else []
        rc, log_path = self._run(
            [PYTHON, str(self.integ.path / "scripts/agent_text_gate.py"), *args],
            cwd=self.integ.path, timeout=180, log_name=f"{prefix}-text-gate.log")
        status = "PASS" if rc == 0 else "FAIL"
        self.report.gate(f"text-gate({prefix})", status, str(log_path),
                         "" if rc == 0 else "agent_text_gate 报硬违规，见日志")
        return rc == 0

    def rules_gate(self, prefix: str) -> bool:
        rc, log_path = self._run(
            [PYTHON, str(self.integ.path / "scripts/rules_gate.py"),
             "--root", str(self.integ.path)],
            cwd=self.integ.path, timeout=180, log_name=f"{prefix}-rules-gate.log")
        status = "PASS" if rc == 0 else "FAIL"
        self.report.gate(f"rules-gate({prefix})", status, str(log_path),
                         "" if rc == 0 else "rules_gate 报硬违规，见日志")
        return rc == 0

    def fast(self, prefix: str, managed: bool) -> bool:
        ok = True
        r = self._gate(f"{prefix}-dry", ["--dry-run"], name="dry-run")
        ok &= r["status"] == "PASS"
        r = self._gate(f"{prefix}-unit", ["--unit-only"], name="unit-only")
        ok &= r["status"] == "PASS"
        ok &= self.text_gate(prefix, refs_only=True)
        ok &= self.rules_gate(prefix)
        if FULL_UNIT_PER_PR:
            u = self.full_unittest(f"{prefix}-full-unittest")
            ok &= u["status"] == "PASS"
        if managed:
            ok &= self.components(f"{prefix}-components")
            ok &= self.e2e_pair(f"{prefix}-e2e")
        return ok

    def components(self, prefix: str) -> bool:
        r = self._gate(f"{prefix}-components", ["--components", "asr,tts,llm,render"],
                       name="components(asr,tts,llm,render)")
        return r["status"] == "PASS"

    def _test_modules(self) -> list[str]:
        mods = [f"tests.{p.stem}" for p in sorted((self.integ.path / "tests").glob("test_*.py"))]
        for sub in ("kb", "optimization"):
            d = self.integ.path / "tests" / sub
            if d.is_dir():
                mods += [f"tests.{sub}.{p.stem}" for p in sorted(d.glob("test_*.py"))]
        return mods

    def _unittest_module(self, module: str, log_rel: str, timeout: float = 900) -> tuple[bool, Path, str]:
        rc, log_path = self._run([PYTHON, "-m", "unittest", module],
                                 cwd=self.integ.path, timeout=timeout, log_name=log_rel)
        text = log_path.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"Ran (\d+) tests?", text)
        ran = m.group(1) if m else "0"
        skipped = re.search(r"OK \(skipped=(\d+)\)", text)
        all_skipped = bool(skipped and int(ran or 0) <= int(skipped.group(1)))
        ok = (rc == 0 and "FAILED" not in text and "Ran 0 tests" not in text
              and not all_skipped)
        return ok, log_path, ran

    def full_unittest(self, prefix: str) -> dict:
        """全量单测。

        先跑一次 ``unittest discover``。若失败，把失败模块逐个在独立进程里重跑：
        许多失败是模块间全局状态/负载导致的顺序污染（例如 test_remote_m150 在线程/
        时延用例上互相影响），独立重跑能区分“真回归”与“顺序抖动”。只有独立重跑
        仍失败才判 FAIL；报告里写明 full-run 与 isolated rerun 的差异。
        """
        attempts = max(1, int(os.getenv("KUNYU_RELEASE_UNITTEST_RETRIES", "2")))
        rc, log_path = self._run(
            [PYTHON, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-p", "test_*.py"],
            cwd=self.integ.path, timeout=3600, log_name=f"{prefix}.full.txt")
        text = log_path.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"Ran (\d+) tests?", text)
        total_ran = m.group(1) if m else "?"
        if rc == 0 and "FAILED" not in text:
            skipped = re.search(r"OK \(skipped=(\d+)\)", text)
            all_skipped = bool(skipped and m
                               and int(m.group(1)) <= int(skipped.group(1)))
            if m and int(m.group(1)) > 0 and not all_skipped:
                self.report.gate("full unittest", "PASS", str(log_path),
                                 f"ran={total_ran}, full-run green")
                return {"name": "full unittest", "status": "PASS", "log": log_path,
                        "note": f"ran={total_ran}"}
            reason = "all skipped" if all_skipped else "no tests ran"
            self.report.gate("full unittest", "FAIL", str(log_path),
                             f"ran={total_ran}, {reason}")
            return {"name": "full unittest", "status": "FAIL", "log": log_path,
                    "note": f"ran={total_ran}, {reason}"}

        mods = failing_test_modules(text)
        rerun_ok, rerun_fail = [], []
        out_dir = self.out_root / f"{prefix}.rerun"
        for mod in mods:
            ok = False
            for attempt in range(1, attempts + 1):
                ok, mod_log, _ran = self._unittest_module(
                    mod, f"{out_dir.name}/{mod.replace('.', '_')}.a{attempt}.log")
                if ok:
                    break
            (rerun_ok if ok else rerun_fail).append(mod)
        if mods and not rerun_fail:
            note = (f"ran={total_ran}; full-run had {len(mods)} module(s) "
                    f"order/load flakes, isolated rerun green")
            self.report.gate("full unittest", "PASS", str(log_path), note)
            return {"name": "full unittest", "status": "PASS", "log": log_path, "note": note}
        note = (f"ran={total_ran}; full-run failures={len(mods)}, "
                f"isolated rerun still failing: {', '.join(rerun_fail) or 'n/a'}")
        self.report.gate("full unittest", "FAIL", str(log_path), note)
        return {"name": "full unittest", "status": "FAIL", "log": log_path, "note": note}

    def e2e_pair(self, prefix: str) -> bool:
        if SKIP_E2E or os.getenv("KUNYU_RELEASE_SKIP_E2E", "0") == "1":
            self.report.gate("E2E-A/B", "SKIP", "", "KUNYU_RELEASE_SKIP_E2E=1（人工维护）")
            return True
        avatar = read_config_value("avatar_id") or "wave_stage_man"
        cache_src = ROOT / "meeting_host" / "cache"
        if not (cache_src / "clips" / avatar).is_dir():
            self.report.gate("E2E-A/B", "FAIL",
                             str(cache_src), f"固定缓存没有 avatar={avatar} 的 clip，先 prebuild-cache")
            return False
        work = Path(tempfile.mkdtemp(prefix="kunyu-e2e-", dir=str(STATE_DIR)))
        cache_a = work / "cache-a"
        cache_b = work / "cache-b"
        try:
            shutil.copytree(cache_src, cache_a, symlinks=True, copy_function=_link_or_copy)
            shutil.copytree(cache_a, cache_b, symlinks=True, copy_function=_link_or_copy)
            removed = _remove_miss_clips(cache_b, E2E_MISS_TEXT)
            if removed == 0:
                self.report.gate("E2E-B", "FAIL", str(cache_b),
                                 f"缓存里找不到 miss 文本 {E2E_MISS_TEXT!r} 的 clip")
                return False
            app = IsolatedApp(self.integ.path, E2E_PORT, self.log)
            try:
                app.start(cache_a)
                a = self._gate(
                    f"{prefix}-e2e-a",
                    ["--components", "e2e", "--skip-unit",
                     "--target-final-audio", "0.5", "--target-opening-audio", "0.5"],
                    env_extra=app.gate_env(), name="E2E-A 全缓存(0.5/0.5)", timeout=1800)
                app.stop()
                if a["status"] != "PASS":
                    return False
                app.start(cache_b)
                b = self._gate(
                    f"{prefix}-e2e-b",
                    ["--components", "e2e", "--skip-unit",
                     "--target-final-audio", "3.2", "--target-opening-audio", "0.5"],
                    env_extra=app.gate_env(), name="E2E-B 缓存 miss(3.2/0.5)", timeout=1800)
                app.stop()
                return b["status"] == "PASS"
            finally:
                app.stop()
        except Exception as exc:  # pragma: no cover - 环境问题按 FAIL 报告
            self.log.exception("E2E setup failed")
            self.report.gate("E2E-A/B", "FAIL", str(work), f"isolated setup: {exc}")
            return False
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def ui(self) -> bool:
        ok = True
        gates_dir = self.integ.path / "tests" / "baseline" / "gates"
        before = {p.name for p in gates_dir.glob("*")} if gates_dir.is_dir() else set()
        specs = [
            ("show_control_gate", [PYTHON, str(self.integ.path / "tests/tools/show_control_gate.py"),
                                   "--id", f"SHOW-{self.out_root.name}"],
             "show control gate (Playwright)"),
            ("audit_ui", [PYTHON, str(self.integ.path / "tests/tools/playback_audit_20261206/audit_ui.py"),
                          "--id", f"UI-{self.out_root.name}"],
             "playback UI click-through (Playwright)"),
            ("manage_settings_ui", [PYTHON, "-m", "unittest", "tests.test_manage_settings_ui"],
             "manage settings UI (Playwright)"),
        ]
        for key, cmd, label in specs:
            rc, log_path = self._run(cmd, cwd=self.integ.path, timeout=1800,
                                     log_name=f"{key}.log")
            status = "PASS" if rc == 0 else "FAIL"
            self.report.gate(label, status, str(log_path))
            ok &= status == "PASS"
        # UI 门禁把证据写在克隆的 gates 目录；复制到 STATE，发布提交时再收进去。
        dest = self.out_root / "ui"
        dest.mkdir(parents=True, exist_ok=True)
        after = {p.name for p in gates_dir.glob("*")} if gates_dir.is_dir() else set()
        for name in sorted(after - before):
            src = gates_dir / name
            if src.is_file():
                shutil.copy2(src, dest / name)
        return ok

    def speech(self) -> bool:
        out_dir = self.out_root / "speech"
        rc, log_path = self._run(
            [PYTHON, str(self.integ.path / "scripts/speech_gate.py"),
             "--timestamp", f"{self.out_root.name}-speech", "--out-dir", str(out_dir)],
            cwd=self.integ.path, timeout=600, log_name="speech.log")
        self.report.gate("speech/caption gate", "PASS" if rc == 0 else "FAIL", str(out_dir))
        return rc == 0

    def release_verify(self) -> bool:
        """发布前全量：五道门 + 全量单测 + UI + speech。"""
        ok = True
        for ts, args, name in [
            (f"{self.out_root.name}-dryrun", ["--dry-run"], "dry-run"),
            (f"{self.out_root.name}-unitonly", ["--unit-only"], "unit-only"),
            (f"{self.out_root.name}-components", ["--components", "asr,tts,llm,render"],
             "components(asr,tts,llm,render)"),
        ]:
            r = self._gate(ts, args, name=name)
            ok &= r["status"] == "PASS"
        ok &= self.e2e_pair(f"{self.out_root.name}-rel")
        ok &= self.text_gate(f"{self.out_root.name}-rel", refs_only=False)
        ok &= self.rules_gate(f"{self.out_root.name}-rel")
        ok &= self.full_unittest(f"{self.out_root.name}-release-unittest")["status"] == "PASS"
        ok &= self.speech()
        ok &= self.ui()
        return ok


def failing_test_modules(text: str) -> list[str]:
    """从 unittest 输出里提取失败的测试模块（去掉 Class 段）。"""
    mods = set()
    for line in text.splitlines():
        if not line.startswith(("FAIL: ", "ERROR: ")):
            continue
        m = re.search(r"\((tests\.[^)]+)\)", line)
        if m:
            mods.add(m.group(1).rsplit(".", 1)[0])
    return sorted(mods)


def _gate_expected_components(args: list[str]) -> list[str] | None:
    """Return the components a gate invocation must prove PASS for.

    ``--dry-run``/``--unit-only`` do not cover benchmark components.  When
    ``--components`` is absent the producer's own component list is still
    validated, but no fixed list is required by the caller.
    """
    if "--dry-run" in args or "--unit-only" in args:
        return []
    if "--components" in args:
        idx = args.index("--components")
        if idx + 1 >= len(args):
            return None
        return [x.strip() for x in args[idx + 1].split(",") if x.strip()]
    return None


def _gate_payload_problem(data: dict, ts: str,
                          components: list[str] | None = None,
                          unit_required: bool = False) -> str | None:
    """Return why a gate JSON is not acceptable evidence, or None when valid."""
    if data.get("schema") != "kunyu.optimization_gate.v1":
        return f"bad gate schema: {data.get('schema')!r}"
    if data.get("run") != ts:
        return f"run mismatch: expected {ts!r}, got {data.get('run')!r}"
    failures = data.get("failures", [])
    if not isinstance(failures, list):
        return "bad failures field"
    if failures:
        return f"failures={len(failures)}"
    unit_failures = data.get("unit_failures")
    if unit_failures:
        n = len(unit_failures) if isinstance(unit_failures, list) else unit_failures
        return f"unit_failures={n}"
    status = data.get("status")
    if status != "PASS":
        return f"status={status!r}"

    listed = data.get("components", [])
    if listed is None:
        listed = []
    if not isinstance(listed, list):
        return "bad components field"
    listed = [str(c) for c in listed]
    cstatus = data.get("component_status", {})
    if cstatus is None:
        cstatus = {}
    if not isinstance(cstatus, dict):
        return "bad component_status field"
    for comp, st in cstatus.items():
        if st not in ("PASS", "WARN"):
            return f"component {comp} status={st!r}"
    known = list(dict.fromkeys(listed + list(components or [])))
    for comp in known:
        if comp not in cstatus:
            return f"component missing: {comp}"
        if cstatus.get(comp) not in ("PASS", "WARN"):
            return f"component {comp} status={cstatus.get(comp)!r}"

    checks = data.get("checks", [])
    if checks is None:
        checks = []
    if not isinstance(checks, list):
        return "bad checks field"
    for check in checks:
        if not isinstance(check, dict):
            return "bad check entry"
        st = check.get("status")
        if st == "FAIL":
            return f"check FAIL: {check.get('id')}"
        if st not in ("PASS", "WARN", "SKIP"):
            return f"bad check status: {st!r}"
    for comp in known:
        subset = [c for c in checks if c.get("component") == comp]
        if not subset:
            return f"component {comp} has no checks"
        if any(c.get("status") == "FAIL" for c in subset):
            return f"component {comp} check FAIL"
        if not any(c.get("status") in ("PASS", "WARN") for c in subset):
            return f"component {comp} all skipped"

    unit = data.get("unit_tests")
    unit_ok = False
    if unit is None:
        if unit_required:
            return "unit_tests missing"
    else:
        if not isinstance(unit, dict):
            return "bad unit_tests field"
        if unit.get("status") != "PASS":
            return f"unit_tests status={unit.get('status')!r}"
        rows = unit.get("tests")
        if not isinstance(rows, list) or not rows:
            return "unit_tests has no rows"
        if any(not isinstance(r, dict) for r in rows):
            return "bad unit_tests row"
        if any(r.get("status") == "FAIL" for r in rows):
            return "unit test row FAIL"
        if any(r.get("status") not in ("PASS", "SKIP") for r in rows):
            return "bad unit test row status"
        if not any(r.get("status") == "PASS" for r in rows):
            return "all unit tests skipped"
        unit_ok = True

    if unit_required and not unit_ok:
        return "unit tests not executed"
    if not any(c.get("status") == "PASS" for c in checks) and not unit_ok:
        return "no PASS evidence (empty or all skipped)"
    return None


def gate_outcome(out_dir: Path, ts: str, rc: int,
                 log_path: Path | None = None,
                 components: list[str] | None = None,
                 expected_components: list[str] | None = None,
                 unit_required: bool = False,
                 allow_dry_run_log: bool = False) -> tuple[str, str]:
    if expected_components is not None:
        components = expected_components
    path = out_dir / f"{ts}.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            return "FAIL", f"invalid gate json: {exc}"
        if not isinstance(data, dict):
            return "FAIL", "invalid gate json: root is not an object"
        problem = _gate_payload_problem(data, ts, components,
                                        unit_required=unit_required)
        if rc != 0:
            fails = data.get("failures")
            if isinstance(fails, list) and fails:
                return "FAIL", f"failures={len(fails)}"
            return "FAIL", f"gate exit={rc}"
        if problem:
            return "FAIL", problem
        return "PASS", ""
    # --dry-run prints an explicit conclusion and writes no JSON.  Any other
    # zero-exit run without a machine-readable payload is missing evidence,
    # even if a dry-run log line can be found in the output.
    text = ""
    if log_path and log_path.exists():
        text = log_path.read_text(encoding="utf-8", errors="replace")
    if (allow_dry_run_log and rc == 0 and "DRY RUN: OK" in text
            and "DRY RUN: FAILED" not in text):
        return "PASS", "dry-run self-check OK (no artifact)"
    if rc != 0:
        return "FAIL", f"gate exit={rc}, no json"
    return "FAIL", "gate exit=0, missing verification json"


def _link_or_copy(src: str, dst: str) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _remove_miss_clips(cache_root: Path, marker: str) -> int:
    removed = 0
    clips = cache_root / "clips"
    if not clips.is_dir():
        return 0
    for meta in clips.glob("*/*/meta.json"):
        try:
            if marker in meta.read_text(encoding="utf-8"):
                shutil.rmtree(meta.parent)
                removed += 1
        except Exception:
            continue
    return removed


class IsolatedApp:
    """从集成分支起一个隔离 8010 实例（E2E 用），不碰生产进程与数据。"""

    def __init__(self, code_root: Path, port: int, log: logging.Logger):
        self.code = code_root
        self.port = port
        self.log = log
        self.proc: subprocess.Popen | None = None
        self.cache_dir: Path | None = None
        self.log_fh = None

    def scheme(self) -> str:
        return "https" if read_config_value("ssl_cert") else "http"

    def gate_env(self) -> dict:
        return {
            "BENCH_API": f"{self.scheme()}://127.0.0.1:{self.port}",
            "KUNYU_E2E_PCM_TIMING": "1",
            "KUNYU_LOG_FILE": str(self.code / "logs" / "livetalking.log"),
        }

    def start(self, cache_dir: Path) -> None:
        self.stop()
        avatar = read_config_value("avatar_id") or "wave_stage_man"
        env = os.environ.copy()
        env.update({
            "KUNYU_LOG_DIR": str(self.code / "logs"),
            "KUNYU_TTS_WARMUP": "0",
            "HOST_FIXED_CACHE_DIR": str(cache_dir),
            "HOST_MINUTES_DIR": str(self.code / "meeting_host" / "minutes"),
            "SHOW_STATE_PATH": str(self.code / "meeting_host" / "show" / "state.json"),
            "TORCH_DEVICE_BACKEND_AUTOLOAD": "0",
        })
        log_path = self.code / "logs" / f"isolated-{self.port}.log"
        self.log_fh = log_path.open("a", encoding="utf-8")
        self.proc = subprocess.Popen(
            [PYTHON, str(self.code / "app.py"), "--transport", "webrtc",
             "--model", read_config_value("model") or "remote_m150",
             "--avatar_id", avatar, "--listenport", str(self.port),
             "--config", str(self.code / "config.yaml")],
            cwd=str(self.code), env=env, stdout=self.log_fh, stderr=subprocess.STDOUT,
            start_new_session=True)
        self.cache_dir = cache_dir
        if not self._wait_healthy(120):
            self.stop()
            raise RuntimeError(f"isolated app on {self.port} did not become healthy")
        self.log.info("isolated app ready on %s:%s cache=%s", self.scheme(), self.port, cache_dir)

    def _wait_healthy(self, timeout: float) -> bool:
        url = f"{self.scheme()}://127.0.0.1:{self.port}/api/host/status"
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc and self.proc.poll() is not None:
                return False
            try:
                if http_json(url, timeout=3).get("code") == 0:
                    return True
            except Exception:
                time.sleep(2)
        return False

    def stop(self) -> None:
        proc = self.proc
        self.proc = None
        if not proc:
            return
        try:
            proc.terminate()
            proc.wait(timeout=15)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        if self.log_fh:
            try:
                self.log_fh.close()
            except Exception:
                pass
            self.log_fh = None
        time.sleep(2)  # 让端口/子进程收干净，下一轮 E2E 才能重新绑定


# ── 发布代理 ──────────────────────────────────────────────────────────────
class Agent:
    def __init__(self, dry_run: bool = False, force_release: bool = False):
        self.dry_run = dry_run
        self.force_release = force_release
        self.log = setup_logging()
        self.report = Report(f"{now_local():%Y%m%d_%H%M%S}")
        self.integ = Integration(self.log)
        self.gates = Gates(self.integ, self.report, self.log)
        self.state = load_state()

    # -- 前置检查 -----------------------------------------------------
    def preflight(self) -> str | None:
        pf = self.report.data["preflight"]
        hold = STATE_DIR / "HOLD"
        pf["hold"] = hold.exists()
        if hold.exists():
            return "HOLD marker present"
        busy = gate_process_running()
        pf["other_gate"] = busy or "-"
        if busy:
            return f"another gate is running: {busy[:80]}"
        st = host_status()
        blocker = release_host_blocker(st)
        pf["host_status"] = blocker if blocker and blocker.startswith("8010") else "ok"
        pf["meeting_active"] = blocker == "a meeting is active"
        if blocker:
            return blocker
        dirty = git("status", "--porcelain", "--untracked-files=all").stdout.strip()
        pf["dirty_lines"] = len(dirty.splitlines()) if dirty else 0
        if dirty:
            return f"working tree dirty ({len(dirty.splitlines())} paths)"
        return None

    # -- 队列 ---------------------------------------------------------
    def run_pending(self) -> None:
        self.integ.ensure()
        self.integ.sync_from_main()
        candidates, skipped = self.integ.scan()
        self.report.data["scan"] = {
            "candidates": [{"ref": c["ref"], "sha": c["sha"], "ahead": c["ahead"]}
                           for c in candidates],
            "skipped": skipped,
        }
        blocked = self.state.setdefault("blocked", {})
        for cand in candidates:
            key = cand["ref"]
            prev = blocked.get(key)
            if prev and prev.get("sha") == cand["sha"]:
                self.report.data["merges"].append(
                    {"ref": key, "sha": cand["sha"], "result": "SKIP",
                     "note": f"blocked at same head ({prev.get('reason')})"})
                continue
            if self.dry_run:
                self.report.data["merges"].append(
                    {"ref": key, "sha": cand["sha"], "result": "PLAN", "note": "dry-run"})
                continue
            self.merge_one(cand, blocked)

    def merge_one(self, cand: dict, blocked: dict) -> None:
        key = cand["ref"]
        pre = self.integ.out("rev-parse", "HEAD")
        ok, note, changed = self.integ.merge_candidate(cand)
        if not ok:
            blocked[key] = {"sha": cand["sha"], "reason": note, "at": iso()}
            self.report.data["merges"].append(
                {"ref": key, "sha": cand["sha"], "result": "FAIL", "note": note})
            return
        managed = touches_managed(changed)
        protected = protected_gate_changes(changed)
        if protected:
            self.integ.rollback_to(pre)
            reason = "protected gate files changed: " + ", ".join(protected)
            blocked[key] = {"sha": cand["sha"], "reason": reason, "at": iso()}
            self.report.data["merges"].append(
                {"ref": key, "sha": cand["sha"], "result": "FAIL", "note": reason})
            self.log.warning("rejected %s: %s", key, reason)
            return
        prefix = f"PR-{slugify(key)}-{now_local():%Y%m%d_%H%M%S}"
        passed = self.gates.fast(prefix, managed)
        if passed:
            artifacts = self._collect_gate_artifacts(prefix)
            if artifacts:
                self.integ.amend_with_artifacts(artifacts)
            blocked.pop(key, None)
            self.report.data["merges"].append(
                {"ref": key, "sha": cand["sha"], "result": "PASS",
                 "note": "managed gates" if managed else "fast gates"})
            self.log.info("merged %s (%s)", key, "managed" if managed else "fast")
        else:
            self.integ.rollback_to(pre)
            blocked[key] = {"sha": cand["sha"], "reason": "gate failed", "at": iso()}
            self.report.data["merges"].append(
                {"ref": key, "sha": cand["sha"], "result": "FAIL",
                 "note": "gate failed; reverted"})
            self.log.warning("gate failed for %s; reverted", key)

    def _collect_gate_artifacts(self, prefix: str) -> list[Path]:
        out_root = self.gates.out_root
        dest_dir = self.integ.path / "tests" / "baseline" / "gates"
        dest_dir.mkdir(parents=True, exist_ok=True)
        copied = []
        for sub in sorted(out_root.glob(f"{prefix}*")):
            if not sub.is_dir():
                continue
            for name in (f"{sub.name}.json", f"{sub.name}.GATE.md"):
                src = sub / name
                if src.exists():
                    dst = dest_dir / name
                    shutil.copy2(src, dst)
                    copied.append(dst)
        return copied

    # -- 发布 ---------------------------------------------------------
    def release_reason(self) -> str | None:
        """返回 None 表示可以发布，否则是阻塞原因。"""
        now = now_local()
        if not self.force_release and not in_release_window(now, WINDOW_START):
            return f"before window {WINDOW_START} {TZ_NAME}"
        if self.state.get("last_release_date") == f"{now:%Y-%m-%d}" and not self.force_release:
            return "already released today"
        last = float(self.integ.out("log", "-1", "--format=%ct") or 0)
        if not self.force_release and not quiet_enough(now, last):
            return f"quiet period {QUIET_MIN}m not reached"
        merged = {m["ref"] for m in self.report.data["merges"] if m["result"] == "PASS"}
        pending = [c for c in self.report.data["scan"]["candidates"]
                   if c["ref"] not in merged]
        if pending:
            return f"{len(pending)} candidate(s) still in queue"
        return None

    def maybe_release(self) -> None:
        reason = self.release_reason()
        if reason:
            self.report.data["next"] = reason
            self.report.finish("OK", "no release", reason)
            return
        blocker = release_safety_blocker()
        if blocker:
            self.report.finish("SKIP", f"{blocker} before release", "retry next tick")
            return
        dirty = git("status", "--porcelain", "--untracked-files=all").stdout.strip()
        if dirty:
            self.report.finish("SKIP", "working tree dirty before release", "commit or stash first")
            return

        pre_head = git_out("rev-parse", "HEAD")
        last_tag = self._last_tag()
        rev_range = f"{last_tag}..HEAD" if last_tag else "HEAD"
        subjects = self.integ.out("log", rev_range, "--format=%s").splitlines()
        body_blob = self.integ.out("log", rev_range, "--format=%B")
        new_version = bump_version(last_tag or "v0.0.0", subjects, [body_blob])
        if not new_version:
            self.report.finish("OK", "no commits since last tag", "nothing to release")
            return
        if self.dry_run:
            self.report.data["release"] = {"version": new_version, "previous": last_tag,
                                           "dry_run": True}
            self.report.finish("DRY-RUN", f"would release {new_version}")
            return

        self.report.data["release"] = {"version": new_version,
                                       "previous": last_tag or "initial",
                                       "pre_head": pre_head}
        if not self.gates.release_verify():
            self.report.finish("FAIL", "release verification failed", "fix gates; no deploy")
            return
        blocker = release_safety_blocker()
        if blocker:
            self.report.finish("SKIP", f"{blocker} after verification", "retry next window")
            return

        pre_version = ""
        try:
            pre_version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        except Exception:
            pre_version = last_tag
        self._deploy(new_version, last_tag or "initial", rev_range, pre_head, pre_version)

    def _last_tag(self) -> str:
        p = self.integ.git("describe", "--tags", "--abbrev=0", "HEAD")
        return p.stdout.strip() if p.returncode == 0 else ""

    def _integration_head(self) -> str:
        return self.integ.out("rev-parse", "HEAD")

    def _deploy(self, version: str, previous: str, rev_range: str, pre_head: str,
                rollback_version: str) -> None:
        rel = self.report.data["release"]
        dirty = git("status", "--porcelain", "--untracked-files=no").stdout.strip()
        if dirty:
            self.report.finish("FAIL", "working tree dirty before deploy",
                               "commit or stash concurrent edits first")
            return
        today = f"{now_local():%Y%m%d}"
        notes_rel = Path("deploy") / "docs" / f"RELEASE-{version.lstrip('v')}-{today}.md"
        notes_path = ROOT / notes_rel
        int_head = self._integration_head()
        commits = [(line.split(" ", 1)[0], line.split(" ", 1)[1] if " " in line else "")
                   for line in self.integ.out("log", rev_range, "--format=%h %s").splitlines()]

        # 1) 把集成分支快进到生产 main（此时还没有任何提交被改写）
        git("fetch", "--no-tags", str(self.integ.path),
            f"+refs/heads/{INTEGRATION_BRANCH}:refs/remotes/kunyu-release/{INTEGRATION_BRANCH}",
            check=True)
        remote_ref = f"refs/remotes/kunyu-release/{INTEGRATION_BRANCH}"
        ff = git("merge", "--ff-only", remote_ref)
        if ff.returncode != 0:
            self.report.finish("FAIL", f"ff main failed: {ff.stderr.strip()[:200]}",
                               "manual merge needed")
            return

        # 2) 门禁证据 + 发布说明 + 版本号
        artifacts = self._copy_repo_artifacts()
        artifact_names = {p.name for p in artifacts}
        evidence = []
        for g in self.report.data["gates"]:
            base = Path(g.get("artifact") or "").name
            evidence.append({
                "name": g["name"], "status": g["status"],
                "artifact": f"tests/baseline/gates/{base}" if base in artifact_names else
                            (g.get("artifact") or "-"),
            })
        notes = render_release_notes(
            version=version, date=f"{now_local():%Y-%m-%d}", base=BASELINE,
            head=int_head, prs=self.report.data["merges"], commits=commits,
            evidence=evidence,
            config={"avatar_id": read_config_value("avatar_id"),
                    "REF_FILE": read_config_value("REF_FILE"),
                    "tts": read_config_value("tts"),
                    "llm_model": read_config_value("llm_model")},
            previous_version=previous)
        notes_path.parent.mkdir(parents=True, exist_ok=True)
        notes_path.write_text(notes, encoding="utf-8")
        (ROOT / "web" / "VERSION").write_text(version + "\n", encoding="utf-8")
        (ROOT / "VERSION").write_text(version + "\n", encoding="utf-8")
        add = ["web/VERSION", str(notes_rel), *[str(p.relative_to(ROOT)) for p in artifacts]]
        git("add", *add, check=True)
        git("commit", "-m", f"chore(release): {version}", check=True)
        release_head = git_out("rev-parse", "HEAD")

        # 3) tag；已存在同名 tag 说明人工发布过，回滚本地提交
        tag = git("tag", "-a", version, "-m", f"Kunyu release {version}")
        if tag.returncode != 0:
            self._rollback_local(pre_head, rollback_version, version,
                                 "tag exists/failed", restart=False,
                                 delete_tag=False, expected_head=release_head)
            return

        # 4) 重启 + 健康检查（统一走 restart_gate 空闲判据与共享锁）
        # --force only skips the release window/quiet period, never safety.
        self.log.info("restart %s for %s", SERVICE, version)
        gate = restart_gate.apply(source="release-agent", reason=f"release {version}",
                                  force=False,
                                  lock_dir=STATE_DIR, locked=True,
                                  log_path=STATE_DIR / "restarts.jsonl")
        if gate.get("status") != "ok":
            self._rollback_local(
                pre_head, rollback_version, version,
                f"restart {gate.get('status')}: {gate.get('reason') or 'failed'}",
                restart=(gate.get("status") != "deferred"),
                expected_head=release_head)
            return
        healthy = wait_healthy(240)
        if not healthy:
            self._rollback_local(pre_head, rollback_version, version,
                                 "health check failed after restart",
                                 expected_head=release_head)
            return

        # 5) 推送（部署健康后再推，推失败只告警不回滚）
        push_ok = True
        for args in (["push", REMOTE, BRANCH], ["push", REMOTE, f"refs/tags/{version}"]):
            pp = git(*args, timeout=600)
            if pp.returncode != 0:
                push_ok = False
                self.log.warning("push %s failed: %s", args, pp.stderr.strip()[:300])
        self.state["last_release_date"] = f"{now_local():%Y-%m-%d}"
        self.state["last_release"] = {"version": version, "at": iso(),
                                      "sha": git_out("rev-parse", "HEAD")}
        save_state(self.state)
        rel.update({"tag": version, "commit": git_out("rev-parse", "HEAD"),
                    "push": "ok" if push_ok else "failed", "notes": str(notes_rel)})
        self.report.finish("RELEASE",
                           f"{version} deployed" + ("" if push_ok else " (push failed)"))
        self.report.data["next"] = "release done"

    def _copy_repo_artifacts(self) -> list[Path]:
        dest = ROOT / "tests" / "baseline" / "gates"
        dest.mkdir(parents=True, exist_ok=True)
        copied = []
        for sub in sorted(self.gates.out_root.glob("*")):
            if not sub.is_dir():
                continue
            for src in sorted(sub.iterdir()):
                if not src.is_file():
                    continue
                if not (src.suffix in (".json", ".md")
                        or src.name.endswith(".GATE.md")
                        or src.name.endswith(".SPEECH-GATE.md")):
                    continue
                dst = dest / src.name
                shutil.copy2(src, dst)
                copied.append(dst)
        return copied

    def _rollback_local(self, pre_head: str, previous: str, version: str,
                        reason: str, restart: bool = True,
                        delete_tag: bool = True,
                        expected_head: str | None = None) -> None:
        self.log.error("rollback to %s: %s", pre_head, reason)

        def fail_manual(detail: str) -> None:
            self.log.error("rollback FAILED: %s", detail)
            self.report.finish("FAIL", f"{reason}; rollback FAILED: {detail}",
                               "manual intervention required; evidence/tag preserved")

        lock_key = _run_lock_key(STATE_DIR / "lock")
        lock = None
        if lock_key not in _RUN_LOCK_HELD:
            lock = RunLock(STATE_DIR / "lock")
            try:
                lock.__enter__()
            except Busy as exc:
                self.report.finish(
                    "FAIL", f"{reason}; rollback SKIPPED: {exc}",
                    "manual intervention required; release left untouched")
                return
        try:
            blocker = release_safety_blocker()
            if blocker:
                self.report.finish(
                    "FAIL", f"{reason}; rollback SKIPPED: {blocker}",
                    "manual intervention required; release left untouched")
                return

            expected = expected_head
            if expected is None:
                cur = git("rev-parse", "HEAD")
                if cur.returncode != 0:
                    fail_manual("cannot determine current HEAD")
                    return
                expected = cur.stdout.strip()
            cur = git("rev-parse", "HEAD")
            if cur.returncode != 0 or cur.stdout.strip() != expected:
                fail_manual(
                    f"working HEAD changed ({cur.stdout.strip() or 'unknown'} != "
                    f"{expected[:10]})")
                return
            work = git("status", "--porcelain", "--untracked-files=no")
            if work.returncode != 0 or work.stdout.strip():
                fail_manual("worktree or index changed")
                return

            reset = git("reset", "--keep", pre_head)
            if reset.returncode != 0:
                detail = (reset.stderr or reset.stdout or "").strip()[:300]
                fail_manual(f"git reset --keep {pre_head[:10]} failed: {detail}")
                return
            head_check = git("rev-parse", "HEAD")
            if head_check.returncode != 0 or head_check.stdout.strip() != pre_head:
                fail_manual(
                    f"HEAD did not return to {pre_head[:10]} "
                    f"({head_check.stdout.strip() or 'unknown'})")
                return

            ok = True
            if restart:
                blocker = release_safety_blocker()
                if blocker:
                    fail_manual(f"restart blocked after reset: {blocker}")
                    return
                result = restart_gate.apply(
                    source="release-agent",
                    reason=f"rollback {previous}: {reason}",
                    force=False, locked=True, lock_dir=STATE_DIR,
                    log_path=STATE_DIR / "restarts.jsonl")
                ok = result.get("status") == "ok"
                if ok and not wait_healthy(10):
                    ok = False
                if not ok:
                    fail_manual("rollback restart or business health check FAILED")
                    return
            else:
                restart_gate.record(source="release-agent",
                                    reason=f"rollback {previous}: {reason}",
                                    ok=ok, log_path=STATE_DIR / "restarts.jsonl")

            if delete_tag:
                deleted = git("tag", "-d", version)
                if deleted.returncode != 0:
                    fail_manual(f"git tag -d {version} failed")
                    return
            (ROOT / "VERSION").write_text(previous + "\n", encoding="utf-8")
            self.report.finish("FAIL", f"{reason}; rolled back to {previous}",
                               "rollback healthy" if ok else "rollback health check FAILED")
        finally:
            if lock is not None:
                lock.__exit__(None, None, None)

    # -- 入口 ---------------------------------------------------------
    def run(self) -> int:
        try:
            reason = self.preflight()
            if reason:
                self.log.info("skip: %s", reason)
                self.report.finish("SKIP", reason)
                self.report.write()
                return 0
            self.run_pending()
            self.maybe_release()
        except Busy as exc:
            self.report.finish("SKIP", str(exc))
        except Exception as exc:  # pragma: no cover - 顶层兜底
            self.log.exception("release agent failed")
            self.report.finish("FAIL", f"{type(exc).__name__}: {exc}", "inspect agent.log")
            self.report.write()
            return 1
        self.report.write()
        self.log.info("run result: %s (%s)", self.report.data["result"], self.report.data["reason"])
        return 0


def wait_healthy(timeout: float = 240) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = host_status()
        if isinstance(st, dict) and st.get("code") == 0:
            data = st.get("data")
            if isinstance(data, dict) and data:
                brain = data.get("brain")
                healthy_shape = (
                    type(data.get("running")) is bool
                    and (brain is None or isinstance(brain, dict)))
                if data.get("tts_backend") or healthy_shape:
                    return True
        time.sleep(3)
    return False


def load_state() -> dict:
    ensure_state()
    path = STATE_DIR / "state.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state: dict) -> None:
    ensure_state()
    (STATE_DIR / "state.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


# ── CLI ───────────────────────────────────────────────────────────────────
def cmd_scan() -> int:
    log = setup_logging()
    integ = Integration(log)
    integ.ensure()
    integ.sync_from_main()
    candidates, skipped = integ.scan()
    if candidates:
        print("候选（按提交时间）：")
        for c in candidates:
            print(f"  {c['ref']}  {c['sha'][:10]}  +{c['ahead']}")
    else:
        print("队列为空")
    for s in skipped:
        print(f"  跳过 {s}")
    return 0


def cmd_status() -> int:
    ensure_state()
    latest = STATE_DIR / "latest.md"
    print(latest.read_text(encoding="utf-8") if latest.exists() else "（还没有运行记录）")
    lock = STATE_DIR / "lock"
    if lock.exists():
        print("\nlock:", lock.read_text(encoding="utf-8").strip() or "-")
    print("state:", (STATE_DIR / "state.json").read_text(encoding="utf-8")
          if (STATE_DIR / "state.json").exists() else "-")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Kunyu release agent")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run", help="扫描/合并/门禁/发布")
    p_run.add_argument("--dry-run", action="store_true", help="只扫描和规划，不写 git、不重启")
    p_run.add_argument("--force", action="store_true", help="立即发布（跳过窗口/静默，仍要求全绿+空闲）")
    sub.add_parser("scan", help="只打印队列")
    sub.add_parser("status", help="最近一次报告")
    args = ap.parse_args()
    if args.cmd == "scan":
        try:
            with RunLock(STATE_DIR / "lock"):
                return cmd_scan()
        except Busy as exc:
            print(f"busy: {exc}")
            return 0
    if args.cmd == "status":
        return cmd_status()
    try:
        with RunLock(STATE_DIR / "lock"):
            return Agent(dry_run=args.dry_run, force_release=args.force).run()
    except Busy as exc:
        setup_logging().info("skip: %s", exc)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
