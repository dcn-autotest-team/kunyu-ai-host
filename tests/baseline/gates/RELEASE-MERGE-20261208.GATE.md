# Gate — 2026-12-08 合入核查（节目设置 / 屏幕资料 DSK / chat 朗读预算）

- Status: **PASS**（五道门在干净空载窗口全绿；tts 为 WARN）
- 生成时间：2026-12-08 13:36 UTC
- 基线：`tests/baseline/20261208_t16_30fps`（T16 `tpl_meeting_room_man`，30fps）
- 树：`HEAD=4eb3d3e`（`git status` 仅 `tests/tools/perf_e2e_20261206/browser_connect_bench.py` 仍为另一写入者在改）
- 生产形象：已由 `/api/avatar/activate` 恢复为 T16（备份
  `/root/kunyu-backups/avatar-switch-20261208-130726`；render 380 帧 / 30fps；
  `kunyu-app` 于 13:16:02 重启并加载本提交）。
- 注意：`VERSION` 仍为 `80487f9`（本次未执行 `sync-150.sh`），因此门禁产物里的
  baseline version 字段显示该旧值，不代表被测代码。

## Scope（本次合入）

| Commit | 内容 |
|---|---|
| `ef51439` | 补交 `host/last_chat.py`（`llm.py` 自 8ccf378 起已 import，HEAD 之前缺文件） |
| `a6a2d46` | `/api/programme` 节目音色 + 舞台/主持/管理页不再自己存音色 |
| `852107b` | ShowState 广播图形层（DSK）+ 舞台资料层只认 graphic.program；删舞台形象/音色选择 |
| `33fb541` | chat 朗读预算 2000 字 / TTS 片段 90 字 + `/api/host/last-chat` + 文档 |
| `f5c6bea`、`4eb3d3e`（并发写入者） | 长句 render lead 单元化；慢 TTS 预缓冲与双时钟 shift（同一棵被测树） |
| `1e72c84`（并发写入者） | bench 报告文档（不影响运行时） |

源码 sha256（前 16 位，供产物对账）：

| 文件 | sha256 |
|---|---|
| `host/last_chat.py` | `0dfe2c97967a6530` |
| `server/programme_state.py` | `bccd1811f5be9876` |
| `server/programme_routes.py` | `95e73f1f77be311f` |
| `server/show_state.py` | `f192d3c57441e730` |
| `server/show_routes.py` | `a56a9bee79d0502c` |
| `server/rtc_manager.py` | `1975b69f3523e8c5` |
| `llm.py` | `d3ec81db8876eb98` |
| `tts/omnitts.py` | `17d98aba6f208952` |
| `tts/base_tts.py` | `9abc074e6b2099db` |
| `avatars/remote_m150_avatar.py` | `ad657febe1ae436f` |
| `avatars/audio_first.py` | `d0f2e6701f94e072` |
| `web/index.html` / `console.html` / `host.html` / `manage.html` | `9560a54a` / `7b0d14b4` / `5a5c1363` / `ac6d7058` |
| `web/assets/console.js` / `show-agent.js` / `stage-sidebar.js` | `4635fc8f` / `6b5b7f63` / `99a76ba7` |

## 五道门

| # | Gate | Run / artifact | Status |
|---|---|---|---|
| 1 | `--dry-run --baseline tests/baseline/20261208_t16_30fps` | 2026-12-08 13:18 输出 `DRY RUN: OK (imports/config/baseline valid, self-check PASS)` | PASS |
| 2 | `--unit-only` | `UNIT-FINAL-20261208`（31 modules） | PASS |
| 3 | `--components asr,tts,llm,render` | `COMPONENTS-FINAL2-20261208`（asr/llm/render PASS；tts **WARN**，0 FAIL） | PASS |
| 4 | E2E-A 全缓存（隔离 8016–8020，`--mode hit`，target 0.5/0.5） | `E2E-A-MERGE-20261208`（10 PASS / 0 FAIL / 1 SKIP） | PASS |
| 5 | E2E-B 缓存 miss（隔离，`--mode miss`，target 3.2/0.5） | `E2E-B-MERGE-20261208`（11 PASS / 0 FAIL / 0 SKIP） | PASS |

### 关键实测

| 指标 | 实测 | 阈值 |
|---|---|---|
| `tts.first_audio_p50` | 1.1034s | ≤ 1.2505s |
| `tts.prebuffer_p50` | 2.0363s | ≤ 2.2212s |
| `tts.supply_ratio_p50` | 1.1760 | ≥ 0.80 |
| `tts.max_chunk_gap_p90` | 1.6542s | ≤ 2.0734s |
| E2E-A `final_to_audio_p50` / `opening_audio` | 0.2130s / 0.3160s | ≤ 0.5 / 0.5 |
| E2E-B `live_final_to_audio`（指定 KB 答案 live miss）/ `opening_audio` | 2.3230s / 0.3150s | ≤ 3.2 / 0.5 |
| E2E `errors` / `runner_stop` / `asr_cer` | 0 / 0 / 0.0000 | 0 / 0 / ≤0.0468 |

E2E-A 的 1 个 SKIP 是 `live miss final_to_audio`（全缓存命中，无 live miss，符合预期）。
并发写入者独立跑的 `E2E-B-20261208-AVFIX2` 同样 PASS（live miss **2.843s**），可交叉验证。

## 非绿运行记录（环境争用，必须留档）

同一棵最终树在 TTS 服务被争用时出现过两次 FAIL，均为当时的 `supply_ratio`
低于基线，不是报告挑选：

| Run | supply_ratio | 结果 |
|---|---|---|
| `COMPONENTS-FINAL-20261208`（13:19–13:22） | **0.7640** | FAIL：first_audio 2.1522 / prebuffer 3.3526 / supply 0.7640 / gap 3.4130 |
| `20261208_132447`（并发会话，13:24–13:31） | **0.9930** | FAIL：`max_chunk_gap_p90` 4.2588（first_audio/prebuffer 仍 PASS） |
| `TTS-RECHECK-20261208`（13:23） | 1.2060 | PASS（first_audio 1.1145 / prebuffer 2.0028） |

结论：13:19–13:31 期间两个会话在同一 8002/18830 上并行跑门禁/E2E，TTS 供给掉到
0.76–0.99x；`4eb3d3e` 的 adaptive prebuffer 在供给 <0.9x 时按设计多等（最多 +8s），
会把这种掉速放大成 first-audio/gap 超预算。空载窗口（`COMPONENTS-FINAL2`，13:32）
全部回到基线附近。**建议**：并发会话不得同时跑门禁；若 adaptive reserve 保留，
需要单独说明“慢供给时首声可超 1.25s”的产品取舍，并按 §8 走 BASELINE-CHANGE。

## Known test gaps（沿用门禁产物）

- `tests.test_host_resilience`：1 error（测试桩 `fail_after_open` 缺少 `capture` 参数）。
- `tests.test_rtc_lifecycle`：150 venv 内 aioice/aiortc teardown 报 `NoneType.call_exception_handler`，6 errors。
- `tests.test_tts_edge_loop`：可选依赖 `edge_tts` 未安装。
- `tests.test_audio_capture`：无声卡环境（150 headless）。

## Evidence

- Gate JSON / 报告：`tests/baseline/gates/{UNIT-FINAL,COMPONENTS-FINAL2,E2E-A-MERGE,E2E-B-MERGE}-20261208.{json,GATE.md}`
- 非绿留档：`COMPONENTS-FINAL-20261208`、`TTS-RECHECK-20261208`、`20261208_132447`
- 媒体：`meeting_host/gates/{COMPONENTS-FINAL2,E2E-A-MERGE,E2E-B-MERGE}-20261208/`
- 形象切换备份：`/root/kunyu-backups/avatar-switch-20261208-130726/`

## 仍未完成（不计入本次五道门）

1. `git push backup main` 与 `sync-150.sh` 尚未执行（VERSION 仍 `80487f9`）。
2. `.env.example` 仍缺 150 实际在用的 48 个键（30fps / `REMOTE_RENDER_AUDIO_FIRST_VIDEO=delay` /
   `KUNYU_TTS_WARMUP=0` / render 队列 / `KUNYU_AV_TRACE` 等）。
3. `docs/MODULE-MAP.md` 未收录 `programme_*`、`host/last_chat`、graphic DSK；
   `deploy/docs/DIGITAL-HUMAN-TEMPLATES-20261207.md` 仍写着舞台页有形象/音色下拉。
4. `tests/tools/perf_e2e_20261206/browser_connect_bench.py` 为并发写入者未提交的工具改动。
5. `meeting_host/show/programme.json` 当前 `voice=zh_f5_basic`（运行时数据，未随仓库同步）。
