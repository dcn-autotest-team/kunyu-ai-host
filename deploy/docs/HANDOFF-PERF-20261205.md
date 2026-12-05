# 性能优化交接 / 未闭环风险（2026-12-05）

> 与 `HANDOFF-20261205.md`（ASR/部署交接）并列：本文件只记录**性能基线、优化直测、未完成 TODO、踩坑**。
> 强制准则：`deploy/docs/BASELINE-POLICY.md`；决策矩阵：`deploy/docs/OPTIMIZATION-DECISIONS-20261205.md`。

## 1. 当前生产（演示冻结，不要动）

- 8010 active，Qwen3-TTS `zh_female_ref1` + MuseTalk a36；`REMOTE_RENDER_CONTINUITY=0`。
- `.env`：`HOST_TURN_GAP=0.2`、`HOST_SETTLE_SECONDS=0.5`、`HOST_POLL_INTERVAL=0.2`、`HOST_END_CONFIRM_POLLS=1`、`HOST_FIXED_CACHE=1`、`HOST_FIXED_CACHE_DIR=/root/kunyu-app/meeting_host/cache`、`REMOTE_RENDER_AUDIO_FIRST=1`。
- 缓存 14 clips（3 项基线议程模板 + 5 FAQ + 精确 KB 回答，chars=10，句号前有空格）。
- 8002/18010/18800/18830 未重启/未改配置。
- 另一会话仍反复拉起 **8015** 测试 app；演示前关掉，只留 8010。

## 2. 最终实测（产品 E2E，166s，3 项议程，隔离 8016）

| 指标 | 基线 full_clean | 当前 opt_cache | 倍数 |
|---|---:|---:|---:|
| opening | 4.511s | **0.142s** | 31.8x |
| final→audio p50 | 5.314s | **0.220s** | 24.2x |
| final→audio p90 | 5.481s | **0.320s** | 17.1x |
| 缓存 | 0/9 | **9/9** | — |
| 转写/动作 | 15/11 | 15/11 | — |
| ASR CER | 3.68% | 3.68% | — |

证据：`tests/baseline/20261204_opt_cache/`；音频 `meeting_host/baseline/20261204_opt_cache/`。
边界：固定议程/预建缓存；换议程首次 miss 回 2.8–3.5s；自由问答 2.8–3.5s；未缓存句 audio-first 视频滞后约 0.85s。

## 3. 关键直测（禁止再用“预计”）

### LLM 生产 TP2（`optimization/llm_direct_ab/`）
- 4096+MTP7 vs 旧 flags：minutes total **−9.2/−17.7/−21.1%** (c1/c4/c8)、wall **+10.1/+24.8/+27.4%**；short Q&A **+9.2/+6.9%**（回退）；ctx4000 +3~7.5%；质量 30/30；MTP5 4.62/72.5% vs MTP7 5.48/64.0%。
- **不整体重启 18010**；只做纪要长批/副本。重启前隔离 `/root/llm35b-cache`（候选污染过，恢复崩过一次）；恢复 `bash optimization/llm_direct_ab/restart_llm.sh prod`。

### TTS streaming code2wav（`optimization/tts_direct_e2e/`）
- 组件：TTFB **0.754 vs 0.910**；to-1.0 1.335 vs 1.392；to-2.5 **3.778 vs 3.426（差）**；total 4.889 vs 4.742（差）；supply 1.0585 vs 1.064；gap 1.842 vs 1.539（差）；CER 1.20%/3.65 vs 1.19/3.50；c4 TTFB 1.218 vs 9.339。
- E2E：opening **2.859 vs 4.511（−1.652）**；say→audio **2.778 vs 4.163（−1.385）**；final→audio **3.001 vs 5.314**（其中 −1.0 来自 TURN_GAP；TTS 归属 **−1.385**）；CER 相同；15/11；一次 LLM 瞬断 fallback。
- **不切生产；60min pilot 后再 opt-in。**

### Matcha 音色 A/B（`optimization/voice_ab/`）
- speed 0.9：TTFB 0.077/0.092、供给 26x、时长 0.972x、加权 CER 0.0108；20 文本 mean 0.0169/p90 0.0556。
- 门禁 FAIL：`vc_semantic_cer 0.0357`（“依次”→“一次”）+ signoff 缺失；其余时长/供给/TTFB/gap/削波全过；一致性 0.857。
- E2E：9/9 缓存 0.200/0.255/0.565；8/9 动态 1.854 vs Qwen 2.815。
- 唯一客观修复：模板 `依次→按顺序` + 重建 A/B/缓存 + 用户 signoff；signoff 只豁免音色，不豁免 CER。**不切。**

### 其他
- TTS vLLM flags：无收益；供给地板 1.071；ACL graph 坏 EOS（4 字生成 199.85s）。
- ASR 自适应端点：0.683→0.452s（1.5x），CER 3.68%，提前动作 0/14；opt-in，14 段过拟合/1.15s outlier/CPU 争用。
- 渲染：W2L96 9x 但嘴部绿/糊 FAIL；W2L256 PASS、606ms vs 861ms（2.3x）、首帧 27.5ms；内部可选，商业需许可。
- 编译/OM：MuseTalk 1.00–1.04x（≈0）；ASR OM 无收益；LLM 0.6B 质量崩；CosyVoice3 不过；Qwen3-TTS-0.6B 同速。
- 门禁：15 模块/156 单测；voice-change 27 测试；修复多类 fail-open。

## 4. 未完成/有风险 TODO（按优先级）

1. **回灌 150 工作树到本地仓库并 commit/push**（最高）：否则下次 sync 覆盖 `host/brain.py`、`host/runner.py`、`app.py`、`server/routes.py`、`avatars/remote_m150_avatar.py`、缓存/audio-first 模块、ASR overlap 修复。清单：`optimization/integration/PORT-TO-REPO.md`；演示前不要 sync。
2. **演示前关 8015**，只留 8010；不重启 8002/18010/8010、不开第二页面/回归。
3. **Matcha**：用户试听 `optimization/voice_ab/LISTEN.md`；接受则模板 `依次→按顺序`、重建 A/B/缓存、签 `voice_ab_signoff.json`、跑 `--tts-profile matcha_zh_baker` + 8/9 E2E。
4. **TTS streaming code2wav**：60min 长稳 + to-2.5/total/gap 回归评估后再 opt-in；服务端/客户端/渲染首片补丁必须可回滚。
5. **LLM 纪要副本**：仅 minutes 长批用 4096+MTP7；重启前清 npugraph cache；短问答不要切。
6. **prefix caching 关闭 A/B**：长上下文 TTFT −32%，KB 共享前缀风险未测；单独 AB。
7. **ASR 自适应端点**：T=150 多会议集 + partial-lag watchdog；默认 off；演示前不动 ASR/切句。
8. **门禁默认值/自动化**：gate 组件基线仍 full_clean；E2E 目标需显式 0.5/3.2；后续把 opt_cache 设默认，自动化 E2E-B（隔离 8016 + cache miss）。
9. **长稳/真实输入**：60min、Windows 真实麦克风/系统音频、多人抢话、换议程 miss 路径未测。
10. **并发写者**：`remote_m150_avatar.py` 含另一会话 `REMOTE_RENDER_CONTINUITY`（已 =0）；回灌/合并保留并对齐，不覆盖他人未提交改动。

## 5. 踩坑（必须记住）

- HTTPS 回环必须 `https://`+`verify=False`；明文打到 TLS 端口 Empty reply → `sessionid not found`。
- 手动 app 必须 `TORCH_DEVICE_BACKEND_AUTOLOAD=0`，否则 libhccl.so 失败。
- 缓存 key 精确文本：中文句号前空格也算；差一个空格就 miss。
- 所有 app 实例共享 `livetalking.log`；8012/8015 会议会污染解析（假 6.06s）。E2E 必须隔离 8016+独立日志或只留一个 app。
- 单会话闸门：不要双标签。
- TTS supply 地板 1.071；预缓冲降到 0.5/1.0 欠载 67%；code2wav 首块 0.41–0.46s 根因 51 帧参考音频整窗重解码。
- LLM TP1→TP2 不可推算；直测 short Q&A 反而 +7~9%。
- npugraph cache 污染会让恢复崩；先隔离。
- Matcha “依次”只能靠模板改写；“signoff 不豁免 CER”。
- W2L96 绿/糊嘴；W2L256 软；许可证仅内部/非商用。
- ASR 真实会议 CER 高（SenseVoice 24.12%、Qwen3 19.49、主持链路 32%/26%）；18s 硬切 overlap 修复只在 150 工作树；演示前不切 Qwen。
- 门禁 fail-open 已修；改阈值必须 `BASELINE-CHANGE-<date>.md` + 批准。
- 演示冻结：不 sync、不重启生产、不开第二页面；快照 `/root/kunyu-backups/kunyu-demo-snapshot-20261204-1612.tar.gz`。

## 6. 回滚/命令

```bash
# 缓存版回滚
cp -p /root/kunyu-app-hotfix-20261205/.env.before-activation /root/kunyu-app/.env
systemctl restart kunyu-app

# 只关缓存/音频先行
# .env: HOST_FIXED_CACHE=0 或 REMOTE_RENDER_AUDIO_FIRST=0，重启

# LLM 候选恢复
bash /root/kunyu-app/optimization/llm_direct_ab/restart_llm.sh prod

# 门禁（演示前只 dry-run/unit）
venv/bin/python scripts/optimization_gate.py --dry-run
venv/bin/python scripts/optimization_gate.py --unit-only
```

## 7. 证据索引

- `tests/baseline/20261204_full_clean/`、`tests/baseline/20261204_opt_cache/`
- `optimization/llm_direct_ab/`、`optimization/tts_direct_e2e/`、`optimization/voice_ab/`
- `optimization/{render,render_radical,asr,asr_radical,asr_endpoint,llm,llm_profile,llm_sweep,tts,tts_radical,tts_sweep,tts_code2wav,tts_pipeline,tts_fast,model_compile}/`
- `deploy/docs/{BASELINE-POLICY.md,OPTIMIZATION-DECISIONS-20261205.md,HANDOFF-20261205.md,HANDOFF-PERF-20261205.md}`
- `optimization/integration/PORT-TO-REPO.md`
