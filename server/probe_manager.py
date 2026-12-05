"""后台链路探针。

prober 独立于页面轮询运行：每 15 秒探一次 5 条依赖链路，记录连续失败、
延迟和最近成功时间；后台监控/readiness 只读缓存，避免每次请求同步探活。
"""
from __future__ import annotations

import asyncio
import copy
import time
from typing import Any, Dict, List, Optional

from utils.logger import logger
from server.admin_metrics import probe_links


class ProbeManager:
    def __init__(self, opt, interval: float = 15.0):
        self.opt = opt
        self.interval = max(5.0, float(interval or 15.0))
        self._links: List[Dict[str, Any]] = []
        self._updated_at = 0.0
        self._updated_mono = 0.0
        self._failures: Dict[str, int] = {}
        self._last_ok: Dict[str, float] = {}
        self._lock = asyncio.Lock()
        self._task: Optional[asyncio.Task] = None

    async def refresh(self, force: bool = False) -> List[Dict[str, Any]]:
        async with self._lock:
            now = time.monotonic()
            if (not force and self._links
                    and now - self._updated_mono < min(5.0, self.interval)):
                return copy.deepcopy(self._links)
            try:
                links = await probe_links(self.opt, force=True)
            except Exception as exc:
                logger.warning("[PROBE] refresh failed: %s", exc)
                links = []
            wall = time.time()
            for item in links:
                key = item.get("key") or ""
                status = item.get("status")
                if status == "up":
                    self._failures[key] = 0
                    self._last_ok[key] = wall
                else:
                    self._failures[key] = self._failures.get(key, 0) + 1
                item["failures"] = self._failures.get(key, 0)
                item["last_ok_at"] = self._last_ok.get(key)
            self._links = links
            self._updated_at = wall
            self._updated_mono = now
            return copy.deepcopy(self._links)

    def snapshot(self) -> List[Dict[str, Any]]:
        links = copy.deepcopy(self._links)
        age = round(time.time() - self._updated_at, 1) if self._updated_at else None
        for item in links:
            item["age_sec"] = age
        return links

    def health(self, core: Optional[List[str]] = None) -> Dict[str, Any]:
        # 开会的最小依赖：渲染、TTS、ASR。LLM 用于自由问答，缺失时标记
        # full=false，但不阻塞“可以开场”。
        core = core or ["render", "tts", "asr"]
        links = self.snapshot()
        by_key = {item.get("key"): item for item in links}
        checks = {}
        ready = True
        for key in core:
            item = by_key.get(key)
            if item is None:
                checks[key] = {"status": "unknown", "ready": False}
                ready = False
                continue
            ok = item.get("status") == "up"
            checks[key] = {
                "status": item.get("status"),
                "ready": ok,
                "latency_ms": item.get("latency_ms"),
                "failures": item.get("failures", 0),
                "age_sec": item.get("age_sec"),
                "detail": item.get("detail"),
            }
            ready = ready and ok
        full = ready and (by_key.get("llm") or {}).get("status") == "up"
        return {"ready": ready, "full": full, "checks": checks,
                "checked_at": self._updated_at, "interval_sec": self.interval}

    def start(self):
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="admin-probe-loop")

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run(self):
        while True:
            try:
                await self.refresh(force=True)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[PROBE] loop failed:")
            await asyncio.sleep(self.interval)
