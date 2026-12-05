# 后台监控 P1 / 追踪 / 探针 — 门禁状态（2026-12-05）

> 状态：**代码完成，未上线**。`kunyu-app.service` 未重启，新后端路由/采样器尚未生效。
> 本文不是 PASS 结论，只是 P0 的证据与剩余门禁清单。

## 本次范围

| 项 | 内容 |
|---|---|
| P1 历史 | `meeting_host/metrics.db`，每分钟采样；`GET /api/admin/metrics/history` |
| P1 SLI | `utils/trace.py` 记录 ASR final→TTS 首声→渲染首帧→浏览器首音频；按 turn 汇总 p50/p90 |
| 追踪 | 每条主持词 `trace_id` 贯穿 `/human`→TTS→render→WebRTC；JSONL 落 `meeting_host/traces/` |
| 探针 | 后台 `ProbeManager` 每 15 秒探活，失败计数/最近成功；`/api/admin/health/live`、`/ready` |
| UI | 资源趋势 sparkline、最近会议 SLI 表、当前会议 SLI 卡片 |

## 受管文件

- `host/brain.py`：开始/结束会议、on_final、speak、say worker 的阶段事件
- `tts/omnitts.py`：首声事件
- `avatars/remote_m150_avatar.py`：audio-first 首帧事件
- `server/host_routes.py`、`server/routes.py`：透传 trace_id/turn_id（仅观测字段）
- `server/webrtc.py`：浏览器首音频事件 + 240 帧窗口的出帧 p99
- 新增 `utils/trace.py`、`server/metrics_store.py`、`server/probe_manager.py`
- 新增测试 `tests/test_trace_metrics.py`

## 已执行

```bash
venv/bin/python scripts/optimization_gate.py --dry-run --timestamp 20261205_monitor_p1
venv/bin/python scripts/optimization_gate.py --unit-only --timestamp 20261205_monitor_p1_final
venv/bin/python -m unittest tests.test_trace_metrics tests.test_admin_metrics ...
```

- dry-run：`DRY RUN: OK`（未落 artifact）
- unit-only：**PASS**，15 个 curated 模块
  - `tests/baseline/gates/20261205_monitor_p1_final.GATE.md`
  - `tests/baseline/gates/20261205_monitor_p1_final.json`
- 本地相关单测 84 项通过（brain/TTS/floor/KB/monitor）
- 前端：历史趋势/SLI 用 mock API 通过 Playwright 渲染；当前会议 SLI 用合成 payload 验证

## 多 agent 测试结果（2026-12-05）

### 已通过

- 后端单测：84 项 PASS（含 trace/store/probe/fixed cache/brain/TTS）。
- 旁路回归：117 项，116 OK + 1 类级 SKIP（`test_turn_detector.SmartTurnModelTest` 缺 onnxruntime；门控 5 项 PASS）。
- 临时 aiohttp 集成：18/18 PASS（history 200、live 200、ready/full 语义、路由不被静态目录吞、trace 4 线程并发）。
- 前端 mock 回归：KPI/链路/趋势/SLI/播放-only/404 兼容/webrtc-stats 上报/host 窄屏均 PASS；唯一发现是 `host.html` 390px 顶部操作区横向溢出 87px，已加 `flex-wrap` 修复并复测 0 溢出。
- 8016 隔离实例：`/api/admin/metrics/history` 有采样、`health/live|ready` 正常、页面趋势/SLI 正常。

### 失败 / 阻塞（未掩盖）

1. **components gate：用 qwen4 新基线 PASS**
   - 初始跑默认 `20261204_full_clean` 时 LLM FAIL（旧基线仍是 qwen35b 阈值）。
   - 按用户决定使用 `tests/baseline/20261205_qwen4_full_clean` 重跑：
     - unit PASS
     - ASR PASS
     - TTS WARN（时长 +10.46%，在 15% 软阈值内，允许）
     - LLM PASS
     - render PASS
   - artifact：`tests/baseline/gates/20261205_multiagent_components_qwen4.*`
   - 基线变更说明：`deploy/docs/BASELINE-CHANGE-20261205.md`（另一路 agent 已记录，用户决定 qwen4 正式上线）。

2. **E2E-A（隔离 8016，audio-first=1/continuity=0）：官方 gate FAIL**
   - `e2e.errors` PASS（隔离日志后 0 ERROR）；frames/feed/transcript/actions/CER 全 PASS。
   - `final_to_audio_p50=5.589s`（目标 0.5）、`opening_audio=None`。
   - **根因是 gate 指标口径**：`host_speech.final_to_audio_s` 用 `[RemoteM150] chunk` 渲染日志计算，缓存命中句没有 render 日志，被排除；只有 live TTS 那句进入统计。
   - 同一次会议的 `utils.trace` 证据：`opening_first_audio=37.7ms`、7 个 turn 的 `ASR final→webrtc_audio_start p50=228.9ms`（与已接受 opt_cache 0.142/0.220s 一致）。说明监控 SLI 正常，官方 gate 未覆盖缓存路径。
   - artifact：`tests/baseline/gates/20261205_multiagent_e2e_a_clean.*`；trace `meeting_host/gates/...` / `/tmp/kunyu-staging/traces/`。

3. **E2E-B（隔离 8016，cache-miss 副本）：官方 gate FAIL，同一口径问题**
   - frames/feed/transcript/actions/CER/errors 全 PASS。
   - `final_to_audio_p50=None`、`opening_audio=None`：缓存命中句没有 `[RemoteM150] chunk` 日志，gate 统计为空。
   - 同一次会议 trace：`opening=35.7ms`、7 个 turn 的 `ASR final→webrtc_audio_start p50=227.6ms`（max 432ms）。
   - artifact：`tests/baseline/gates/20261205_multiagent_e2e_b.*`。

4. **生产 8010**：另一路 agent 于 03:59 重启，已加载 P1 路由（`history/live/ready` 实测 200）。生产已完成一场 E2E 并写入 `meeting_sli`：`opening=33.6ms`、`turn_p50=227.4ms`、`transcript=12`、`error_count=0`。但**未加载本轮 trace/store 硬化修复与 `tts_posted` 顺序修复**；最终上线仍需一次协调重启。

## 风险与回滚

- 观测代码全部包在 `try/except`；trace 写盘满队列直接丢弃，不阻塞 TTS/渲染。
- trace 每 run 2000 事件、最多 8 run；JSONL 默认保留 200 文件/7 天；SQLite 30 天/500 会议。
- 出帧 p99 只在 `stats()` 读取时计算（240 帧），不逐帧落盘。
- 回滚：还原上述受管文件；删除新增模块；`meeting_host/metrics.db`、`meeting_host/traces/` 可直接删除（不影响会议数据）。
- 重启后若 `/api/admin/metrics/history` 为空：等 1 个采样周期（默认 60s）。

## 上线前必须

- 用户确认可重启窗口；
- E2E-B 已补跑（官方 gate 因缓存指标口径 FAIL，trace SLI PASS）；
- 官方 gate 的缓存路径指标口径需团队决策（用 trace `webrtc_audio_start` 还是补 render 日志/调整 baseline），不能私下改阈值；
- 证据落 `tests/baseline/gates/`，再回填源码仓并 `sync-150.sh`。
