#!/usr/bin/env python3
"""静态规则门：把 AGENTS.md 里「机器能判」的文字变成检查。

这里只放**不需要服务、不连模型、不起浏览器**的规则；运行时/性能规则
仍由 optimization_gate、av_sync_gate、stage_acceptance_gate 负责。
检查失败时退出码 1，`--json` 给 CI/agent 用。

覆盖的 AGENTS.md 规则
  config     §1/§3：30fps、audio-first=delay、预缓冲 1.92、分片 1.28/1.6/1.2、
             主持音色 m01、LLM_DISABLE_THINKING=1，且示例/镜像配置同步
  baseline   §8：唯一基线目录在 ci/release/优化门/E2E-B 中一致；五份基线 JSON 存在；
             发布代理每 PR 不跑全量单测；systemd 不覆盖基线
  auth       §3/安全评审：/api/host/* 与 /api/admin/* 必须在统一鉴权中间件之后；
             白名单探针必须真实注册
  entry      §3：console.html 仍跳 console-next（rehearsal=1&remote=1）、
             旧页回滚入口存在、data-tab="materials" 不变、回滚用例保留
  static_artifacts #474：主站和活动页的静态根不能残留编辑器备份/临时文件
  module_map docs/MODULE-MAP.md：每个运行时模块都有一行（架构图不再手写漂移）
  ci_manifest §4.2：ci_static_modules/node 清单里的文件存在，静态模块只 import
             标准库/本仓模块；GitHub workflow 真的读取这两份清单
  doc_budget §8/agent_text_gate：AGENTS.md 体积与 PITFALLS.md 体积、TODO 占位符
  forbidden  §3：可执行脚本不得包含 `docker restart prod-tts`
  audio_pacing 2026-12-24：audio-only 缓存/兜底必须进 pacer（不得回退为
             渲染循环固定 wait(0.02) 推音频），且回归用例存在

改规则的正确顺序：先改这里的常量/判据，再改 AGENTS.md 的结论文字。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.static_artifacts import is_static_artifact  # noqa: E402

# 与 AGENTS.md §1/§3/§8 一致的批准值。改这些值属于基线/生产变更，必须走
# deploy/docs/BASELINE-CHANGE-<date>.md 或发布说明，不能只改代码。
FPS = "30"
AUDIO_FIRST_VIDEO = "delay"
PREBUFFER_SEC = 1.92
FIRST_CHUNK_SEC = 1.28
CHUNK_SEC = 1.6
CHUNK_MIN_SEC = 1.2
VOICE = "zh_meet_m01"
DOC_BUDGET = 24000          # 与 scripts/agent_text_gate.py 的 BUDGET 相同
PITFALLS_LIMIT = 260_000
MINUTES = ("asr", "tts", "llm", "render", "e2e")

RUNTIME_DIRS = ("server", "host", "tts", "avatars", "event_host",
                "streamout", "capture_app", "utils")
# MODULE-MAP 对 avatars 后端子目录只做汇总，所以只查这些子目录的直属文件。
MODULE_SCOPE_EXTRA = ("host/kb", "host/minutes")
MODULE_EXCLUDE_DIRS = ("avatars/musetalk", "avatars/wav2lip",
                       "avatars/ultralight", "avatars/audio_features")

ADDS = ("add_get", "add_post", "add_put", "add_delete", "add_patch", "add_route")


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _method_source(src: str, name: str) -> str:
    """Return one class method's source (4-space indent), or '' if absent."""
    m = re.search(rf"^    def {re.escape(name)}\b", src, re.M)
    if not m:
        return ""
    rest = src[m.start():]
    nxt = re.search(r"\n    def |\nclass ", rest[1:])
    return rest if not nxt else rest[:nxt.start() + 1]


def env_file(path: Path) -> dict:
    """KEY=VALUE，忽略注释/空行/export；不展开变量。"""
    out = {}
    for line in read(path).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        out[key.strip().removeprefix("export ").strip()] = val.strip().strip("'\"")
    return out


def yaml_scalar(path: Path, key: str):
    m = re.search(rf"^\s*{re.escape(key)}:\s*(.*)$", read(path), re.M)
    return m.group(1).strip().strip("'\"") if m else None


def string_const(path: Path, key: str):
    """Read a simple module-level string constant without importing it."""
    m = re.search(
        rf"^{re.escape(key)}(?:\s*:\s*[^=]+)?\s*=\s*['\"]([^'\"]+)['\"]",
        read(path), re.M)
    return m.group(1) if m else None


def compose_default(path: Path, key: str):
    m = re.search(r"\$\{" + re.escape(key) + r":-([^}]+)\}", read(path))
    return m.group(1).strip() if m else None


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _same(actual, expected):
    a = _num(actual)
    return a is not None and abs(a - expected) < 1e-9


def check_config(root: Path = ROOT):
    errs, detail = [], {}

    envs = {
        ".env": root / ".env",
        ".env.example": root / ".env.example",
        "deploy/docker/.env.example": root / "deploy/docker/.env.example",
    }
    for name, path in envs.items():
        vals = env_file(path)
        if not path.exists():
            continue
        detail[name] = {k: vals.get(k) for k in (
            "KUNYU_RENDER_FPS", "REMOTE_RENDER_AUDIO_FIRST_VIDEO",
            "REMOTE_RENDER_FIRST_CHUNK_SEC", "REMOTE_RENDER_CHUNK_SEC",
            "REMOTE_RENDER_CHUNK_MIN_SEC", "LLM_DISABLE_THINKING")}
        for key, expected in (
            ("KUNYU_RENDER_FPS", FPS),
            ("REMOTE_RENDER_AUDIO_FIRST_VIDEO", AUDIO_FIRST_VIDEO),
            ("REMOTE_RENDER_FIRST_CHUNK_SEC", str(FIRST_CHUNK_SEC)),
            ("REMOTE_RENDER_CHUNK_SEC", str(CHUNK_SEC)),
            ("REMOTE_RENDER_CHUNK_MIN_SEC", str(CHUNK_MIN_SEC)),
            ("LLM_DISABLE_THINKING", "1"),
        ):
            got = vals.get(key)
            ok = (got == expected) if _num(expected) is None else _same(got, float(expected))
            if not ok:
                errs.append(f"{name}: {key}={got!r}，期望 {expected!r}")

    # 示例 env 的 LLM 主备端点/模型别名必须与 host/llm_pool.py 默认值一致；
    # 否则按示例新建环境会把 secondary 端点丢弃（同主端点）或请求已退役别名。
    example = root / ".env.example"
    if example.exists():
        ex = env_file(example)
        pool = root / "host/llm_pool.py"
        defaults = {
            key: string_const(pool, key) for key in (
                "DEFAULT_PRIMARY_BASE", "DEFAULT_PRIMARY_MODEL",
                "DEFAULT_SECONDARY_BASE", "DEFAULT_SECONDARY_MODEL")
        }
        detail[".env.example"]["llm"] = dict(defaults)
        missing_defaults = [k for k, v in defaults.items() if not v]
        if missing_defaults:
            errs.append("host/llm_pool.py 缺少默认 LLM 端点常量: "
                        + ", ".join(missing_defaults))
        primary_base = ex.get("HOST_LLM_PRIMARY_BASE") or ex.get("MAGPIE_BASE_URL")
        primary_model = ex.get("HOST_LLM_PRIMARY_MODEL") or ex.get("HOST_LLM_MODEL")
        secondary_base = (ex.get("HOST_LLM_SECONDARY_BASE")
                          or defaults["DEFAULT_SECONDARY_BASE"])
        secondary_model = (ex.get("HOST_LLM_SECONDARY_MODEL")
                           or defaults["DEFAULT_SECONDARY_MODEL"])
        for env_key, got, const_key in (
            ("MAGPIE_BASE_URL/HOST_LLM_PRIMARY_BASE", primary_base,
             "DEFAULT_PRIMARY_BASE"),
            ("HOST_LLM_MODEL/HOST_LLM_PRIMARY_MODEL", primary_model,
             "DEFAULT_PRIMARY_MODEL"),
            ("HOST_LLM_SECONDARY_BASE", secondary_base, "DEFAULT_SECONDARY_BASE"),
            ("HOST_LLM_SECONDARY_MODEL", secondary_model, "DEFAULT_SECONDARY_MODEL"),
        ):
            expected = defaults.get(const_key)
            if not got:
                errs.append(f".env.example: 缺 {env_key}（LLM 端点配置不完整）")
            elif expected and got != expected:
                errs.append(
                    f".env.example: {env_key}={got!r}，与 host/llm_pool.py "
                    f"{const_key}={expected!r} 不一致")
            elif not expected:
                errs.append(
                    f".env.example: {env_key}={got!r}，无法核对默认别名"
                    f"（host/llm_pool.py 缺 {const_key}）")
        if (primary_base and secondary_base
                and primary_base.rstrip("/") == secondary_base.rstrip("/")):
            errs.append(
                ".env.example: primary/secondary LLM 端点相同，"
                "endpoints_from_env() 会丢弃 secondary（failover 关闭）")
        detail[".env.example"]["llm_effective"] = {
            "primary": [primary_base, primary_model],
            "secondary": [secondary_base, secondary_model],
        }

    # 150 生产配置（.env 存在时才判；工作树里没有 .env 是正常的）
    prod = env_file(root / ".env") if (root / ".env").exists() else {}
    if prod:
        if prod.get("HOST_ASR_BACKEND") != "qwen3":
            errs.append(f".env: HOST_ASR_BACKEND={prod.get('HOST_ASR_BACKEND')!r}，期望 'qwen3'")

    yamls = {
        "config.yaml": root / "config.yaml",
        "deploy/docker/config.example.yaml": root / "deploy/docker/config.example.yaml",
    }
    for name, path in yamls.items():
        if not path.exists():
            continue
        pre = yaml_scalar(path, "omni_tts_prebuffer_sec")
        voice = yaml_scalar(path, "REF_FILE")
        detail[name] = {"prebuffer": pre, "voice": voice}
        if not _same(pre, PREBUFFER_SEC):
            errs.append(f"{name}: omni_tts_prebuffer_sec={pre!r}，期望 {PREBUFFER_SEC}")
        if voice != VOICE:
            errs.append(f"{name}: REF_FILE={voice!r}，期望 {VOICE!r}")

    stable = root / "deploy/profiles/stable.json"
    if stable.exists():
        try:
            cfg = json.loads(read(stable)).get("config", {})
        except json.JSONDecodeError:
            cfg = {}
            errs.append("deploy/profiles/stable.json: 不是合法 JSON")
        detail["profiles/stable.json"] = {"prebuffer": cfg.get("omni_tts_prebuffer_sec")}
        if not _same(cfg.get("omni_tts_prebuffer_sec"), PREBUFFER_SEC):
            errs.append("deploy/profiles/stable.json: omni_tts_prebuffer_sec 不是 1.92")

    compose = root / "deploy/docker/compose.yaml"
    if compose.exists():
        got = compose_default(compose, "REMOTE_RENDER_AUDIO_FIRST_VIDEO")
        detail["compose"] = {"video_policy": got}
        if got != AUDIO_FIRST_VIDEO:
            errs.append(f"deploy/docker/compose.yaml: 默认 video policy={got!r}，期望 'delay'")

    targets = sorted((root / "deploy/agent/targets").glob("*.conf"))
    for t in targets:
        vals = env_file(t)
        got = vals.get("KUNYU_RENDER_FPS")
        if got is not None and got != FPS:
            errs.append(f"{t.relative_to(root)}: KUNYU_RENDER_FPS={got!r}，期望 {FPS!r}")

    # 基线里记录的实测 fps 是唯一可验证的“现网输出”证据
    baseline = baseline_name(root)
    render = root / "tests/baseline" / baseline / "render.json"
    if render.exists():
        try:
            fps = json.loads(read(render))["per_call"][0]["fps"]
            detail["baseline_render_fps"] = fps
            if not _same(fps, float(FPS)):
                errs.append(f"{render.relative_to(root)}: per_call fps={fps!r}，期望 {FPS}")
        except (KeyError, IndexError, TypeError, json.JSONDecodeError):
            errs.append(f"{render.relative_to(root)}: 缺少 per_call[0].fps")
    else:
        errs.append(f"缺少基线渲染样本 {render.relative_to(root)}")

    return {"ok": not errs, "errors": errs, "detail": detail}


def baseline_name(root: Path = ROOT):
    text = read(root / "AGENTS.md")
    m = re.search(r"唯一基线[^\n]*?tests/baseline/([0-9A-Za-z_]+)", text)
    return m.group(1) if m else None


def check_baseline(root: Path = ROOT):
    errs, detail = [], {}
    expected = baseline_name(root)
    detail["expected"] = expected
    if not expected:
        errs.append("AGENTS.md 里找不到「唯一基线 … tests/baseline/<name>」")
        return {"ok": False, "errors": errs, "detail": detail}

    base = root / "tests/baseline" / expected
    for name in MINUTES:
        if not (base / f"{name}.json").is_file():
            errs.append(f"缺少基线文件 tests/baseline/{expected}/{name}.json")

    sources = {
        "scripts/ci.sh": (r"KUNYU_CI_BASELINE:-tests/baseline/([0-9A-Za-z_]+)",),
        "scripts/release_agent.py": (r'"tests/baseline/([0-9A-Za-z_]+)"',),
        "scripts/optimization_gate.py": (r'"tests/baseline/([0-9A-Za-z_]+)"',),
        "tests/tools/e2e_b_gate.py": (r'"tests/baseline/([0-9A-Za-z_]+)"',),
    }
    for rel, patterns in sources.items():
        text = read(root / rel)
        hits = []
        for p in patterns:
            hits.extend(re.findall(p, text))
        detail[rel] = sorted(set(hits))
        if expected not in hits:
            errs.append(f"{rel}: 默认基线不是 {expected}（实际 {sorted(set(hits))}）")

    unit = read(root / "deploy/systemd/kunyu-release-agent.service")
    detail["pr_full_unit"] = "KUNYU_RELEASE_PR_FULL_UNIT=0" in unit
    if not detail["pr_full_unit"]:
        errs.append("deploy/systemd/kunyu-release-agent.service: 必须 KUNYU_RELEASE_PR_FULL_UNIT=0")
    if "KUNYU_RELEASE_BASELINE" in unit:
        errs.append("systemd 不得覆盖 KUNYU_RELEASE_BASELINE（基线只放在 release_agent.py）")

    return {"ok": not errs, "errors": errs, "detail": detail}


def _routes_from(path: Path, prefix: str):
    """AST 找出 app.router.add_*('<literal>')；非字面量路径记为 None。"""
    text = read(path)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [], [f"{path}: SyntaxError"]
    found, bad = [], []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
        if name not in ADDS or not node.args:
            continue
        arg = node.args[0]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            if arg.value.startswith(prefix):
                found.append(arg.value)
        else:
            try:
                shown = path.relative_to(ROOT)
            except ValueError:
                shown = path
            bad.append(f"{shown}:{node.lineno}: 非字面量路由")
    return found, bad


def _literal_assign(module: Path, name: str):
    tree = ast.parse(read(module))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    try:
                        return ast.literal_eval(node.value)
                    except ValueError:
                        # OPEN_PATHS = frozenset({...}) / set([...])
                        if (isinstance(node.value, ast.Call)
                                and getattr(node.value.func, "id", "") in ("frozenset", "set", "tuple")
                                and node.value.args):
                            try:
                                return ast.literal_eval(node.value.args[0])
                            except ValueError:
                                return None
                        return None
    return None


def check_auth(root: Path = ROOT):
    errs, detail = [], {}
    host_paths, admin_paths, bad = [], [], []
    for path in sorted((root / "server").glob("*.py")):
        for prefix, bucket in (("/api/host/", host_paths), ("/api/admin/", admin_paths)):
            found, problems = _routes_from(path, prefix)
            bucket.extend(found)
            bad.extend(problems)
    detail["host_routes"] = len(host_paths)
    detail["admin_routes"] = len(admin_paths)
    errs.extend(bad)
    if not host_paths:
        errs.append("server/ 下没有注册任何 /api/host/ 路由")
    if not admin_paths:
        errs.append("server/ 下没有注册任何 /api/admin/ 路由")

    middleware = root / "server/auth_middleware.py"
    if not middleware.is_file():
        errs.append("缺少 server/auth_middleware.py")
    else:
        prefixes = _literal_assign(middleware, "PROTECTED_PREFIXES") or ()
        opens = set(_literal_assign(middleware, "OPEN_PATHS") or ())
        detail["protected_prefixes"] = list(prefixes)
        detail["open_paths"] = sorted(opens)
        for p in ("/api/host/", "/api/admin/"):
            if p not in prefixes:
                errs.append(f"auth_middleware.PROTECTED_PREFIXES 缺 {p!r}")
        missing_open = sorted(opens - set(host_paths) - set(admin_paths))
        if missing_open:
            errs.append(f"白名单探针没有注册: {missing_open}")

    app = read(root / "app.py")
    if "control_auth_middleware" not in app or "middlewares.append" not in app:
        errs.append("app.py 没有挂载 control_auth_middleware")
    if not (root / "tests/test_control_auth_middleware.py").is_file():
        errs.append("缺少 tests/test_control_auth_middleware.py（鉴权回归）")

    return {"ok": not errs, "errors": errs, "detail": detail}


def check_entry(root: Path = ROOT):
    errs, detail = [], {}
    console = read(root / "web/console.html")
    next_page = read(root / "web/console-next.html")
    detail["console_redirects_next"] = "console-next.html" in console
    detail["console_forces_rehearsal_remote"] = (
        "params.set('rehearsal','1')" in console.replace('"', "'")
        and "params.set('remote','1')" in console.replace('"', "'")
    )
    if not detail["console_redirects_next"]:
        errs.append("web/console.html 不再跳 console-next.html")
    if not detail["console_forces_rehearsal_remote"]:
        errs.append("web/console.html 没有强制 rehearsal=1&remote=1")
    if not (root / "web/console-legacy.html").is_file():
        errs.append("旧编导台回滚页 web/console-legacy.html 被删")
    if 'data-tab="materials"' not in next_page:
        errs.append('web/console-next.html 的 data-tab="materials" 被改名（8+ 用例依赖）')
    if "console-legacy.html" not in read(root / "tests/test_console_rehearsal.py"):
        errs.append("tests/test_console_rehearsal.py 不再覆盖旧页回滚入口")
    return {"ok": not errs, "errors": errs, "detail": detail}


def check_static_artifacts(root: Path = ROOT):
    """盘点磁盘目录项（包括未跟踪文件）；不跟随目录链接、不读文件、不删除。"""
    errors = []

    def unreadable(exc):
        errors.append(f"无法盘点静态目录：{exc.strerror}")

    for base in (root / "web", root / "event_host/web"):
        if base != root / "web" and not base.exists():
            continue  # 活动页是可选组件。
        for folder, dirs, files in os.walk(base, onerror=unreadable):
            for name in dirs + files:
                if is_static_artifact(name):
                    rel = (Path(folder) / name).relative_to(root)
                    errors.append(f"静态目录含备份或临时文件：{rel.as_posix()}")
    return {"ok": not errors, "errors": sorted(errors), "detail": {"violations": len(errors)}}


def module_files(root: Path = ROOT):
    out = []
    for d in RUNTIME_DIRS:
        base = root / d
        if not base.is_dir():
            continue
        for p in sorted(base.glob("*.py")):
            if p.name != "__init__.py":
                out.append(p)
    for d in MODULE_SCOPE_EXTRA:
        base = root / d
        if not base.is_dir():
            continue
        for p in sorted(base.glob("*.py")):
            if p.name != "__init__.py":
                out.append(p)
    return out


def check_module_map(root: Path = ROOT):
    doc = read(root / "docs/MODULE-MAP.md")
    missing = []
    for p in module_files(root):
        rel = p.relative_to(root).as_posix()
        if rel in doc or p.name in doc:
            continue
        missing.append(rel)
    return {"ok": not missing, "errors": [f"MODULE-MAP 缺 {m}" for m in missing],
            "detail": {"missing": missing, "checked": len(module_files(root))}}


def _imports(path: Path):
    tree = ast.parse(read(path))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
    return names


def check_ci_manifest(root: Path = ROOT):
    errs, detail = [], {}
    stdlib = set(sys.stdlib_module_names)
    # GitHub static job 不装任何第三方依赖（连 aiohttp 都没有），所以这里只放行
    # 标准库 + 本仓模块；需要 aiohttp/playwright 的用例必须留在 venv/full 门。
    allowed = set(stdlib)
    for p in root.iterdir():
        if p.is_dir() and p.name not in ("venv", ".git", "tests"):
            allowed.add(p.name)
    for name in ("config", "llm", "registry", "app"):
        allowed.add(name)
    for manifest, rel in ((root / "scripts/ci_static_modules.txt", "tests"),
                           (root / "scripts/ci_node_suites.txt", None)):
        entries = [l for l in read(manifest).splitlines()
                   if l.strip() and not l.startswith("#")]
        detail[manifest.name] = len(entries)
        for e in entries:
            path = root / (f"{rel}/{e.split('.')[-1]}.py" if rel else e)
            if e.startswith("tests."):
                path = root / (e.replace(".", "/") + ".py")
            if not path.is_file():
                errs.append(f"{manifest.name}: 条目不存在 {e} -> {path.relative_to(root)}")
                continue
            if rel:
                for mod in _imports(path):
                    if mod in allowed:
                        continue
                    sibling = root / "tests" / f"{mod}.py"
                    if sibling.is_file():
                        continue
                    errs.append(f"{e}: 非免服务依赖 {mod!r}"
                                "（只允许标准库/本仓模块；需要 aiohttp 的用例走 venv/full 门）")

    workflow = read(root / ".github/workflows/ci.yml")
    for name in ("ci_static_modules.txt", "ci_node_suites.txt"):
        if name not in workflow:
            errs.append(f".github/workflows/ci.yml 没有读取 {name}")
    return {"ok": not errs, "errors": errs, "detail": detail}


def check_doc_budget(root: Path = ROOT):
    errs, detail = [], {}
    gate_src = read(root / "scripts/agent_text_gate.py")
    m = re.search(r"BUDGET = (\d+)", gate_src)
    if m and int(m.group(1)) != DOC_BUDGET:
        errs.append(f"agent_text_gate.BUDGET={m.group(1)} 与本门 {DOC_BUDGET} 不一致")
    agents = root / "AGENTS.md"
    n = agents.stat().st_size if agents.exists() else 0
    detail["agents_bytes"] = n
    if n > DOC_BUDGET:
        errs.append(f"AGENTS.md {n}B 超过 {DOC_BUDGET}B（删重复/过时段落）")
    bad = []
    for i, line in enumerate(read(agents).splitlines(), 1):
        prose = re.sub(r"`[^`]*`", "", line)
        if re.search(r"\bTODO\b|待补|待定|FIXME", prose):
            bad.append(i)
    detail["placeholder_lines"] = bad
    if bad:
        errs.append(f"AGENTS.md 含 TODO/待补/待定 占位: {bad[:5]}")
    pitfalls = root / "deploy/docs/PITFALLS.md"
    pn = pitfalls.stat().st_size if pitfalls.exists() else 0
    detail["pitfalls_bytes"] = pn
    if pn > PITFALLS_LIMIT:
        errs.append(f"PITFALLS.md {pn}B 超过 {PITFALLS_LIMIT}B")
    return {"ok": not errs, "errors": errs, "detail": detail}


def check_forbidden(root: Path = ROOT):
    hits = []
    for base in ("scripts", "deploy"):
        for p in sorted((root / base).rglob("*.sh")):
            text = read(p)
            for i, line in enumerate(text.splitlines(), 1):
                if re.search(r"docker\s+restart\s+prod-tts", line):
                    hits.append(f"{p.relative_to(root)}:{i}")
    return {"ok": not hits, "errors": [f"禁止重启 prod-tts: {h}" for h in hits],
            "detail": {"hits": hits}}


def check_sync(root: Path = ROOT):
    """AGENTS §2.1：同步脚本必须把三道门禁都当作“有人在跑”而延后。"""
    text = read(root / "scripts/git_sync.py").replace("\\", "")
    gates = ("optimization_gate.py", "agent_text_gate.py", "stage_acceptance_gate.py")
    missing = [g for g in gates if g not in text]
    return {"ok": not missing,
            "errors": [f"scripts/git_sync.py 未识别门禁进程 {g}" for g in missing],
            "detail": {"gates": list(gates), "missing": missing}}


def check_deploy(root: Path = ROOT):
    """AGENTS §7：Agent 部署入口与 contract 必须存在且可解析。"""
    errs, detail = [], {}
    entry = root / "deploy/agent/deploy.sh"
    contract = root / "deploy/agent/contract.json"
    doc = root / "deploy/docs/AGENT-DEPLOY.md"
    detail["entry"] = entry.is_file()
    detail["executable"] = bool(entry.is_file() and entry.stat().st_mode & 0o111)
    if not detail["entry"]:
        errs.append("缺少 deploy/agent/deploy.sh")
    elif not detail["executable"]:
        errs.append("deploy/agent/deploy.sh 不可执行")
    if not doc.is_file():
        errs.append("缺少 deploy/docs/AGENT-DEPLOY.md")
    try:
        data = json.loads(read(contract))
    except json.JSONDecodeError:
        errs.append("deploy/agent/contract.json 不是合法 JSON")
        data = {}
    detail["contract_keys"] = sorted(data)
    for key in ("entrypoint", "commands"):
        if key not in data:
            errs.append(f"contract.json 缺 {key}")
    return {"ok": not errs, "errors": errs, "detail": detail}


def check_audio_pacing(root: Path = ROOT):
    """2026-12-24 教训：audio-only 20ms PCM 只能由 pacer 定时。

    #867 把停顿帧工作塞进 _render_audio_first_loop 后，固定 wait(0.02) 的
    缓存音频被每帧视频开销拖慢/卡顿。守住三件事：缓存 audio-only 走
    enqueue_audio_only_pcm；pacer 识别 _af_direct_audio；渲染循环不再出现
    固定 20ms 音频 sleep；回归用例不能被删。
    """
    rmod = read(root / "avatars/remote_m150_avatar.py")
    fcp = read(root / "avatars/fixed_cache_player.py")
    tests = read(root / "tests/test_remote_m150.py")
    run_audio = _method_source(fcp, "_run_audio_only")
    enqueue = _method_source(rmod, "enqueue_audio_only_pcm")
    loop = _method_source(rmod, "_render_audio_first_loop")
    pacer = _method_source(rmod, "_af_pacer_loop")
    detail = {
        "audio_only_uses_pacer": "enqueue_audio_only_pcm" in run_audio,
        "direct_pacer_queue": "_af_audio_queue.put" in enqueue,
        "pacer_direct_audio": "_af_direct_audio" in pacer,
        "no_fixed_20ms_audio_sleep": "quit_event.wait(0.02)" not in loop,
        "pacing_regression_test": "class AudioOnlyPacerPacingTest" in tests,
    }
    errs = []
    if not detail["audio_only_uses_pacer"]:
        errs.append("fixed_cache_player._run_audio_only 未走 enqueue_audio_only_pcm")
    if not detail["direct_pacer_queue"]:
        errs.append("remote_m150_avatar.enqueue_audio_only_pcm 未把 PCM 交给 _af_audio_queue")
    if not detail["pacer_direct_audio"]:
        errs.append("_af_pacer_loop 未识别 _af_direct_audio（direct 音频需跳过首帧保留）")
    if not detail["no_fixed_20ms_audio_sleep"]:
        errs.append("_render_audio_first_loop 又出现固定 quit_event.wait(0.02) 音频节拍")
    if not detail["pacing_regression_test"]:
        errs.append("缺少 AudioOnlyPacerPacingTest 回归用例")
    return {"ok": not errs, "errors": errs, "detail": detail}


CHECKS = {
    "audio_pacing": check_audio_pacing,
    "config": check_config,
    "baseline": check_baseline,
    "auth": check_auth,
    "entry": check_entry,
    "static_artifacts": check_static_artifacts,
    "module_map": check_module_map,
    "ci_manifest": check_ci_manifest,
    "doc_budget": check_doc_budget,
    "forbidden": check_forbidden,
    "sync": check_sync,
    "deploy": check_deploy,
}


def build_report(only=None, root: Path = ROOT):
    report = {}
    for name, fn in CHECKS.items():
        if only and name not in only:
            continue
        try:
            report[name] = fn(root)
        except Exception as exc:  # fail closed: a broken check is a failure
            report[name] = {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"],
                            "detail": {}}
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description="AGENTS.md 静态规则门")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--only", help="逗号分隔：" + ",".join(CHECKS))
    ap.add_argument("--root", default=str(ROOT),
                    help="检查的仓库根目录（默认脚本所在仓库）")
    args = ap.parse_args(argv)
    only = {x.strip() for x in args.only.split(",")} if args.only else None
    report = build_report(only, Path(args.root).resolve())
    failed = [n for n, r in report.items() if not r["ok"]]

    if args.json:
        print(json.dumps({"ok": not failed, "failed": failed, "checks": report},
                         indent=1, ensure_ascii=False))
    else:
        for name, r in report.items():
            print(f"[{name}] {'PASS' if r['ok'] else 'FAIL'}  {r['detail']}")
            for e in r["errors"]:
                print(f"         - {e}")
        print()
        print("FAILED:", ", ".join(failed) if failed else "none")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
