# Gate — 纪要目录（MINUTES-LIST-20261210）

- 状态：**PASS**（五道门全部在最终代码上重跑；tts 为 WARN）。
- 日期：2026-12-10（150 本地，CST 20:00–21:05）
- 改动：`server/host_routes.py`（`/api/host/minutes/list` 只列真正有纪要的会议，补 `date/clock/duration_s/agenda`）、`host/minutes/store.py`（`list_meetings` 多取 `m.agenda_json`）、`web/minutes.html`（左侧纪要目录 + 右侧正文）、测试与索引。
- 基线：`tests/baseline/20261208_t16_30fps`（`ed8f24f`）

## 1. 改动为什么需要门禁

`/api/host/*` 与 `host/` 属 AGENTS §8 受管范围，虽只增加只读目录字段，仍按五道门执行。

## 2. 接受的五道门证据（最终代码）

| # | 门 | 命令 | 结果 | 证据 |
|---|---|---|---|---|
| 1 | 静态自检 | `--dry-run` | **OK**（34 PASS / 0 FAIL 自检） | 20:25 输出（最终代码） |
| 2 | 单测 | `--unit-only` | **PASS**（含新增 `tests.test_minutes_list_items`） | `20261210_202517.{json,GATE.md}` |
| 3 | 组件 | `--components asr,tts,llm,render` | **PASS**：asr / llm / render PASS，tts WARN（duration 抖动） | `20261210_210058.{json,GATE.md}` |
| 4 | E2E-A 全缓存 | `e2e_b_gate.py --mode hit`，targets 0.5/0.5 | **PASS** | `E2E-A-MINUTES-20261210C.{json,GATE.md}` |
| 5 | E2E-B 缓存 miss | `e2e_b_gate.py --mode miss`，targets 3.2/0.5 | **PASS** | `E2E-B-MINUTES-20261210B.{json,GATE.md}` |

关键实测：

- E2E-A（`E2E-A-MINUTES-20261210C`）：15 转写 / 4/4 必需动作 / 1665 帧 / 0 ERROR；final→audio p50 **0.461s**、opening **0.312s**；CER 0。
- E2E-B（`E2E-B-MINUTES-20261210B`）：15 转写 / 1665 帧；live miss **2.280s ≤ 3.2s**、final→audio p50 **0.537s**、opening **0.311s**。
- 组件（`20261210_210058`）：asr PASS / tts WARN / llm PASS / render PASS / 单测 PASS。

## 3. 测试

- `tests/test_minutes_list_items.py`（新增，8 例）：无纪要会议不返回、文件名去重、时长解析、议程解析、最新标记、过滤后仍保留 30 条。
- `tests/test_minutes_page_list.py`（新增，7 例，Playwright）：目录列出全部纪要、点击切换正文与 URL/原始链接、筛选与清空、深链选中、空库文案、390×844 无横向溢出。
- `tests/test_minutes_store_time.py`：新增 `list_meetings` 暴露 `agenda_json` 的断言。
- `tests/test_manage_pages.py`：管理页浏览器回归的接口桩补 `/api/host/minutes/list`、带 `?file=` 的纪要路由与 `/api/show/state`（会议主线横幅会轮询它）。
- `tests/test_close_meeting_order.py`：单测原本会把申请书写的纪要落到生产 `meeting_host/minutes`（`host.brain.MINUTES_DIR` 在 import 时固化），这次一并隔离到临时目录，避免门禁跑一次就在纪要目录里多出几场测试会议。

## 4. 环境偏差（必须如实记录）

- 门禁开跑时生产形象是 `tpl_warm_studio_woman`（编导台 20:00 切换，`/root/kunyu-backups/avatar-switch-20261210-115947/`），不是基线记录的 T16。该形象同为 380 帧 / 30fps，缓存为 `zh_meet_m01` / 30fps（13 条）；本组指标按此口径采集。
- 首轮 E2E-A（`E2E-A-MINUTES-20261210`，20:06）失败：`final_to_audio p50 0.545s > 0.5s`；同条件重跑 **PASS**，最终代码上再跑 `...C` 为 **0.461s**。失败的运行保留，未删除。
- `host/minutes/store.py` 的 `agenda_json` 列是在首轮 E2E 之后补的；§2 的组件与 E2E 都是补列之后在最终代码上重跑的。

## 5. 环境占用记录（不作为通过依据）

20:26–20:57 期间，另一工作流在 150 上并行跑编导台回归（`tests.test_console_rehearsal`、Playwright）并持有一场 `mode=loopback` 的生产会议，导致组件门多次波动：

| 运行 | 结果 | 原因 |
|---|---|---|
| `20261210_202615` | tts FAIL（first_audio 1.73s / prebuffer 2.98s / gap 3.21s） | 并发 TTS 争用 |
| `20261210_203006` | tts FAIL（first_audio 1.59s / prebuffer 3.17s / gap 3.40s） | 同上 |
| `20261210_203410` | 仅 `tts.duration` FAIL（17.4%） | 已知 duration 抖动（AGENTS §3 记录过首跑 17.4% FAIL、重跑 PASS） |
| `20261210_203657` | render FAIL（“a meeting is running”） | 现场会议占用生产 |
| `20261210_204706` | asr / tts（WARN）/ llm **PASS**，仅 `render.run` FAIL | 同上 |
| `20261210_205748` | asr / llm / render / 单测 PASS，仅 `tts.max_chunk_gap_p90 2.82s` FAIL | 停会瞬间仍有 37 个并发回归进程，TTS gap 抖动 |

20:57 按操作员指令停掉那场 loopback 会议后，`20261210_210058` 组件门 **PASS**、`E2E-A-...C` / `E2E-B-...B` **PASS**，即 §2 的证据。上述波动运行只作现场记录，不用来更新基线，也不替换 §2。

## 6. 回滚

- 代码：`git revert <commit>`；页面与接口没有数据迁移，回滚后无需重建缓存。
- 页面：`web/minutes.html` 回滚即恢复单文档阅读视图；`/api/host/minutes/list` 的旧字段仍在，旧页面继续可用。
