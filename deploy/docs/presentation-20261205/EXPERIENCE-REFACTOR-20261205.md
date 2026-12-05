# 体验重构第一批：金标、候选与门禁（2026-12-05）

> 这是执行记录，不是上线公告。生产 `/root/kunyu-app` 未修改、未重启、未同步。

## 已完成

1. **隔离参考**：从 150 部署树复制 100 个代码/页面文件到 `reference/`，带 SHA-256 manifest；另建 `candidate/` 做改动。
2. **测评集**：37 条用例（api/browser/visual/live，compat/target），2 个合成活动包 `gold-event-a/b`，KB 夹具、金标字段。
3. **执行器**：`scripts/experience_gate.py`，支持 `fixtures / compat / target / evidence-unit / evidence`；报告写 `tests/baseline/experience-gates/`。
4. **候选修复**：
   - 活动归属：A 控制台不能读/推进/播报 B；错场状态只返回不可用快照；
   - 并发准入：`/offer` 检查/创建串行，旧版 peak=2，候选 peak=1；
   - 字幕：`host_only` 过滤会场 final/partial；切模式清残留；
   - 舞台：`stage_layout=split` 分屏、`stage_layout=clean` 纯净画面；默认不变；
   - 入口：默认首页任务入口，`mode=demo`/旧 `avatar` 直达展开试播；
   - 状态：`meeting_live`/`capture_active` 分开，仅播放显示“仅播放”并可恢复听会。

## 门禁结果（候选）

| 套件 | 结果 |
|---|---|
| fixtures 37 条 | PASS |
| compat（事件+浏览器） | 10/10 PASS |
| target（事件+浏览器+并发） | 14/14 PASS |
| evidence-unit（缓存/首声+逐帧 PCM） | 14/14 PASS |
| 旧事件路由/问答 | 66/66 PASS（静态页面路径补齐后） |
| 旧主持核心 | 31/31 PASS |

旧版对照：错场 5 项、并发 1 项、首页入口、`host_only`、split/clean、仅播放均按预期失败。已生成 1080p/4K 分屏金图。

## 8017/8018 真链路（2026-12-05）

- 候选树启动在独立 **8017**（全缓存）和 **8018**（8 条固定台词 + 1 条故意 miss），复用生产 TTS/渲染/ASR/LLM，未触碰 8010。
- **E2E-A PASS**：9/9 缓存、开场 **0.213s**、final→首声 p50 **0.269s**、15 转写/11 动作/1665 帧/0 ERROR。
- **E2E-B PASS（p50）**：8/9 命中 + 1 句 live，开场 **0.231s**、p50 **0.282s**；但单句 live 首声 **5.457s**，超出 3.2 目标，不能拿 p50 掩盖。
- **unit-only PASS**（15 模块）；缓存构建加了首尾静音裁剪，开场缓存前导静音从 0.479s 降到 0.02s。
- **MTP 扫描**：MTP1 短问答 0.213s、MTP2 0.217s、MTP3 0.263s；生产 18010 已切 **MTP2**，旧容器 `kunyu-qwen4-prod-mtp3-backup` 可回滚。
- **components（官方 qwen4 基线，MTP2 生产）PASS**：ASR PASS、TTS WARN（时长偏差）、LLM PASS、render PASS（`20261205_123752`）；MTP2 gate TTFT 0.2165s（MTP3 0.2703，−19.8%）。
- 官方 qwen4 基线已在 `/root/kunyu-app/tests/baseline/20261205_qwen4_full_clean` 落地；qwen4 长批 84→2 调用（42x）、忙时 30.7→5.2s 已生效。单请求 10x 做不到，详见 `QWEN4-10X-ASSESSMENT.md`。

## qwen4「10x」结论

- 单请求 10x **做不到**：qwen4-35b 单卡 TTFT p50 0.263–0.284s、tokens/s 63–71；旧 qwen3.5 是 0.166s/62.7。并发升高反而降到 21–45 tokens/s。
- 可做的是感知 10x：事件包 `qa.faq` 纳入预缓存，`template_prebuild --event-pack <pack> --faq-only --build`，命中约 0.2s，对比 live 5.4s 是 20x+。
- 若坚持字面 10x，需要换小模型/加卡；当前卡 4/5 没有可用余量。详见 `QWEN4-10X-ASSESSMENT.md`。

## 上游 qwen4 线索

- vllm-ascend #24691 是 Qwen4 部署教程（A3 推荐 TP2/block1024/MTP3/V2），#24749 警告 v0.32.0rc1 的 TP1 会崩；#23576/#23997/#24730 是未进当前镜像的 QSA/GBSA/INT8 KV 优化。
- 当前镜像 TP1 可用，不能盲目升级；MTP2 已在生产验证，gate `20261205_123752` PASS。

## 还没做

- Windows 源码仓不可达，候选补丁尚未合并/提交；`sync-150` 绝不能现在跑。
- B 的单句 live 5.457s 仍未解决；候选方向是预缓存常见 FAQ 或换更快 TTS profile，需另立基线。
- 真实 LED/投影/PA/麦克风/60 分钟长稳未测。
- 生产部署/重启未执行；需要在批准后单独确认。

## 产物

```text
/root/kunyu-experience-20261205.kq0xZL/       # 参考、候选、测试、报告
/root/kunyu-backups-20261205-experience-refactor.tar.gz
  sha256 1b177ff10ef9ad8ec2f0be7d8ccb8adbf19384a2e53d8b57b18f9e55e3415f2a
```

包内 `candidate-changes.patch`（8 文件，651 行）只以 150 快照为基线；合并 Windows 仓库时按同一锚点复核。
