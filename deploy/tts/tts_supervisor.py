"""150 上 TTS（8002）的守护进程：让它“死了会自己回来”。

为什么需要
----------
2026-13-12 的事故里，vllm 进程死在容器内，容器 `Cmd=[-c sleep infinity]`、
`RestartPolicy=no`，docker-proxy 仍占端口，于是对外表现为「端口在、服务已死」，
一直没人拉起。应用侧只能拒绝开会，不能把服务修好。

这个守护每 `KUNYU_TTS_SUP_INTERVAL`（默认 15s）检查三件事：
1. `/health` 是否 200；
2. 容器内是否还有 `vllm serve` 进程；
3. 8010 是否正在开会（开会中不重启，避免把正在播报的会议打断）。

判定（纯函数 `decide`，可单测）：
* 健康 → 什么都不做；
* 不健康且正在开会 → 只告警，等散会（`KUNYU_TTS_SUP_RESTART_IN_MEETING=1` 可放开）；
* 不健康、有进程 → 重启（进程在但引擎死：如 EngineDead 后 API server 已退出）；
* 不健康、无进程 → 重启；
* 一小时内重启次数到上限 → 退避，不再自动重启（避免无限重启掩盖根因）。

重启走 `/root/prod/start_all.sh`（官方脚本：容器 → vllm serve → 等就绪 → 音色库自愈）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import requests

HEALTH_URL = os.getenv("KUNYU_TTS_HEALTH_URL", "http://127.0.0.1:8002/health").rstrip()
CONTAINER = os.getenv("KUNYU_TTS_CONTAINER", "prod-tts")
START_SCRIPT = os.getenv("KUNYU_TTS_START_SCRIPT", "/root/prod/start_all.sh")
HOST_STATUS_URL = os.getenv("KUNYU_HOST_STATUS_URL", "https://127.0.0.1:8010/api/host/status")
INTERVAL = float(os.getenv("KUNYU_TTS_SUP_INTERVAL", "15") or 15)
MIN_SECONDS_BETWEEN_RESTARTS = float(os.getenv("KUNYU_TTS_SUP_MIN_GAP_SEC", "90") or 90)
MAX_RESTARTS_PER_HOUR = int(os.getenv("KUNYU_TTS_SUP_MAX_PER_HOUR", "3") or 3)
RESTART_IN_MEETING = os.getenv("KUNYU_TTS_SUP_RESTART_IN_MEETING", "0") == "1"
RESTART_TIMEOUT = float(os.getenv("KUNYU_TTS_SUP_RESTART_TIMEOUT", "480") or 480)


def _log(msg: str) -> None:
    print(f"[tts-supervisor] {time.strftime('%F %T')} {msg}", flush=True)


def decide(*, health_ok: bool, engine_alive: bool, in_meeting: bool,
           restarts_last_hour: int, seconds_since_restart: float,
           restart_in_meeting: bool = RESTART_IN_MEETING,
           max_per_hour: int = MAX_RESTARTS_PER_HOUR,
           min_gap: float = MIN_SECONDS_BETWEEN_RESTARTS) -> str:
    """返回 'ok' / 'wait-meeting' / 'restart' / 'backoff'。纯函数，便于单测。"""
    if health_ok and engine_alive:
        return "ok"
    if in_meeting and not restart_in_meeting:
        return "wait-meeting"
    if restarts_last_hour >= max_per_hour:
        return "backoff"
    if seconds_since_restart < min_gap:
        return "backoff"
    return "restart"


def check_health(timeout: float = 5.0) -> bool:
    try:
        res = requests.get(HEALTH_URL, timeout=timeout)
        return res.status_code == 200
    except Exception:  # noqa: BLE001
        return False


def engine_alive() -> bool:
    """容器在，而且容器内真的有 vllm serve 进程。"""
    try:
        running = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", CONTAINER],
            capture_output=True, text=True, timeout=10)
        if running.returncode != 0 or "true" not in running.stdout.lower():
            return False
        ps = subprocess.run(
            ["docker", "exec", CONTAINER, "sh", "-c",
             'pgrep -af "vllm serve" | grep -v pgrep | head -1'],
            capture_output=True, text=True, timeout=10)
        return ps.returncode == 0 and bool(ps.stdout.strip())
    except Exception:  # noqa: BLE001
        return False


def in_meeting(timeout: float = 4.0) -> bool:
    """8010 是否正在开会；查不到就当“不在开会”（宁可修服务）。"""
    try:
        res = requests.get(HOST_STATUS_URL, timeout=timeout, verify=False)  # noqa: S501
        payload = res.json()
        return bool((payload.get("data") or {}).get("running"))
    except Exception:  # noqa: BLE001
        return False


def restart() -> bool:
    _log(f"重启 TTS：{START_SCRIPT}")
    try:
        proc = subprocess.run(["bash", START_SCRIPT], capture_output=True, text=True,
                              timeout=RESTART_TIMEOUT)
        tail = (proc.stdout or "").strip().splitlines()[-6:]
        _log(f"重启结束 rc={proc.returncode}；尾行：{tail}")
        return proc.returncode == 0
    except subprocess.TimeoutExpired:
        _log(f"重启超时（{RESTART_TIMEOUT}s）")
        return False
    except Exception as e:  # noqa: BLE001
        _log(f"重启异常：{type(e).__name__}: {e}")
        return False


def main() -> None:
    # 自签名证书 + 本机调用：只在这里关校验
    requests.packages.urllib3.disable_warnings()  # type: ignore[attr-defined]
    restarts: list[float] = []
    last_restart = 0.0
    _log(f"启动：interval={INTERVAL}s container={CONTAINER} script={START_SCRIPT} "
         f"restart_in_meeting={RESTART_IN_MEETING} max_per_hour={MAX_RESTARTS_PER_HOUR}")
    while True:
        now = time.time()
        restarts = [t for t in restarts if now - t < 3600]
        health = check_health()
        alive = engine_alive()
        meeting = in_meeting()
        action = decide(health_ok=health, engine_alive=alive, in_meeting=meeting,
                        restarts_last_hour=len(restarts),
                        seconds_since_restart=(now - last_restart) if last_restart else 1e9)
        if action == "ok":
            pass
        elif action == "wait-meeting":
            _log(f"TTS 异常（health={health} engine={alive}）但会议进行中，先不重启")
        elif action == "backoff":
            _log(f"TTS 异常（health={health} engine={alive}），重启次数受限，退避中")
        else:
            _log(f"TTS 异常（health={health} engine={alive}），执行重启")
            ok = restart()
            last_restart = time.time()
            restarts.append(last_restart)
            _log(f"重启{'成功' if ok else '失败'}；健康={() if not ok else check_health()}")

        time.sleep(INTERVAL)


if __name__ == "__main__":
    sys.exit(main())
