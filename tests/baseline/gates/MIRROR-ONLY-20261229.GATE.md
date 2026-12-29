# MIRROR-ONLY gate MIRROR-ONLY-20261229

- status: **PASS**（自动五道门 0 FAIL；验收清单的 11 动作缺口已由后续提交补齐，见下文）
- created: 2026-12-29（补录；原提交正文引用的本地文件未入库）
- baseline: `tests/baseline/20261208_t16_30fps`
- base commit: `b4f0b6456f89372b126ce51ff16296859c7a2768`（tree `30b7ff08d7c6d434f30dd3b8bbba62cf852b05a7`）
- candidate tree: `8324e648d4a78358baa551d4135e77bd1e541a19`（PR #998 / `2c4fd07`）
- patch sha256: `cc84d04ea162577ffe669097755259deb2bb560a88c22d986785345a6b498746`

## 补录说明

PR #998 提交 `2c4fd07` 的正文引用 `tests/baseline/gates/MIRROR-ONLY-20261229.GATE.md`
作为本地验收记录，但该文件未随分支提交。本文件根据仍留存的真实运行产物补录，
未重算或改写任何测量值：

- 候选五道门：`/tmp/kunyu-mirror-b4f0-ao4pcQ7B/out/compare-v3b/`
- 主线对照回放：`/tmp/kunyu-control-b4f0-EiAsbXVz/out/compare-v3b/`
- 隔离候选产物：`/tmp/kunyu-mirror-b4f0-ao4pcQ7B/comparison/v3b/app/meeting_host/gates/`

## PR #998 评审时五道门（候选 tree 8324e648）

| gate | artifact | status | key result |
|---|---|---|---|
| dry-run | `ci.log`（`DRY RUN: OK`） | PASS | imports/config/baseline 自检 34 PASS |
| unit-only | `CI-20261229-071011-570.GATE.md/.json` | PASS | 46 modules PASS |
| components(asr,tts,llm,render) | `CI-20261229-071119-6365.GATE.md/.json` | PASS | ASR PASS（5/0/0/0）；TTS WARN（5/1/0/0，时长偏差 14.49%）；LLM PASS（11/0/0/0）；render PASS（12/0/0/0） |
| E2E-A（隔离全缓存 0.5/0.5） | `E2E-A-20261229-071318.GATE.md/.json` | PASS | 10 PASS / 1 SKIP；15 转写；1665 帧；CER 0.0000；final→audio p50 0.118s；opening 0.213s；0 ERROR |
| E2E-B（缓存 miss 3.2/0.5） | `E2E-B-20261229-071644.GATE.md/.json` | PASS | 11 PASS / 0 SKIP；15 转写；1665 帧；CER 0.0000；final→audio p50 0.119s；live miss 2.980s（≤3.2）；opening 0.221s |

主线干净基线对照：`E2E-A-20261229-072221.GATE.md/.json`（base tree `30b7ff08`）
PASS，15 转写，final→audio p50 0.138s，opening 0.217s。

## 评审时的验收缺口（已修复）

`deploy/docs/BASELINE-POLICY.md` 的验收清单要求每场 **15 条转写 / 11 个主持动作**。
评审当时候选与主线对照均只记录 **9 个动作**：

`['opening', 'answer', 'prompt', 'advance', 'time_check', 'answer', 'advance', 'answer', 'closing']`

缺少 `yield`（让话）与 `interrupt`（打断）。`scripts/optimization_gate.py` 只断言
转写数 ≥13 与 `opening/answer/advance/closing` 四类必需动作，因此自动门仍报 PASS。

根因：固定回放里两处插话的 ASR final 均晚于上一句播报结束约 0.6–0.7s，
`host/brain.py` 的 `was_speaking` 已为 False，导致 `yield` / `interrupt` 分支被跳过。

修复：后续提交在 `host/brain.py` 增加播报自然结束后的 2s 宽限
（`SPEECH_END_GRACE_SECONDS`），并补单测；复验五道门见
`tests/baseline/gates/HOST-SPEECH-GRACE-20261229.GATE.md`。复验回放达到
**15 转写 / 11 动作**（含 `yield` 与 `interrupt`），五道门 0 FAIL。
