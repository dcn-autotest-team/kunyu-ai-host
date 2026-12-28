# 鲲语文档导航

> 最后核对 2026-12-25；线上状态以 150 `main` 实际提交为准。文档盘点与缺口分析见[文档梳理审计](../deploy/docs/DOC-AUDIT-20261225.md)。

## 按任务找入口

| 我现在要做什么 | 先读什么 | 能据此确认什么 |
|---|---|---|
| 演示或彩排 | [舞台大屏验收清单](../deploy/docs/STAGE-DEMO-ACCEPTANCE-20261209.md) | **待验证**：用演示电脑、投影和现场音响跑开场、混排、打断和恢复；开始前记下实际提交。 |
| 跑完整会议主线 | [五步流程与交接键](MEETING-MAINLINE.md) → [编排节目单](../web/kickoff.html) → [编辑议程](../web/meeting-agenda.html) → [接管播控](../web/console.html) → [开会大屏](../web/index.html) → [纪要](../web/minutes.html) | **步骤可见**：kickoff / 议程 / 纪要顶部流程条标出当前位置和下一步（编导台 `console-next` 与开会大屏 `index` 自 2026-12-11 起不挂）；①② 只编辑/交接，不接管播控；流程条只读状态。开会的听会/答疑控制仍在 [会议主持](../web/host.html)。 |
| 排节目单或练播控 | [议程彩排台](../web/kickoff.html)与[彩排说明](KICKOFF-REHEARSAL.md) → [编导台](../web/console.html)「用样例练一次」 | **隔离**：彩排台不连会场、不写正式导播台；演练只在本页模拟，真实 PANIC 仍可用。现场投影音响仍须按验收清单实测。 |
| 改编导台、大屏或舞台 | [舞台/编导台踩坑](../deploy/docs/PITFALLS.md) · [只读镜像基线 20261225](../deploy/docs/CONSOLE-MIRROR-BASELINE-20261225.md) · [20261224](../deploy/docs/CONSOLE-MIRROR-BASELINE-20261224.md) · [会议主线](MEETING-MAINLINE.md) | **现行行为**：大屏全幅、只读镜像预览与会议起止闭环以 12-24/25 记录和同提交代码为准；旧设计记录只查来由。 |
| 排查语音 / 播报性能 | [TTS 端到端性能 20261223](../deploy/docs/TTS-PERF-20261223.md) · [TTS 双保险 20261213](../deploy/docs/TTS-GUARD-20261213.md) · [句尾判定部署](../deploy/docs/TURN-ENDPOINT-DEPLOY.md) · [声音设计](../deploy/docs/VOICE-DESIGN.md) | **按报告范围读**：性能数字只对报告标注的提交、设备与样本成立；不跨版本外推。 |
| 查 150 运维记录 | [备份调度](../deploy/docs/OPS-BACKUP-SCHEDULE-20261214.md) · [重启闸门](../deploy/docs/OPS-RESTART-GATE-20261214.md) · [引擎托管](../deploy/docs/OPS-ENGINE-SUPERVISION-20261214.md) · [存储](../deploy/docs/OPS-STORAGE-20261214.md) · [磁盘归档](../deploy/docs/OPS-DISK-20261215.md) · [预检 KB](../deploy/docs/OPS-PREFLIGHT-KB-20261214.md) · [271 安装](../deploy/docs/OPS-INSTALL-271-20261214.md) | **运维记录**：多为一次性改造/备料文档；是否已执行、当前水位与授权以目标实例为准。 |
| 查公网入口或存储根 | [自环探活 RUNBOOK](../deploy/docs/RUNBOOK-SELF-LOOP.md) · [存储根](../deploy/docs/STORAGE-ROOTS.md) · [TURN 端点](../deploy/docs/TURN-ENDPOINT-DEPLOY.md) | 入口探针与存储路径的现行约定；历史隧道方案只读。 |
| 检查性能回归 | [门禁准则](../deploy/docs/BASELINE-POLICY.md) → [T16 / 30fps 批准记录](../deploy/docs/BASELINE-CHANGE-20261208-RENDER-30FPS.md) | **现行**：确定比较基线与隔离测试；[12 月 8 日发布前记录](../deploy/docs/RELEASE-PREP-20261208.md)只证明当次样本。 |
| 接手现有 150 环境 | [项目交接](../AGENTS.md)与 [ASR 主用 / 回退说明](../deploy/docs/ASR-QWEN3-20261206.md) | 先确认目标实例、提交、运行配置和会议状态。不把历史端口、音色或回滚命令直接套用到现网。 |
| 处理历史重复会议行（#408 第二批） | [合并迁移方案与副本演练](../deploy/docs/OPS-408-PHASE2-20261216.md) | **只演练**：496 组同秒重复的分组键、逐表 SQL、回滚模板与演练数字；生产未执行，需单独授权。 |
| 安装新机 | [宿主机部署手册](../deploy/docs/AI-DEPLOY-PLAYBOOK-20261208.md)；离线包或 Compose 预演看[部署包手册](../deploy/docs/AGENT-DEPLOY.md) | 两份文档面向不同部署方式，不是连续操作步骤。新机仍须独立验收。 |
| 找代码或核对入口 | [模块地图](MODULE-MAP.md) → [舞台大屏](../web/index.html) / [编导台](../web/console.html) | 模块地图用于定位；页面行为以相同提交的实现与回归测试为准。 |

## 专题索引（按主题查）

### 会议主线、纪要与分享

- [会议主线](MEETING-MAINLINE.md) · [开场彩排](KICKOFF-REHEARSAL.md) · [会议控制链路基线](MEETING-CONTROL-PERF-20261211.md)
- [会议时间口径](MEETING-TIMEBASE.md) · [会议归档包 #340](MEETING-ARCHIVE-340.md) · [历史列表读侧去重 #408](HISTORY-DEDUPE.md)
- [纪要语言](MINUTES-LANG.md) · [公开纪要语言](PUBLIC-MINUTES-LANG.md) · [纪要目录查询](MINUTES-LIST-QUERY.md) · [双语字幕](BILINGUAL-CAPTIONS.md) · [分享链接管理 #323](share-registry-323.md)

### 主持大脑、知识库与语音识别

- [知识库方案（完整）](知识库功能方案-会议助手.md) · [轻量版](知识库功能方案-会议助手-轻量版.md) · [会议记忆 #332](KB-MEETING-MEMORY.md) · [拒答台账 #344](KB-OPEN-QUESTIONS.md)
- [术语表 / 热词 #324](VOCAB-HOTWORDS.md) · [ASR 热词模式 #417](ASR-HOTWORDS-MODE-417.md) · [本机 WAV 试跑分节](WAV-REHEARSAL-SPEAKERS.md)
- [端到端验证记录 20261214](端到端验证记录-20261214.md) · [语音响应慢定量归因 20261214](语音响应慢-定量归因-20261214.md) · [ASR 长稳准确率](../deploy/docs/ASR-ACCURACY-LONGRUN.md) · [LLM 调参](../deploy/docs/LLM-TUNING-20261205.md)

### 语音合成、数字人与界面

- [声音设计、字幕配音与章节朗读](../deploy/docs/VOICE-DESIGN.md) · [TTS 端到端性能 20261223](../deploy/docs/TTS-PERF-20261223.md) · [TTS 双保险](../deploy/docs/TTS-GUARD-20261213.md) · [音色缓存矩阵](../deploy/docs/VOICE-CACHE-MATRIX-20261209.md) · [音色 A/B 刷新 API](TTS-AB-REFRESH-API.md)
- [固定缓存预热](FIXED-CACHE-PREWARM.md) · [小泰固定缓存重建](FIXED-CACHE-XIAOTAI-REBUILD.md) · [首页语音对话](home-voice-chat.md) · [首页语音播放门控](HOME-VOICE-SELF-INTERRUPT.md) · [首页入口 Referer](HOME-ENTRY-REFERRER.md)
- [舞台 WS 来源判据](STAGE-WS-ORIGIN.md) · [舞台验收 v2](../deploy/docs/STAGE-ACCEPTANCE-V2.md) · [舞台播报闪烁 P0 20261224](../deploy/docs/STAGE-AUDIO-ONLY-FLICKER-20261224.md) · [数字人模板](../deploy/docs/DIGITAL-HUMAN-TEMPLATES-20261207.md)
- [产品走查任务单 20261212](KUNYU-UX-BACKLOG-20261212.md) · [设计与验收约定](KUNYU-DESIGN-ACCEPTANCE.md) · [架构评审 20261212](KUNYU-ARCHITECTURE-REVIEW-20261212.md) · [虚拟摄像头指南](virtualcam_guide.md)

### 接口与模块参考

- [业务 API](api.md) · [Admin API](admin_api.md) · [Avatar API](avatar_api.md) · [编导台文稿导入排障](../deploy/docs/DECK-IMPORT.md) · [模块地图](MODULE-MAP.md) · [排障记录规范](AGENT-TROUBLESHOOTING.md)

### 性能与部署治理

- [门禁准则](../deploy/docs/BASELINE-POLICY.md) · [优化决策矩阵](../deploy/docs/OPTIMIZATION-DECISIONS-20261205.md) · [优化待办 20261208](../deploy/docs/OPTIMIZATION-BACKLOG-20261208.md) · [性能根因 20261206](../deploy/docs/PERF-ROOTCAUSE-20261206.md)
- [performance/gates 说明](performance/gates/README.md) · [20261211 采样说明](performance/20261211/README.md)
- [一键部署包契约](../deploy/docs/AGENT-DEPLOY.md) · [新机部署手册](../deploy/docs/AI-DEPLOY-PLAYBOOK-20261208.md) · [便携包](../deploy/docs/PORTABLE-BUNDLE.md) · [模型镜像清单](../deploy/docs/MODEL-IMAGE-MANIFEST.md) · [容量规划](../deploy/docs/CAPACITY-PLAN.md) · [麦克风检查](../deploy/docs/OP-MIC-CHECK.md)

## 历史只读：查来由，不照抄上线

- **历史只读**：[150 运维 Runbook](../deploy/docs/RUNBOOK.md)保留旧拓扑、故障和回滚记录；不是今天的生产操作单。
- **历史只读**：[v0.2.0 播放性能版](../deploy/docs/RELEASE-0.2.0-PLAYBACK-20261206.md)及[12 月 6 日 25fps 基线](../tests/baseline/20261206_m01)保留，用于解释旧数字和明确回滚时的比较。仓库的[页面版本](../web/VERSION)不等于某台机器的部署版本。
- **已取代（限 12 月 5 日待办）**：[当天总账](../deploy/docs/TODO-MASTER-20261205.md)合并了 [TODO](../deploy/docs/TODO-20261205.md) 和[收口清单](../deploy/docs/TODO-CLOSEOUT-20261205.md)。三份都保留在原路径，查来源时再读，不把旧待办当成今天的工作清单。
- **历史只读（12-04 调研与交接）**：[150 昇腾部署交接](交接文档-150昇腾部署.md) · [1228 启动会交接](交接文档-鲲语-1228启动会.md) · [线下会议 910B 决策与验收](线下会议主持-910B技术决策与验收.md) · [环境规划 4 卡](环境规划-4卡910B4-20261204.md) · [渲染服务上 150 调研](渲染服务上150调研-20261204.md) · [开源会议助手调研](开源AI会议助手调研-可落地实现.md) · [字幕改造风险评估](字幕改造风险评估-20261204.md) · [播报结束检测基线](播报结束检测基线-20261204.md) · [部署演练与迁移](服务器部署演练与迁移方案-20261204.md) · [模型部署架构](模型部署架构与现状-20261204.md)
- **历史只读（旧设计/演示稿）**：[编导台 UI 20261207](../deploy/docs/CONSOLE-UI-20261207.md) · [编导台重设计 20261207](../deploy/docs/CONSOLE-REDESIGN-20261207.md) · [编导台 S1 20261208](../deploy/docs/CONSOLE-S1-20261208.md) · [视觉方向](../deploy/docs/CONSOLE-VISUAL-DIRECTION-20261207.md) · [演示稿目录](../deploy/docs/presentation-20261205/README.md) · [旧交接 HANDOFF-20261205](../deploy/docs/HANDOFF-20261205.md)
- **待验证**：历史缓存命中的 p50、单次 miss 或隔离回环不是首声 P99；投影音响链路的口型同步也不能从这些数字推出。没有本次实测记录就不写“已通过”。

**遇到冲突时：**版本看提交，行为看同提交的代码和测试，门槛看已批准的基线变更，线上状态看目标实例。文档引用现场结果时，注明提交、设备、测试路径和时间；保留旧报告，不回写历史数字。

**新增文档时：**放进 `docs/` 或 `deploy/docs/` 后，同步在本页对应主题下加一行；临时性证据不要新增正文，链接到 `tests/baseline/gates/` 或对应专项报告即可。

