"""Thin wrapper: run the repo's run_host_scenario.py on perf ports >= 8021.

The original tool hard-codes an allow-list of isolated timing ports (8016-8020).
This wrapper only widens that allow-list for the isolated instances used by
perf_e2e_20261206; it does not change the scenario code itself.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import run_host_scenario as scenario  # noqa: E402

for port in (8021, 8022, 8023, 8024, 8025, 8026, 8027, 8028):
    scenario.ISOLATED_TIMING_SERVERS.add(f"http://127.0.0.1:{port}")
    scenario.ISOLATED_TIMING_SERVERS.add(f"https://127.0.0.1:{port}")

if __name__ == "__main__":
    asyncio.run(scenario.main())
