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
  python scripts/ci_browser_gate.py --shard-index 2 --shard-total 12
                                                      # 只跑第 2/12 个用例级分片（workflow 并行分片）
  python scripts/ci_browser_gate.py --shard-index 2 --shard-total 4 --shard-level module
                                                      # 按模块级分片（旧模式，保留对照）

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


def select_shard(names: list[str], index: int, total: int) -> list[str]:
    """确定性轮转分片：第 index 片（1 起）取清单中 pos % total == index-1 的模块。"""
    if total < 1:
        raise SystemExit(f"FAIL  --shard-total 必须 ≥1，收到 {total}")
    if not 1 <= index <= total:
        raise SystemExit(f"FAIL  --shard-index 必须在 1..{total}，收到 {index}")
    if total == 1:
        return names
    picked = [name for pos, name in enumerate(names) if pos % total == index - 1]
    if not picked:
        raise SystemExit(
            f"FAIL  分片 {index}/{total} 为空（清单只有 {len(names)} 个模块）"
        )
    return picked


def iter_cases(suite: unittest.TestSuite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from iter_cases(item)
        else:
            yield item


def load_suites(names: list[str]) -> list[unittest.TestSuite] | None:
    sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    suites: list[unittest.TestSuite] = []
    for name in names:
        try:
            loaded = loader.loadTestsFromName(name)
        except Exception as exc:  # import 失败（少依赖/语法错）也算红
            print(f"FAIL  无法加载 {name}：{exc}")
            return None
        if not loaded.countTestCases():
            print(f"FAIL  {name} 没有任何用例")
            return None
        suites.append(loaded)
    return suites


def execute(suite: unittest.TestSuite) -> int:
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


def run(names: list[str]) -> int:
    suites = load_suites(names)
    if suites is None:
        return 1
    suite = unittest.TestSuite()
    for loaded in suites:
        suite.addTests(loaded)
    return execute(suite)


def pick_test_shard(cases: list, index: int, total: int) -> list:
    """用例级轮转：第 index 片取 pos % total == index-1 的用例。"""
    return [case for pos, case in enumerate(cases) if pos % total == index - 1]


def run_test_shard(names: list[str], index: int, total: int) -> int:
    """用例级轮转分片：把全部模块摊平成用例后按 pos % total 分发。

    重模块（如 reconnect 13 个用例、cover_entry 10 个）能拆到多个分片，
    避免模块级分片时单个重模块独占一个分片的最长尾。
    """
    suites = load_suites(names)
    if suites is None:
        return 1
    cases = [case for loaded in suites for case in iter_cases(loaded)]
    picked = pick_test_shard(cases, index, total)
    if not picked:
        print(f"FAIL  分片 {index}/{total} 没有分到用例（共 {len(cases)} 个）")
        return 1
    modules = list(dict.fromkeys(type(case).__module__ for case in picked))
    print(f"分片 {index}/{total}（用例级）: {len(picked)}/{len(cases)} 个用例，"
          f"{len(modules)} 个模块")
    return execute(unittest.TestSuite(picked))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--preflight-only", action="store_true",
                        help="只做 Chromium 预检，不跑用例")
    parser.add_argument("--shard-index", type=int, default=1,
                        help="分片序号（1 起，默认 1）")
    parser.add_argument("--shard-total", type=int, default=1,
                        help="分片总数（默认 1 = 跑全部模块）")
    parser.add_argument("--shard-level", choices=("test", "module"), default="test",
                        help="分片粒度：test=用例级轮转（默认），module=按模块轮转")
    args = parser.parse_args(argv)
    if args.shard_total < 1 or not 1 <= args.shard_index <= args.shard_total:
        parser.error("--shard-index 必须在 1..--shard-total 之间")
    rc = preflight()
    if rc or args.preflight_only:
        return rc
    all_names = modules()
    if args.shard_total == 1:
        return run(all_names)
    if args.shard_level == "module":
        names = select_shard(all_names, args.shard_index, args.shard_total)
        print(f"分片 {args.shard_index}/{args.shard_total}（模块级）: {len(names)} 个模块")
        return run(names)
    return run_test_shard(all_names, args.shard_index, args.shard_total)


if __name__ == "__main__":
    sys.exit(main())
