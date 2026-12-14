#!/usr/bin/python3
"""把 8010 依赖的引擎纳入 systemd/容器自愈（#193）。

150 现网的 ASR/TTS/LLM/SenseVoice 有些是 SSH 会话里手工起的
（``/proc/<pid>/cgroup`` = ``session-*.scope``，会话结束即消失），
8010 起来后“服务在、能力全无”。本脚本按 ``.env`` 里的生效端点核对，
并按需修正容器启动策略；**不重启 8010，也不猜 TTS 容器内部的 vLLM 启动命令**。

* ``--check``（默认）：只读，列出容器状态/重启策略/引擎可达性。
* ``--apply``：``docker update --restart unless-stopped`` 修正持久策略；
  容器未运行则 ``docker start``；随后再探一次。
* TTS 容器 entrypoint 是 ``sleep infinity``（PITFALLS），容器“running”
  不等于 vLLM 在跑。这里只报错并给出人工步骤，绝不 ``docker restart prod-tts``。

    python3 -I scripts/engines_reconcile.py --check --json
    python3 -I scripts/engines_reconcile.py --apply --probe --json
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Live 150 names verified 2026-12-14: llm35b is the retired container (exited);
# port 18010 is held by kunyu-qwen4-prod. Never target a guessed name.
DEFAULT_CONTAINERS = ("prod-asr", "prod-tts", "kunyu-qwen4-prod")
# Starting the retired container would race kunyu-qwen4-prod for 18010.
LEGACY_CONTAINERS = ("llm35b",)
POLICY = "unless-stopped"


def _docker(args, *, run=None):
    run = run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=30))
    return run(["docker", *args])


def container_state(name: str, *, run=None) -> dict:
    result = _docker(["inspect", "-f", "{{.State.Status}} {{.HostConfig.RestartPolicy.Name}}", name],
                     run=run)
    if getattr(result, "returncode", 1) != 0:
        return {"name": name, "missing": True,
                "detail": (getattr(result, "stderr", "") or "").strip()[:120]}
    fields = (getattr(result, "stdout", "") or "").split()
    status = fields[0] if fields else "unknown"
    policy = fields[1] if len(fields) > 1 else "unknown"
    return {"name": name, "status": status, "policy": policy}


def reconcile(*, apply: bool = False, containers=None, run=None, probe=False) -> dict:
    containers = list(containers or
                      (os.getenv("KUNYU_ENGINE_CONTAINERS") or "").split()
                      or DEFAULT_CONTAINERS)
    actions, errors = [], []
    for name in containers:
        if name in LEGACY_CONTAINERS:
            errors.append(f"{name}: 已退场的旧容器（现网 LLM 是 kunyu-qwen4-prod），"
                          "不启动；如需恢复请人工确认 18010 归属")
            continue
        state = container_state(name, run=run)
        if state.get("missing"):
            errors.append(f"{name}: 容器不存在（{state.get('detail')}）")
            continue
        if state["policy"] != POLICY:
            if apply:
                result = _docker(["update", f"--restart={POLICY}", name], run=run)
                if getattr(result, "returncode", 1) != 0:
                    errors.append(f"{name}: docker update 失败")
                else:
                    actions.append(f"{name}: restart policy {state['policy']} -> {POLICY}")
                    state["policy"] = POLICY
            else:
                actions.append(f"{name}: 需修正 restart policy（当前 {state['policy']}）")
        if state["status"] != "running":
            if apply:
                result = _docker(["start", name], run=run)
                if getattr(result, "returncode", 1) != 0:
                    errors.append(f"{name}: docker start 失败")
                else:
                    actions.append(f"{name}: started ({state['status']} -> running)")
                    state["status"] = "running"
            else:
                actions.append(f"{name}: 未运行（{state['status']}）")
    engines = None
    if probe:
        from host.engine_health import probe_engines
        engines = probe_engines()
        errors.extend(f"engine {cid} unreachable" for cid in engines.get("errors") or [])
    return {"apply": apply, "containers": containers, "actions": actions,
            "errors": errors, "engines": engines,
            "ok": not errors}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="引擎容器策略/启动核对（不重启 8010）")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--probe", action="store_true", help="同时做引擎可达性检查")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    data = reconcile(apply=args.apply, probe=args.probe)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        for action in data["actions"]:
            print(f"action: {action}")
        for err in data["errors"]:
            print(f"ERROR: {err}")
        print(f"ok={data['ok']}")
    return 0 if data["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
