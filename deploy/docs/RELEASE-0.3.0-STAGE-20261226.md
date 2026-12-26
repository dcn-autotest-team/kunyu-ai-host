# 鲲语 AI 会议主持 — v0.3.0 阶段性版本（2026-12-26）

> 状态：**v0.3.0 阶段性发布（Stage Release）**；上一版本 `v0.2.0`（2026-12-06）。
> 代码坐标：`8177fba` 起（release commit 见 `git log`，annotated tag `v0.3.0`）。
> 基线：`tests/baseline/20261208_t16_30fps`（T16 / 30fps）。
> 范围：2026-12-06 `v0.2.0` 之后至 2026-12-25 的主线迭代（1260 个提交，含 PR 合并）。
> 本版为阶段里程碑：先固化代码坐标与版本号，不重启正在运行的 8010 服务、不改生产配置。

## 1. 本版主要变化

### 1.1 品牌与产品界面

- 主持人与产品口径统一为「小泰 / T·AI·小泰」，全站页面去掉旧品牌「鲲语」字样（编导台、大屏、主持页、纪要、管理页、历史、模板、彩排及英文入口/event_host 工具页），旧唤醒词仍保留兼容。
- 默认编导台（`console-next.html`）按 v6「纸面演播室」重构：极简磨砂视觉、单一主操作、左侧环节列表 + 内容/台词双栏，低频运维收进侧栏「运维与预检」（系统诊断、事件日志、上线预检）。
- 编导台合并彩排与播控，支持节目单编排、会议议程运行单、台词 AI 改写（8 种风格）、打断输入、下一步确认、会中状态同步与只读大屏实况预览。
- 资料与文档改为独立库：上传/管理/查看/编辑/删除，支持资料页极速上屏、续页、接管、快捷键与文档置顶。
- 大屏/舞台页沉浸式深色全幅布局：全幅直播品牌信息条（品牌 / 日期时间 / 退出大屏）、飞书式贴底字幕、茶歇倒计时、待机封面与观众页；首页开始会议流程与会后纪要页补齐。
- 首页语音对话、问答、知识库问答与会议历史/纪要入口收敛；系统诊断页对齐原型布局与显存卡片。
- 线上语音提醒弹窗、长按静音、安全静音、屏幕资料侧栏与收尾清场等现场播控体验补齐。

### 1.2 主持与播报链路

- ASR：默认 Qwen3-ASR，不可达自动切 SenseVoice / SenseTime / 本地 funasr；18s 硬切重叠去重；新增 Smart Turn v3.2 句尾判断（默认开启）与同音唤醒词覆盖。
- TTS：双渲染实例 + 细切分分句并行；固定台词缓存预热、分级预生成与 ETA；首声前慢供给自动走本地 ZipVoice 同声线兜底；长句未命中缓存支持实时流式边播边生成。
- 播报与画面解耦：数字人不在画面时走 `stage-audio` 独立音轨；连接中换主持音色只重绑媒体会话（`avatar_reconnect`）；说出/打断兼容降级接口。
- 音画同步：T16 / 30fps 基线下 audio-first、`REMOTE_RENDER_AUDIO_FIRST_VIDEO=delay` 与 `av_sync_gate.py` 硬判；`omni_tts_prebuffer_sec=1.92`。
- 低带宽兜底：帧源 + `/api/show/audio` WS 音频、低带宽开场门禁与帧时间戳统计。

### 1.3 控制面与可靠性

- 会议主线统一为 `kickoff → meeting-agenda → minutes`；Show Control 租约/接管/幂等/审计与单会话闸门；多观众 `MediaRelay` 订阅与 `promote`。
- 双屏联动：独立后台大屏直连开会、`stage.connected` 门禁、后台大屏低带宽态不再静默失败；大屏实况预览改为状态驱动只读投影；重连恢复声音。
- 运维自动化：`kunyu-git-sync` 自动拉取部署与回滚、发布代理、重启门禁、并行会话收口看板、产品/体验常驻巡检与每日汇总；logrotate/journald 收尾。

## 2. 验证证据

### 2.1 阶段内已留存的完整门禁（2026-12-24/25）

| 检查 | 结果 | 证据 |
|---|---|---|
| components + unit（ASR/TTS/LLM/render） | **PASS**（34 checks / 46 unit modules） | `tests/baseline/gates/CI-20261224-123415-3435.GATE.md` |
| E2E-A 全缓存（0.5 / 0.5） | **PASS**（11 checks） | `tests/baseline/gates/E2E-A-20261224-123719.GATE.md` |
| E2E-B 缓存 miss（3.2 / 0.5） | **PASS**（11 checks） | `tests/baseline/gates/E2E-B-20261224-124035.GATE.md` |
| 验收单元集（46 modules） | **PASS** | `tests/baseline/gates/FINAL-ACC-UNIT-20261224.GATE.md` |
| 编导台实况预览（functional / perf） | **PASS** | `tests/baseline/gates/TEST-FUNCTIONAL-20261225.GATE.md`、`MIRROR-STATE-FUNCTIONAL-20261225.GATE.md` |

### 2.2 本阶段 tag 前补跑（2026-12-26）

| 检查 | 结果 | 证据 |
|---|---|---|
| 静态规则门 `scripts/rules_gate.py` | **PASS** | 本次发布记录 |
| unit-only 门禁（唯一基线 `20261208_t16_30fps`） | **PASS** | `tests/baseline/gates/RELEASE-0.3.0-UNIT-20261226.GATE.md` |
| 版本一致性（`web/VERSION` / 根 `VERSION`） | **PASS** | `tests.test_settings_features.SettingsStaticTest` |

## 3. 已知限制与未闭环

- 本阶段发布是**代码里程碑 tag**：当前 150 的 8010 有会议在运行（`running=true`），未执行重启/全量 `release_verify`；上线前仍按 §8 在空闲环境补跑五道门与 E2E-A/B 最新结果。
- 最近一次 `AVSYNC-LEAD08-20261224-061724` 诊断为 **1 PASS / 9 FAIL**（隔离实例未连上舞台会话），不作为通过证据；现场演示前需复测音画同步。
- 未闭环项见 `test-artifacts/e2e/IMPOSSABLE-20261211.md`、`IMPOSSABLE-20261224.md`、`IMPOSSABLE-20261224-776.md`（含 T16 基线/渲染资源与部分现场验收项）。
- 真实 Windows 物理麦克风链路、60 分钟长会与 24h 渲染 RSS 仍需在操作员机器/现场按 `deploy/docs/OP-MIC-CHECK.md` 验收。

## 4. 发布坐标与回滚

- 发布 tag：`v0.3.0`（annotated）
- 代码提交：`8177fba` + 本次 `chore(release): v0.3.0` 提交
- 版本号：`web/VERSION`、部署本地 `VERSION` 均为 `v0.3.0`
- 回滚代码：`git checkout v0.2.0`（或 `git revert` 对应提交）；数据（纪要/KB/admin.db/缓存）不随代码回滚，需单独恢复
- 生产配置保持当前 `.env` / `config.yaml` 不变（T16 / 30fps 基线）
