# 商业化改造暂停记录（2026-12-05）

> 状态：**商业化暂缓，代码保留在独立分支，不合并、不同步、不部署。**
> 生产 `/root/kunyu-app`（8010）未改动；本文只记录已完成/未完成事项，便于以后恢复。

## 1. 决策

- 原方向：按商用产品经营，先单机私有化，再补安全/权限、交付运维、体验增长、多租户。
- 现决定：**商业化先记录，不继续投入**。已有代码/测试/补丁全部保留，不删除、不回滚。
- 生产 8010 继续按现状运行；本文不改变任何服务、配置或数据。

## 2. 已完成（产品分支）

分支：`product/v1-hardening`
工作树：`/root/kunyu-product`
当前提交：`5675455`（基于 main `0453e86`）

| 提交 | 内容 |
|---|---|
| `f26be38` | 合入体验候选：A/B 活动错场隔离、`/offer` 准入串行化、`host_only` 字幕、`split/clean` 舞台、新首页入口、`meeting_live`/`capture_active` 分离 |
| `2e77093` | 体验门禁 harness（fixtures/compat/target/evidence-unit）与 voice-picker mock |
| `d6685d7` | 产品硬化：形象 `available/status_note` 与 `/offer` 拒绝缺失形象；`GET /api/version` + 设置页版本/HEAD/不一致提示；纪要标题；TTS 语言/指令语义提示；管理后台 TTS 统计修正；gate 时区解析、全缓存 latency 回退、单测 `.env` 污染隔离 |
| `a800606` | UI/版本/形象测试改造为 hermetic mock，补 56 个定向测试覆盖 |
| `ff7a8e6` | **可选**访问控制：`KUNYU_ACCESS_KEY`、登录页/cookie、限流、JSONL 审计、默认关闭通配 CORS、响应安全头 |
| `5675455` | 会议标题输入 → `/api/host/start` → brain/纪要；无标题时按活动包/议程摘要回退 |

安全基线默认关闭；但 **CORS 默认关闭是行为变化**，如果以后合并，外部跨域集成需要显式配置 `KUNYU_CORS_ORIGINS`。

## 3. 已验证（隔离环境）

- 56 个定向测试 PASS（安全、标题、版本、头像、门禁、UI/设置）。
- 体验门禁 4 套 PASS：fixtures / compat 10 / target 14 / evidence-unit 14。
- 官方 gate `--unit-only` PASS（15 个 curated 模块）。
- 隔离 8018：`/api/version` 能显示 `版本不一致`；缺失目录的 `ghost` 形象 `available=false`，UI「使用」disabled。
- 隔离 8019：无 key 401；登录页 302；错误 key 401；正确 key/cookie/header 均 200；WS query key 可用；跨域无 `Access-Control-Allow-Origin`；审计日志不含密钥。
- 尚未跑：五道正式门禁（components/E2E-A/E2E-B）、全栈 Compose、60 分钟真实长稳、真实麦克风/系统音频。

## 4. 商业化路线（只记录，未开始）

1. **安全与角色**：admin/operator/viewer 角色；企业 OIDC/SAML 或反向代理认证；密钥轮换；审计查询页。
2. **多租户**：会议/KB/纪要/审计按租户隔离；配额与计费。
3. **交付运维**：构建时由 git HEAD 生成 VERSION；全栈 Compose 蓝绿；定时备份/恢复演练；Prometheus/告警。
4. **体验增长**：会议模板、纪要 PDF/Word、分享链接、企业品牌、日历/会议系统集成。
5. **质量**：ASR 准确率、TTS 语气/音色、口型/句间空档、纪要结论/待办质量。

## 5. 恢复方式

1. 将补丁/分支应用到 Windows 源码仓（或 150 产品工作树）：
   - `/root/kunyu-product-v1-hardening-20261205.patch`
   - `/root/kunyu-product-v1-hardening-20261205.bundle`
2. 按 AGENTS §8 跑五道门禁，产出 GATE.md。
3. 评审后再决定是否部署；生产 8010 当前未动。
4. 若只恢复“非商业化”部分，可 cherry-pick `f26be38..d6685d7`（体验候选 + 产品硬化），暂不引入 `ff7a8e6` 安全/CORS 行为变化。

## 6. 现场注意

- 生产 main 已有其他写者的提交（`0453e86` 等），产品分支已 rebase 并保留其 TTS/PCM/设置页改动。
- `VERSION` 仍是旧值 `620b943…`；`/api/version` 会如实显示不一致，但未自动修复。
- 生产工作树只剩既有文档/截图变更；产品分支干净，测试辅助符号链接已清理。
