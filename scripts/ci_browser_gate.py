#!/usr/bin/env python3
"""CI 浏览器门：缺 Playwright / 缺 Chromium / 有用例 skip 都必须失败。

本地开发仍按仓库既有约定用单测跑（没装 Playwright 时模块级 skip）：

    python -m unittest -v tests.test_home_voice_meeting_gate
    python -m unittest -v tests.test_home_voice_reconnect_browser

本脚本只给 CI（.github/workflows/ci.yml 的 browser job）用，把“静默跳过”
变成红：
  1. 预检阶段真的启动一次 Chromium —— 依赖或浏览器缺失时退出 2；
  2. 按 scripts/ci_browser_modules.txt 跑模块，任何 failure/error/skip 退出 1。

用法：
  python scripts/ci_browser_gate.py                   # 预检 + 清单全部模块
  python scripts/ci_browser_gate.py --preflight-only  # 只预检（workflow 单列一步）

退出码：0 全绿；1 有用例失败/跳过；2 预检失败（缺 Playwright/Chromium/系统依赖）。
"""
from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "scripts" / "ci_browser_modules.txt"

HINT = (
    "请先安装浏览器测试依赖：\n"
    "  python -m pip install aiohttp playwright\n"
    "  python -m playwright install --with-deps chromium\n"
    "（Ubuntu CI 用 actions/setup-python + playwright install；本地 Windows 只需 "
    "python -m playwright install chromium）"
)


def preflight() -> int:
    """真的启动 Chromium，证明这一个 job 有可用的浏览器。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        print(f"FAIL  预检：无法 import playwright（{exc}）\n{HINT}")
        return 2
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--no-sandbox"])
            version = browser.version
            browser.close()
    except Exception as exc:  # 浏览器缺失/系统依赖缺失/沙箱问题
        print(f"FAIL  预检：Chromium 启动失败：{exc}\n{HINT}")
        return 2
    print(f"PASS  预检：Chromium {version} 可启动")
    return 0


def modules() -> list[str]:
    if not MANIFEST.is_file():
        raise SystemExit(f"FAIL  找不到清单 {MANIFEST.relative_to(ROOT)}")
    entries = [
        line.strip()
        for line in MANIFEST.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    if not entries:
        raise SystemExit("FAIL  scripts/ci_browser_modules.txt 为空")
    return entries


def run(names: list[str]) -> int:
    sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for name in names:
        try:
            loaded = loader.loadTestsFromName(name)
        except Exception as exc:  # import 失败（少依赖/语法错）也算红
            print(f"FAIL  无法加载 {name}：{exc}")
            return 1
        if not loaded.countTestCases():
            print(f"FAIL  {name} 没有任何用例")
            return 1
        suite.addTests(loaded)

    result = unittest.TextTestRunner(verbosity=2, stream=sys.stdout).run(suite)
    if result.skipped:
        # CI 里 skip 等于“没测”——点出来，不让 job 变绿。
        print(f"\nFAIL  {len(result.skipped)} 个用例被跳过（CI 不允许 skip）：")
        for test, reason in result.skipped:
            print(f"  - {test.id()}: {reason}")
        print(HINT)
        return 1
    if not result.wasSuccessful():
        print(f"\nFAIL  {len(result.failures)} failure / {len(result.errors)} error")
        return 1
    print(f"\nPASS  {result.testsRun} 个真浏览器用例全部通过")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--preflight-only", action="store_true",
                        help="只做 Chromium 预检，不跑用例")
    args = parser.parse_args(argv)
    rc = preflight()
    if rc or args.preflight_only:
        return rc
    return run(modules())


if __name__ == "__main__":
    sys.exit(main())
