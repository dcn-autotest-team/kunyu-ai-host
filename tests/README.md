# tests/ 分层与运行方式

> 最后整理：2026-12-10。目标：谁能进 CI、谁只能手工跑、谁已删除，一眼看清。

## 1. 三层

| 层 | 命令 | 内容 | 耗时 |
|---|---|---|---|
| GitHub 静态门 | `.github/workflows/ci.yml` / `bash scripts/ci.sh static` | `compileall` + 静态规则门（`scripts/rules_gate.py`）+ 免服务模块（`scripts/ci_static_modules.txt`）+ node 套件（`scripts/ci_node_suites.txt`） | **~5s**（实测：113 单测 + 62 node 断言） |
| 150 快测 | `bash scripts/ci.sh fast` | static + 门禁 `--dry-run` + `--unit-only` + `agent_text_gate --refs-only` | **~1min**（实测 58s；unit 门 40 模块/393 tests） |
| 150 全量 | `bash scripts/ci.sh full` | 五道门 + 全量 `unittest discover` + `agent_text_gate` 全量（需空闲环境） | **~15–20min**（components 2.6min、E2E-A 3.2min、E2E-B ~3.2min 为历史实测；全量单测 1098 用例 4.3min 实测，现约 1636 用例估 5–8min；tts 抖动重跑会到 30min+） |

`ci.sh` 每次都会打印每段的累计耗时和总耗时。

单模块调试：`venv/bin/python -m unittest tests.test_<area> -v`。

## 2. 文件类型

- **`test_*.py`（187 个）**：`unittest` 收集；其中约 57 个用 Playwright（无 Playwright/Chromium 时整类 skip，属正常）。
- **`tests/kb/`、`tests/optimization/`**：带 `__init__.py`，会被 discover 递归收集。
- **node 套件（6 个 `.cjs/.js`）**：`node --test`，纯标准库；Python 包装器负责接进 discover。
- **手动验收脚本**：`verify_console_next_stage_output.py`、`verify_deck_import_browser.py`、`verify_director_safety_navigation.py`、`speech_corpus.py`、`console_rehearsal_fixture.py` —— 不进 CI，需要人看画面时手工跑。
- `tests/tools/`：门禁与审计工具（`av_sync_gate.py`、`e2e_b_gate.py`、`show_control_gate.py`、`stage_acceptance_gate` 的 fixture 等），非测试用例。

## 3. 免服务模块（可进 GitHub CI）

登记在 `scripts/ci_static_modules.txt`。准入条件：只用标准库、不连任何在线服务、不开浏览器。
`tests/test_rules_gate.py` 校验清单本身（条目存在、只 import 标准库/aiohttp/本仓），
`scripts/rules_gate.py` 则校验 AGENTS.md 里可代码化的配置/基线/鉴权/入口规则。
新增条目**必须先在裸 venv 验过**：

```bash
python3 -m venv /tmp/cienv && /tmp/cienv/bin/pip install aiohttp
/tmp/cienv/bin/python -m unittest <module>
```

## 4. 2026-12-10 的清理记录

删除（有证据）：
- `tests/caption_acceptance.py` —— 写死 `D:/agent/livetalking-demo/...`（Windows 退役工作区），Linux 上不可运行。
- `tests/tools/check_host_baseline.py`、`tests/tools/serve_host_baseline.py` —— 依赖 Microsoft Edge + 旧 LiveTalking 环境 + 固定 8011，源仓库已退役。

修正（不是删除）：
- `test_stage_sidebar_static.py::test_console_graphic_source_is_wired` 改为断言 `console-legacy.html`（`console.html` 自 2026-12-10 起是跳转页）。该用例此前长期 FAIL 且不在快测集合里，无人发现。
- `verify_https_stage_recovery.py` → `test_https_stage_recovery.py`（12 个真实用例此前因文件名收不到，现 12/12 进 discover）。
- `stage_open_deadline.cjs` / `stage_edge_replay.cjs` 夹具补 `window.addEventListener`、`document.querySelectorAll/querySelector/documentElement`、`setBigscreenStandby`；`display_set` 用例按现行产品契约（显式开屏即使未连上也要拉起大屏层）重写。
- 快测集合新增：`test_stage_sidebar_static`、`test_record_endpoint`、`test_agent_text_refs`、`test_release_agent`、`test_stage_acceptance_gate`。

保留（看似旧、实际仍守回滚面）：
- 约 18 个只压 `console-legacy.html` / `console-rehearsal.html` 的用例。旧编导台是文档写明的回滚入口，删掉等于回滚无回归。

## 5. 已知缺口（别当绿）

- `test_turn_detector.py`：模型 `models/smart-turn-v3.2-cpu.onnx` 不提交、`tests/fixtures/meeting_main.wav`/`meeting_real_short.wav` 未生成 → 整类 skip（`tests/fixtures/make_meeting_audio.py` 可生成）。
- `tests/tools/playback_audit_20261206/` 与 `playback_deep_20261206/`：写死 8010/8002/18800/18830/18010 且无不可达跳过，只能在 150 生产跑；历史报告仍引用它们。
- `tests/baseline/20261206_m01/` 等旧基线目录是历史证据，含退役音色（f03/ref1/test_low），不要按“退役”删除。
