"""管理后台运行监控采集。

一次请求返回三类只读指标：
- server：主机负载（CPU/内存/磁盘/网络/进程）与 NPU 卡状态
- links：应用 -> 渲染 / TTS / ASR / LLM 的服务链路探活
- meeting：主持会议状态 + WebRTC 链路指标

采集全部做兜底：某一项失败只影响对应字段，接口本身始终可用。
后台面板按 3 秒轮询，链路探活结果内部缓存 4 秒。psutil 采样与 npu-smi 调用各自
跑在独立 daemon 线程：间隔由 KUNYU_METRICS_INTERVAL_SEC（默认 2 秒）与
KUNYU_METRICS_NPU_INTERVAL_SEC（默认 10 秒）控制，npu-smi 超时由
KUNYU_METRICS_NPU_TIMEOUT_SEC（默认 8 秒）控制。
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from utils.logger import logger

try:
    import psutil
except Exception:  # pragma: no cover - 缺 psutil 时监控降级，不影响主服务
    psutil = None

# 单测/离线导入可用 KUNYU_METRICS_NO_SAMPLERS=1 完全关闭后台采样线程
_SAMPLERS_ENABLED = os.getenv("KUNYU_METRICS_NO_SAMPLERS", "0") != "1"


def _env_interval(name: str, default: float, minimum: float) -> float:
    """读秒级环境变量；缺省、非数字或 <=0 时回退默认值，并保证不低于 minimum。"""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value <= 0:
        return default
    return max(minimum, value)


# ─── 主机负载采样 ─────────────────────────────────────────────────────────
class _SystemSampler:
    """后台线程按 KUNYU_METRICS_INTERVAL_SEC（默认 2 秒）采样，HTTP 请求只读快照。

    采样跑在独立 daemon 线程，不与 asyncio 事件循环/渲染共享线程；调大间隔只是让
    CPU/内存/网络快照变稀，字段语义不变。
    """

    def __init__(self, interval: Optional[float] = None):
        self.interval = (max(1.0, interval) if interval is not None
                         else _env_interval("KUNYU_METRICS_INTERVAL_SEC", 2.0, 1.0))
        self._lock = threading.Lock()
        self._data: Dict[str, Any] = {"available": False, "loading": True}
        self._thread: Optional[threading.Thread] = None

    def start(self):
        if not _SAMPLERS_ENABLED:
            return
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run, name="admin-metrics-system", daemon=True
        )
        self._thread.start()

    def snapshot(self) -> Dict[str, Any]:
        if not _SAMPLERS_ENABLED:
            return {"available": False, "error": "samplers disabled"}
        self.start()
        with self._lock:
            data = dict(self._data)
        if data.get("loading") and psutil is not None:
            # 首次请求可能早于采样线程的第一轮 CPU 采样：同步补一份
            # 秒级快照（内存/磁盘/负载），CPU 先显示 0，下一轮自动更新。
            try:
                quick = self._quick_snapshot(psutil.Process(os.getpid()))
                with self._lock:
                    if self._data.get("loading"):
                        self._data = quick
                return quick
            except Exception:
                logger.exception("[METRICS] quick snapshot failed:")
        return data

    def _run(self):
        if psutil is None:
            with self._lock:
                self._data = {"available": False, "error": "psutil 未安装"}
            return
        proc = psutil.Process(os.getpid())
        try:
            last_net = psutil.net_io_counters()
            last_net_ts = time.monotonic()
            # 先给出一份不等 CPU 采样的快照，避免首屏长时间空着。
            with self._lock:
                self._data = self._quick_snapshot(proc)
        except Exception:
            logger.exception("[METRICS] system sampler init failed:")
            last_net, last_net_ts = None, time.monotonic()

        while True:
            try:
                cpu = psutil.cpu_percent(interval=self.interval)
                cores = psutil.cpu_percent(interval=None, percpu=True)
                now = time.monotonic()
                net = psutil.net_io_counters()
                rx_kbps = tx_kbps = 0.0
                if last_net is not None and now > last_net_ts:
                    elapsed = now - last_net_ts
                    rx_kbps = max(0.0, (net.bytes_recv - last_net.bytes_recv) * 8 / 1000 / elapsed)
                    tx_kbps = max(0.0, (net.bytes_sent - last_net.bytes_sent) * 8 / 1000 / elapsed)
                last_net, last_net_ts = net, now

                vm = psutil.virtual_memory()
                swap = psutil.swap_memory()
                try:
                    disk = psutil.disk_usage("/")
                except Exception:
                    disk = None
                try:
                    freq = psutil.cpu_freq()
                    freq_mhz = round(freq.current) if freq else None
                except Exception:
                    freq_mhz = None
                try:
                    proc_cpu = proc.cpu_percent(interval=None)
                except Exception:
                    proc_cpu = None
                try:
                    rss = proc.memory_info().rss
                    threads = proc.num_threads()
                except Exception:
                    rss, threads = None, None

                data = {
                    "available": True,
                    "ts": time.time(),
                    "hostname": socket.gethostname(),
                    "platform": platform.platform(),
                    "uptime_sec": max(0, int(time.time() - psutil.boot_time())),
                    "load": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
                    "cpu": {
                        "count": psutil.cpu_count(logical=True),
                        "physical": psutil.cpu_count(logical=False),
                        "percent": round(cpu, 1),
                        "per_core": [round(x, 1) for x in cores],
                        "freq_mhz": freq_mhz,
                    },
                    "memory": {
                        "total": vm.total,
                        "used": vm.used,
                        "available": vm.available,
                        "percent": round(vm.percent, 1),
                    },
                    "swap": {
                        "total": swap.total,
                        "used": swap.used,
                        "percent": round(swap.percent, 1),
                    },
                    "disk": ({
                        "path": "/",
                        "total": disk.total,
                        "used": disk.used,
                        "free": disk.free,
                        "percent": round(disk.percent, 1),
                    } if disk else None),
                    "network": {
                        "rx_kbps": round(rx_kbps, 1),
                        "tx_kbps": round(tx_kbps, 1),
                        "rx_total": net.bytes_recv,
                        "tx_total": net.bytes_sent,
                    },
                    "process": {
                        "pid": proc.pid,
                        "rss": rss,
                        "cpu_percent": round(proc_cpu, 1) if proc_cpu is not None else None,
                        "threads": threads,
                        "uptime_sec": max(0, int(time.time() - proc.create_time())),
                    },
                }
                with self._lock:
                    self._data = data
            except Exception:
                logger.exception("[METRICS] system sampler failed:")
                time.sleep(1.0)

    def _quick_snapshot(self, proc) -> Dict[str, Any]:
        vm = psutil.virtual_memory()
        swap = psutil.swap_memory()
        try:
            disk = psutil.disk_usage("/")
        except Exception:
            disk = None
        net = psutil.net_io_counters()
        return {
            "available": True,
            "loading": False,
            "ts": time.time(),
            "hostname": socket.gethostname(),
            "platform": platform.platform(),
            "uptime_sec": max(0, int(time.time() - psutil.boot_time())),
            "load": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
            "cpu": {
                "count": psutil.cpu_count(logical=True),
                "physical": psutil.cpu_count(logical=False),
                "percent": 0.0,
                "per_core": [],
                "freq_mhz": None,
            },
            "memory": {
                "total": vm.total, "used": vm.used,
                "available": vm.available, "percent": round(vm.percent, 1),
            },
            "swap": {"total": swap.total, "used": swap.used, "percent": round(swap.percent, 1)},
            "disk": ({
                "path": "/", "total": disk.total, "used": disk.used,
                "free": disk.free, "percent": round(disk.percent, 1),
            } if disk else None),
            "network": {"rx_kbps": 0.0, "tx_kbps": 0.0,
                        "rx_total": net.bytes_recv, "tx_total": net.bytes_sent},
            "process": {
                "pid": proc.pid, "rss": None, "cpu_percent": None,
                "threads": None, "uptime_sec": None,
            },
        }


# ─── NPU 采样（Ascend npu-smi） ──────────────────────────────────────────
_NPU_EXE = shutil.which("npu-smi") or next(
    (p for p in ("/usr/local/sbin/npu-smi", "/usr/local/bin/npu-smi") if os.path.exists(p)),
    None,
)
_NPU_HEALTH = {"OK", "Warning", "Alarm", "Critical"}


def _num(text: Any) -> Optional[float]:
    try:
        return float(str(text).strip())
    except (TypeError, ValueError):
        return None


def parse_npu_info(text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """解析 npu-smi info 的卡片表与进程表。

    卡片表两行一组（每行 3 列，第 3 列内是空格对齐的数字）：
      | 0  910B4-1 | OK | 77.0                 44   0 / 0 |
      | 0          | 0000:85:00.0 | 0   0 / 0   9977 / 65536 |
    进程表每行 5 列：
      | 6  0 | 2288287 | python | 40944 | NA |
    """
    card_head = re.compile(r"^(\S+)\s+(\S+)\s+(\S+)\s*/\s*(\S+)$")
    card_body = re.compile(r"^(\S+)\s+(\S+)\s*/\s*(\S+)\s+(\S+)\s*/\s*(\S+)$")
    cards: List[Dict[str, Any]] = []
    procs: List[Dict[str, Any]] = []
    pending: Optional[Dict[str, Any]] = None
    for line in text.splitlines():
        if line.count("|") < 2:
            continue
        cols = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cols) == 3:
            m = re.match(r"^(\d+)\s+(\S+)$", cols[0])
            if m and cols[1] in _NPU_HEALTH:
                head = card_head.match(cols[2])
                pending = {
                    "id": int(m.group(1)),
                    "name": m.group(2),
                    "health": cols[1],
                }
                if head:
                    pending.update({
                        "power_w": _num(head.group(1)),
                        "temp_c": _num(head.group(2)),
                    })
                continue
            if pending is not None and cols[0].isdigit():
                body = card_body.match(cols[2])
                if body:
                    mem_used, mem_total = _num(body.group(2)), _num(body.group(3))
                    hbm_used, hbm_total = _num(body.group(4)), _num(body.group(5))
                    pending.update({
                        "bus_id": cols[1],
                        "aicore_percent": _num(body.group(1)),
                        "mem_used_mb": mem_used,
                        "mem_total_mb": mem_total,
                        "hbm_used_mb": hbm_used,
                        "hbm_total_mb": hbm_total,
                        "hbm_percent": (round(hbm_used / hbm_total * 100, 1)
                                        if hbm_used is not None and hbm_total else None),
                    })
                cards.append(pending)
                pending = None
                continue
        if (len(cols) == 5 and cols[1].isdigit()
                and re.match(r"^\d+\s+\d+$", cols[0])):
            npu, chip = cols[0].split()[:2]
            procs.append({
                "npu": int(npu),
                "chip": int(chip),
                "pid": int(cols[1]),
                "name": cols[2],
                "mem_mb": _num(cols[3]),
            })
    return cards, procs


class _NpuSampler:
    """后台线程按 KUNYU_METRICS_NPU_INTERVAL_SEC（默认 10 秒）跑一次 npu-smi info。

    npu-smi 是外部进程调用，受 KUNYU_METRICS_NPU_TIMEOUT_SEC（默认 8 秒）限制；
    超时/失败只更新 error 并保留上一份成功数据，采样线程继续下一轮，不影响 HTTP
    请求与事件循环。
    """

    def __init__(self, interval: Optional[float] = None,
                 timeout: Optional[float] = None):
        self.interval = (max(1.0, interval) if interval is not None
                         else _env_interval("KUNYU_METRICS_NPU_INTERVAL_SEC", 10.0, 1.0))
        self.timeout = (max(1.0, timeout) if timeout is not None
                        else _env_interval("KUNYU_METRICS_NPU_TIMEOUT_SEC", 8.0, 1.0))
        self._lock = threading.Lock()
        self._data: Dict[str, Any] = {
            "available": None, "loading": True, "cards": [], "processes": [], "ts": 0,
        }
        self._thread: Optional[threading.Thread] = None

    def start(self):
        if not _SAMPLERS_ENABLED:
            return
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run, name="admin-metrics-npu", daemon=True
        )
        self._thread.start()

    def snapshot(self) -> Dict[str, Any]:
        if not _SAMPLERS_ENABLED:
            return {"available": False, "error": "samplers disabled",
                    "cards": [], "processes": []}
        self.start()
        with self._lock:
            return dict(self._data)

    def _run(self):
        while True:
            try:
                self._refresh()
            except Exception:  # _refresh 已兜底；这里保证线程不因意外异常退出
                logger.exception("[METRICS] npu sampler loop failed:")
            time.sleep(self.interval)

    def _mark_error(self, message: Any):
        with self._lock:
            # 保留上一次成功数据，只更新错误，避免面板在抖动时清空
            data = dict(self._data)
            data.update({"available": False, "loading": False,
                         "error": str(message)[:160], "ts": time.time()})
            self._data = data

    def _refresh(self):
        if not _NPU_EXE:
            with self._lock:
                self._data = {"available": False, "loading": False, "cards": [],
                              "processes": [], "ts": time.time(),
                              "error": "未安装 npu-smi"}
            return
        try:
            out = subprocess.run(
                [_NPU_EXE, "info"], capture_output=True, text=True,
                timeout=self.timeout,
            )
            if out.returncode != 0:
                raise RuntimeError((out.stderr or out.stdout or "").strip()[:160]
                                   or f"npu-smi exit {out.returncode}")
            cards, procs = parse_npu_info(out.stdout)
            with self._lock:
                self._data = {
                    "available": True, "loading": False, "cards": cards,
                    "processes": procs, "ts": time.time(), "error": None,
                }
        except subprocess.TimeoutExpired:
            logger.warning("[METRICS] npu-smi timeout after %.1fs", self.timeout)
            self._mark_error(f"npu-smi timeout {self.timeout:.1f}s")
        except Exception as exc:
            logger.warning("[METRICS] npu-smi failed: %s", exc)
            self._mark_error(exc)


_system = _SystemSampler()
_npu = _NpuSampler()
# 路由注册时就开始采样：页面首次打开即可看到 CPU/NPU，而不是等第一轮采样。
# 单元测试/离线导入可设 KUNYU_METRICS_NO_SAMPLERS=1 关掉后台线程。
if os.environ.get("KUNYU_METRICS_NO_SAMPLERS", "0") != "1":
    _system.start()
    _npu.start()


# ─── 服务链路探活 ────────────────────────────────────────────────────────
def _join(base: str, path: str) -> str:
    return str(base or "").rstrip("/") + path


def _eval_app(payload: Any) -> Tuple[str, str]:
    if isinstance(payload, dict) and payload.get("code") == 0:
        return "up", "主持 API 正常"
    return "degraded", "接口未返回成功"


def _eval_render(payload: Any) -> Tuple[str, str]:
    if not isinstance(payload, dict):
        return "degraded", "响应不是 JSON"
    if payload.get("ok") is False:
        return "degraded", "健康检查返回 ok=false"
    load_sec = payload.get("load_sec")
    frames = payload.get("frames")
    parts = []
    if load_sec is not None:
        parts.append(f"模型加载 {load_sec}s")
    if frames is not None:
        parts.append(f"累计渲染 {frames} 帧")
    return "up", " · ".join(parts) or "渲染服务正常"


def _eval_tts(payload: Any) -> Tuple[str, str]:
    if not isinstance(payload, dict):
        return "degraded", "响应不是 JSON"
    voices = payload.get("voices") or []
    uploaded = payload.get("uploaded_voices") or []
    voice_names = {v.get("name") if isinstance(v, dict) else str(v) for v in voices}
    uploaded_names = {v.get("name") if isinstance(v, dict) else str(v) for v in uploaded}
    if uploaded_names and uploaded_names.issubset(voice_names):
        preset_count = max(0, len(voices) - len(uploaded))
        if preset_count == 0 and len(voices) > 0:
            return "up", f"共 {len(voices)} 个音色（含 {len(uploaded)} 个克隆）"
        return "up", f"{preset_count} 个预设音色 · {len(uploaded)} 个克隆音色"
    return "up", f"{len(voices)} 个预设音色 · {len(uploaded)} 个克隆音色"


def _eval_asr_models(payload: Any) -> Tuple[str, str]:
    """vLLM (Qwen3-ASR) answers /v1/models; SenseVoice answers /healthz (#233)."""
    if not isinstance(payload, dict):
        return "degraded", "响应不是 JSON"
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        return "degraded", "模型列表为空"
    model = data[0] if isinstance(data[0], dict) else {}
    parts = ["Qwen3-ASR", str(model.get("id") or "")]
    if model.get("max_model_len"):
        parts.append(f"上下文 {model.get('max_model_len')}")
    return "up", " · ".join(p for p in parts if p)


def _eval_asr(payload: Any) -> Tuple[str, str]:
    if not isinstance(payload, dict):
        return "degraded", "响应不是 JSON"
    if payload.get("ok") is not True or payload.get("loaded") is False:
        return "degraded", "ASR 未就绪"
    return "up", " / ".join(str(x) for x in (
        payload.get("model"), payload.get("device"),
        f"{payload.get('threads')} 线程" if payload.get("threads") else None,
    ) if x)


def _eval_llm(payload: Any) -> Tuple[str, str]:
    if not isinstance(payload, dict):
        return "degraded", "响应不是 JSON"
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        return "degraded", "模型列表为空"
    model = data[0] if isinstance(data[0], dict) else {}
    parts = [str(model.get("id") or "")]
    if model.get("max_model_len"):
        parts.append(f"上下文 {model.get('max_model_len')}")
    return "up", " · ".join(p for p in parts if p)


def _link_specs(opt) -> List[Dict[str, Any]]:
    host_url = os.environ.get("HOST_SERVER_URL", "").strip()
    if not host_url:
        scheme = "https" if (getattr(opt, "ssl_cert", "") and getattr(opt, "ssl_key", "")) else "http"
        host_url = f"{scheme}://127.0.0.1:{getattr(opt, 'listenport', 8010)}"
    render_url = getattr(opt, "render_url", "") or os.environ.get("RENDER_URL", "")
    tts_url = (getattr(opt, "TTS_SERVER", "") or os.environ.get("TTS_SERVER", ""))
    # 探针必须探“生效后端”：HOST_ASR_BACKEND=qwen3 时 18800 上的 SenseVoice
    # 只能证明备用引擎活着，不能证明参会者的语音进得了 ASR（#233）。
    from host.engine_health import asr_backend
    asr = asr_backend()
    asr_eval = _eval_asr_models if asr["eval"] == "models" else _eval_asr
    llm_url = os.environ.get("MAGPIE_BASE_URL", "http://127.0.0.1:18010/v1")

    specs = [
        {"key": "app", "name": "应用服务", "hint": "WebRTC / 主持 API",
         "url": _join(host_url, "/api/host/status"), "eval": _eval_app},
        {"key": "render", "name": "数字人渲染", "hint": "MuseTalk",
         "url": _join(render_url, "/health"), "eval": _eval_render},
        {"key": "tts", "name": "TTS 语音合成", "hint": "Qwen3-TTS",
         "url": _join(tts_url, "/v1/audio/voices"), "eval": _eval_tts},
        {"key": "asr", "name": "ASR 语音识别", "hint": asr["label"],
         "url": _join(asr["url"], asr["path"]), "eval": asr_eval},
        {"key": "llm", "name": "LLM 大模型", "hint": "qwen35b",
         "url": _join(llm_url, "/models"), "eval": _eval_llm},
    ]
    return specs


_LINK_CACHE_LOCK = threading.Lock()
_LINK_CACHE: Dict[str, Any] = {"ts": 0.0, "items": []}
_LINK_CACHE_TTL = 4.0


async def _probe_one(session, spec: Dict[str, Any]) -> Dict[str, Any]:
    start = time.perf_counter()
    item = {
        "key": spec["key"], "name": spec["name"], "hint": spec["hint"],
        "url": spec["url"], "status": "down", "latency_ms": None,
        "http_status": None, "detail": "",
    }
    try:
        async with session.get(spec["url"]) as resp:
            text = await resp.text()
            item["latency_ms"] = round((time.perf_counter() - start) * 1000, 1)
            item["http_status"] = resp.status
            if resp.status >= 400:
                item["detail"] = f"HTTP {resp.status}"
                return item
            try:
                payload = json.loads(text) if text.strip() else None
            except Exception:
                payload = None
            item["status"], item["detail"] = spec["eval"](payload)
    except asyncio.TimeoutError:
        item["latency_ms"] = round((time.perf_counter() - start) * 1000, 1)
        item["detail"] = "探活超时"
    except Exception as exc:
        item["latency_ms"] = round((time.perf_counter() - start) * 1000, 1)
        item["detail"] = f"{type(exc).__name__}: {exc}"[:140]
    return item


async def probe_links(opt, force: bool = False) -> List[Dict[str, Any]]:
    now = time.monotonic()
    with _LINK_CACHE_LOCK:
        if (not force and _LINK_CACHE["items"]
                and now - _LINK_CACHE["ts"] < _LINK_CACHE_TTL):
            return [dict(x) for x in _LINK_CACHE["items"]]

    from aiohttp import ClientSession, ClientTimeout, TCPConnector
    specs = _link_specs(opt)
    timeout = ClientTimeout(total=2.0, connect=1.2)
    connector = TCPConnector(limit=10, ssl=False)
    async with ClientSession(timeout=timeout, connector=connector) as session:
        items = await asyncio.gather(*[_probe_one(session, s) for s in specs])
    with _LINK_CACHE_LOCK:
        _LINK_CACHE["ts"] = time.monotonic()
        _LINK_CACHE["items"] = list(items)
    return list(items)


# ─── 会议 / 音频链路 ─────────────────────────────────────────────────────
def _short(text: Any, limit: int = 70) -> str:
    value = str(text or "").strip()
    return value if len(value) <= limit else value[:limit] + "…"


def meeting_snapshot() -> Dict[str, Any]:
    try:
        from host.runner import runner
        status = runner.status()
    except Exception as exc:
        return {"available": False, "active": False,
                "error": f"{type(exc).__name__}: {exc}"[:160]}

    brain = status.get("brain") or {}
    now = time.time()
    state = brain.get("state")
    live = state in ("discussing", "closing")
    transcript = brain.get("transcript") or []
    host_log = brain.get("host_log") or []
    started = status.get("started_at") or brain.get("started_at")
    duration = max(0, int(now - started)) if live and started else 0
    item = (brain.get("agenda") or [{}])[brain.get("current", 0):][:1]
    item = item[0] if item and isinstance(item[0], dict) else {}
    last_transcript = transcript[-1] if transcript else {}
    last_host = host_log[-1] if host_log else {}

    floor = None
    try:
        brain_obj = getattr(runner, "brain", None)
        if brain_obj is not None and getattr(brain_obj, "floor_v2", False):
            floor_obj = getattr(brain_obj, "floor", None)
            if floor_obj is not None:
                floor = floor_obj.status()
    except Exception:
        floor = None

    kinds: Dict[str, int] = {}
    for entry in host_log:
        kind = str((entry or {}).get("kind") or "host")
        kinds[kind] = kinds.get(kind, 0) + 1

    last_voice_at = brain.get("last_voice_at")
    brain_obj = getattr(runner, "brain", None)
    run_id = getattr(brain_obj, "run_id", None) if brain_obj is not None else None
    if not run_id and status.get("meeting_id") and started:
        run_id = f"{status.get('meeting_id')}:{int(started)}"
    trace_summary = None
    if live and run_id:
        try:
            from utils import trace
            trace_summary = trace.summary(run_id)
        except Exception:
            trace_summary = None
    return {
        "available": True,
        "active": bool(live),
        "running": bool(status.get("running")),
        "state": state,
        "meeting_id": status.get("meeting_id"),
        "run_id": run_id,
        "sessionid": status.get("sessionid"),
        "duration_sec": duration,
        "started_at": started,
        "agenda": {
            "current": brain.get("current"),
            "total": len(brain.get("agenda") or []),
            "title": item.get("title"),
            "next_title": brain.get("next_title"),
            "item_elapsed_sec": brain.get("item_elapsed_sec"),
            "item_remaining_sec": brain.get("item_remaining_sec"),
        },
        "transcript": {
            "count": len(transcript),
            "per_min": round(len(transcript) / max(duration / 60.0, 0.5), 1) if live else 0.0,
            "last_at": last_transcript.get("t"),
            "last_age_sec": (max(0, int(now - last_transcript["t"]))
                             if last_transcript.get("t") else None),
            "last_text": _short(last_transcript.get("text")),
            "partial_chars": len(str(brain.get("partial") or "")),
        },
        "host": {
            "count": len(host_log),
            "kinds": kinds,
            "last_at": last_host.get("t"),
            "last_age_sec": (max(0, int(now - last_host["t"]))
                             if last_host.get("t") else None),
            "last_kind": last_host.get("kind"),
            "last_text": _short(last_host.get("text")),
        },
        "speaking": bool(brain.get("speaking")),
        "muted": bool(brain.get("muted")),
        "standby": bool(brain.get("standby")),
        "last_voice_age_sec": (max(0, int(now - last_voice_at))
                               if live and last_voice_at else None),
        "asr": {
            "connected": bool(status.get("asr_connected")),
            "backend": status.get("asr_backend"),
            "error": status.get("asr_error"),
        },
        "tts": {
            "backend": status.get("tts_backend"),
            "error": status.get("tts_error"),
        },
        "render": {
            "audio_only": bool(status.get("render_audio_only")),
            "error": status.get("render_error"),
        },
        "audio": {
            "capture": status.get("capture"),
            "mode": status.get("mode"),
            "frames": status.get("source_frames"),
            "rms": status.get("source_rms"),
            "error": status.get("source_error"),
            "wav_completed": status.get("wav_completed"),
        },
        "kb": brain.get("kb"),
        "floor": floor,
        "sli": trace_summary,
        "error": status.get("error"),
    }


# ─── WebRTC 链路 ─────────────────────────────────────────────────────────
_RTC_PREV: Dict[str, Tuple[float, int]] = {}
_RTC_PREV_LOCK = threading.Lock()


def _rate_kbps(key: str, total_bytes: Optional[int], now: float) -> Optional[float]:
    if total_bytes is None:
        return None
    with _RTC_PREV_LOCK:
        prev = _RTC_PREV.get(key)
        _RTC_PREV[key] = (now, int(total_bytes))
    if not prev or now <= prev[0]:
        return None
    delta = int(total_bytes) - prev[1]
    if delta < 0:  # 连接重建后计数归零
        return None
    return round(delta * 8 / 1000 / (now - prev[0]), 1)


async def webrtc_snapshot(rtc, sessionid: Optional[str]) -> Dict[str, Any]:
    result: Dict[str, Any] = {"available": False, "sessionid": sessionid,
                              "peers": [], "client": None}
    pcs = []
    used_rate_keys = set()
    try:
        if rtc is not None and sessionid:
            pcs = list((getattr(rtc, "pcs_by_session", {}) or {}).get(sessionid) or ())
    except Exception:
        pcs = []

    for pc in pcs:
        now = time.monotonic()
        peer: Dict[str, Any] = {
            "connection_state": getattr(pc, "connectionState", None),
            "ice_connection_state": getattr(pc, "iceConnectionState", None),
            "signaling_state": getattr(pc, "signalingState", None),
            "video": None,
            "audio": None,
        }
        try:
            player = (getattr(rtc, "_players", {}) or {}).get(pc)
            if player is not None:
                for kind in ("video", "audio"):
                    track = getattr(player, kind, None)
                    stats_fn = getattr(track, "stats", None)
                    if callable(stats_fn):
                        try:
                            peer[kind] = stats_fn()
                        except Exception:
                            pass
        except Exception:
            pass
        try:
            report = await asyncio.wait_for(pc.getStats(), timeout=1.5)
            for stat in report.values():
                if getattr(stat, "type", "") != "outbound-rtp":
                    continue
                kind = getattr(stat, "kind", None)
                if kind not in ("video", "audio"):
                    continue
                media = peer.setdefault(kind, {}) or {}
                bytes_sent = getattr(stat, "bytesSent", None)
                rate_key = f"{id(pc)}:{kind}"
                used_rate_keys.add(rate_key)
                media.update({
                    "bytes_sent": bytes_sent,
                    "packets_sent": getattr(stat, "packetsSent", None),
                    "kbps": _rate_kbps(rate_key, bytes_sent, now),
                })
                peer[kind] = media
        except Exception as exc:
            peer["stats_error"] = f"{type(exc).__name__}: {exc}"[:120]
        result["peers"].append(peer)

    # 清理已关闭 PC 的码率缓存，避免 id 复用/长期运行累积。
    with _RTC_PREV_LOCK:
        cutoff = time.monotonic() - 120
        for key in list(_RTC_PREV):
            if key not in used_rate_keys and _RTC_PREV[key][0] < cutoff:
                _RTC_PREV.pop(key, None)

    result["available"] = bool(pcs)
    if sessionid:
        try:
            from server import webrtc_stats as client_stats
            result["client"] = client_stats.snapshot(sessionid)
        except Exception:
            result["client"] = None
    return result


# ─── 告警汇总 ──────────────────────────────────────────────────────────
def _build_alerts(server: Dict[str, Any], links: List[Dict[str, Any]],
                  meeting: Dict[str, Any], webrtc: Dict[str, Any]) -> List[Dict[str, str]]:
    alerts: List[Dict[str, str]] = []

    def add(level: str, text: str):
        alerts.append({"level": level, "text": text})

    for link in links:
        if link.get("status") == "down":
            add("error", f"{link.get('name')} 不可达：{link.get('detail') or '连接失败'}")
        elif link.get("status") == "degraded":
            add("warn", f"{link.get('name')} 状态异常：{link.get('detail') or '降级'}")

    if meeting.get("active"):
        audio = meeting.get("audio") or {}
        if audio.get("capture") != "none" and not (meeting.get("asr") or {}).get("connected"):
            add("error", "ASR 未连接，会议已听不到现场声音")
        if (meeting.get("tts") or {}).get("error"):
            add("error", f"TTS 播报失败：{meeting['tts']['error']}")
        render = meeting.get("render") or {}
        if render.get("error"):
            add("error", f"数字人渲染异常：{render['error']}")
        elif render.get("audio_only"):
            add("warn", "数字人已降级为仅音频模式")
        if audio.get("error"):
            add("error", f"收音异常：{audio['error']}")
    elif meeting.get("available"):
        if (meeting.get("tts") or {}).get("error"):
            add("warn", f"TTS 上次播报失败：{meeting['tts']['error']}")

    cpu = (server.get("cpu") or {}).get("percent")
    if cpu is not None and cpu >= 90:
        add("warn", f"CPU 负载偏高：{cpu}%")
    mem = (server.get("memory") or {}).get("percent")
    if mem is not None and mem >= 90:
        add("warn", f"内存使用偏高：{mem}%")
    disk = (server.get("disk") or {}).get("percent")
    if disk is not None and disk >= 90:
        add("warn", f"磁盘使用偏高：{disk}%")

    npu = server.get("npu") or {}
    for card in npu.get("cards") or []:
        temp = card.get("temp_c")
        if temp is not None and temp >= 90:
            add("error", f"NPU 卡{card.get('id')} 温度 {temp}°C")
        elif temp is not None and temp >= 82:
            add("warn", f"NPU 卡{card.get('id')} 温度偏高：{temp}°C")
        hbm = card.get("hbm_percent")
        if hbm is not None and hbm >= 95:
            add("warn", f"NPU 卡{card.get('id')} HBM 使用 {hbm}%")

    client = webrtc.get("client") or {}
    if meeting.get("active") and client:
        age = client.get("age_sec")
        if age is not None and age > 20:
            add("warn", "页面 WebRTC 指标超过 20 秒未更新")
    return alerts


async def collect(opt, rtc=None, force: bool = False,
                  probes=None) -> Dict[str, Any]:
    """采集完整监控快照；任何子项失败都不会抛出。"""
    server = _system.snapshot()
    server["npu"] = _npu.snapshot()
    try:
        if probes is not None:
            links = (await probes.refresh(force=True) if force else probes.snapshot())
            if not links:
                links = await probes.refresh(force=True)
        else:
            links = await probe_links(opt, force=force)
    except Exception as exc:
        logger.warning("[METRICS] link probe failed: %s", exc)
        links = []
    meeting = await asyncio.to_thread(meeting_snapshot)
    try:
        webrtc = await webrtc_snapshot(rtc, meeting.get("sessionid"))
    except Exception as exc:
        logger.warning("[METRICS] webrtc snapshot failed: %s", exc)
        webrtc = {"available": False, "peers": [], "client": None, "error": str(exc)[:120]}
    alerts = _build_alerts(server, links, meeting, webrtc)
    errors = sum(1 for a in alerts if a["level"] == "error")
    warnings = sum(1 for a in alerts if a["level"] == "warn")
    return {
        "ts": time.time(),
        "health": {
            "status": "error" if errors else ("warn" if warnings else "ok"),
            "errors": errors, "warnings": warnings,
        },
        "server": server,
        "links": links,
        "meeting": meeting,
        "webrtc": webrtc,
        "alerts": alerts,
    }
