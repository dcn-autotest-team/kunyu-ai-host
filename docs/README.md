# 鲲语文档导航

| 我现在要做什么 | 先读什么 | 能据此确认什么 |
|---|---|---|
| 演示或彩排 | [舞台大屏验收清单](../deploy/docs/STAGE-DEMO-ACCEPTANCE-20261209.md) | **待验证**：用演示电脑、投影和现场音响跑开场、混排、打断和恢复；开始前记下实际提交。 |
| 跑完整会议主线 | [五步流程与交接键](MEETING-MAINLINE.md) → [编排节目单](../web/kickoff.html) → [议程彩排](../web/meeting-agenda.html) → [接管播控](../web/console.html) → [开会大屏](../web/index.html) → [纪要](../web/minutes.html) | **步骤可见**：kickoff / 议程 / 纪要顶部流程条标出当前位置和下一步（编导台 `console-next` 与开会大屏 `index` 自 2026-12-11 起不挂）；① ② 仍是隔离彩排，流程条只读状态、不接管播控。开会的听会/答疑控制仍在 [会议主持](../web/host.html)。 |
| 排节目单或练播控 | [议程彩排台](../web/kickoff.html)与[彩排说明](KICKOFF-REHEARSAL.md) → [编导台](../web/console.html)「用样例练一次」 | **隔离**：彩排台不连会场、不写正式导播台；演练只在本页模拟，真实 PANIC 仍可用。现场投影音响仍须按验收清单实测。 |
| 检查性能回归 | [门禁准则](../deploy/docs/BASELINE-POLICY.md) → [T16 / 30fps 批准记录](../deploy/docs/BASELINE-CHANGE-20261208-RENDER-30FPS.md) | **现行**：确定比较基线与隔离测试；[12 月 8 日发布前记录](../deploy/docs/RELEASE-PREP-20261208.md)只证明当次样本。 |
| 接手现有 150 环境 | [项目交接](../AGENTS.md)与 [ASR 主用 / 回退说明](../deploy/docs/ASR-QWEN3-20261206.md) | 先确认目标实例、提交、运行配置和会议状态。不把历史端口、音色或回滚命令直接套用到现网。 |
| 安装新机 | [宿主机部署手册](../deploy/docs/AI-DEPLOY-PLAYBOOK-20261208.md)；离线包或 Compose 预演看[部署包手册](../deploy/docs/AGENT-DEPLOY.md) | 两份文档面向不同部署方式，不是连续操作步骤。新机仍须独立验收。 |
| 找代码或核对入口 | [模块地图](MODULE-MAP.md) → [舞台大屏](../web/index.html) / [编导台](../web/console.html) | 模块地图用于定位；页面行为以相同提交的实现与回归测试为准。 |

## 历史只读：查来由，不照抄上线

- **历史只读**：[150 运维 Runbook](../deploy/docs/RUNBOOK.md)保留旧拓扑、故障和回滚记录；不是今天的生产操作单。
- **历史只读**：[v0.2.0 播放性能版](../deploy/docs/RELEASE-0.2.0-PLAYBACK-20261206.md)及[12 月 6 日 25fps 基线](../tests/baseline/20261206_m01)保留，用于解释旧数字和明确回滚时的比较。仓库的[页面版本](../web/VERSION)不等于某台机器的部署版本。
- **已取代（限 12 月 5 日待办）**：[当天总账](../deploy/docs/TODO-MASTER-20261205.md)合并了 [TODO](../deploy/docs/TODO-20261205.md) 和[收口清单](../deploy/docs/TODO-CLOSEOUT-20261205.md)。三份都保留在原路径，查来源时再读，不把旧待办当成今天的工作清单。
- **待验证**：历史缓存命中的 p50、单次 miss 或隔离回环不是首声 P99；投影音响链路的口型同步也不能从这些数字推出。没有本次实测记录就不写“已通过”。

**遇到冲突时：**版本看提交，行为看同提交的代码和测试，门槛看已批准的基线变更，线上状态看目标实例。文档引用现场结果时，注明提交、设备、测试路径和时间；保留旧报告，不回写历史数字。
