# HOST-SPEECH-GRACE gate HOST-SPEECH-GRACE-20261229

- status: **PASS**（0 FAIL；验收清单 15 转写 / 11 主持动作已逐项核对）
- created: 2026-12-29T09:02:00+00:00
- baseline: `tests/baseline/20261208_t16_30fps`
- code baseline version: `af2a4ae2bb8aefd45b568f307334e4b02b642792`
- change: `host/brain.py` 增加播报自然结束后 2.0s 宽限（`SPEECH_END_GRACE_SECONDS`），
  `on_final` 对刚结束播报后到达的 ASR final 仍按 `yield` / `interrupt` 处理；
  `tests/test_host_floor.py` 新增 4 个回归用例。

## 背景（复现）

PR #998 评审时，主线与候选的 E2E-A/E2E-B 固定回放都只记录 9/11 个主持动作，
缺少 `yield`（让话）与 `interrupt`（打断）；主线干净对照同样 9/11。原始产物见
`tests/baseline/gates/MIRROR-ONLY-20261229.GATE.md`。

复现定位：
- 两处插话“我补充一个风险。”“停一下，我先说个事。”的 ASR final 分别在播报结束
  约 0.72s / 0.60s 后到达；
- `host/brain.py` 的 `on_final` 只看 `was_speaking`，此时 `_speaking` 已为 False，
  因而跳过 yield 分支且 stop 命令不调用 `interrupt()`。

## 修复后五道门（`bash scripts/ci.sh gates`，总耗时 573s，全部 PASS）

| gate | artifact | status | key result |
|---|---|---|---|
| dry-run | `ci` 日志 (`DRY RUN: OK`) | PASS | imports/config/baseline 自检 34 PASS |
| unit-only | `CI-20261229-085200-10773.GATE.md/.json` | PASS | 46 modules PASS |
| components(asr,tts,llm,render) | `CI-20261229-085308-29683.GATE.md/.json` | PASS | ASR PASS；TTS WARN（5 PASS/1 WARN/0 FAIL，时长差异在 WARN 区间）；LLM PASS；render PASS |
| E2E-A（隔离全缓存 0.5/0.5） | `E2E-A-20261229-085501.GATE.md/.json` | PASS | 15 转写 / **11 动作**（含 yield、interrupt）；1665 帧；0 ERROR；CER 0.0000；final→audio p50 0.1180s；opening 0.2030s |
| E2E-B（缓存 miss 3.2/0.5） | `E2E-B-20261229-085817.GATE.md/.json` | PASS | 15 转写 / **11 动作**（含 yield、interrupt）；1665 帧；0 ERROR；CER 0.0000；final→audio p50 0.0940s；live miss 2.9300s（≤3.2）；opening 0.2010s |

E2E-A / E2E-B 的 `host_actions` 实测种类顺序：
`['opening', 'answer', 'yield', 'prompt', 'advance', 'time_check', 'answer', 'advance', 'answer', 'interrupt', 'closing']`。

## 定向验证

- `venv/bin/python -m unittest tests.test_host_floor tests.test_host_advance_closing tests.test_host_interrupt_preempt tests.test_host_takeover_fence tests.test_host_closing_claim`：41 tests OK（含新增的 4 个宽限/超时/打断回归）。
- `venv/bin/python scripts/rules_gate.py`：`FAILED: none`。

## 证据位置

- Gate JSON: `tests/baseline/gates/CI-20261229-085200-10773.json`
- Gate JSON: `tests/baseline/gates/CI-20261229-085308-29683.json`
- Gate JSON: `tests/baseline/gates/E2E-A-20261229-085501.json`
- Gate JSON: `tests/baseline/gates/E2E-B-20261229-085817.json`
- Media artifacts: `meeting_host/gates/`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
