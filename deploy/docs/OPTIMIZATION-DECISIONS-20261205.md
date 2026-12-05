# 鲲语优化决策记录（2026-12-05，供最终上线统一判断）

> 本文只记录**已验证的数据、可上线项、风险、回滚**。演示前不执行任何生产切换/重启；最终上线时按本文的“决策矩阵”统一勾选。
> 基线证据：`tests/baseline/20261204_full_clean/`；优化证据：`tests/baseline/20261204_opt_cache/`；各实验：`optimization/`。

## 1. 当前生产（已部署，内部演示版）

- 8010 active，Qwen3-TTS `zh_female_ref1` + MuseTalk；`REMOTE_RENDER_CONTINUITY=0`。
- `.env`（150 部署专属，sync 不覆盖）：
  `HOST_TURN_GAP=0.2`、`HOST_SETTLE_SECONDS=0.5`、`HOST_POLL_INTERVAL=0.2`、`HOST_END_CONFIRM_POLLS=1`、
  `HOST_FIXED_CACHE=1`、`HOST_FIXED_CACHE_DIR=/root/kunyu-app/meeting_host/cache`、
  `HOST_FIXED_CACHE_KINDS=opening,closing,advance,time_check,prompt,answer`、
  `REMOTE_RENDER_AUDIO_FIRST=1`、`REMOTE_RENDER_CONTINUITY=0`。
- 缓存：`meeting_host/cache` 14 clips / 4.346 MB（3 项基线议程：opening/advance×2/time_check/prompt/answer×3/closing + 5 FAQ + 精确 KB 回答）。
- 最终隔离 E2E（8016 独立进程/独立日志，同一代码/flags）：
  **9/9 缓存命中**、opening **0.142s**、final→audio **p50 0.220s / p90 0.320s**、15 转写/11 动作、CER 0.0368、1665 帧、0 ERROR、`render_audio_only=false`。
  基线：opening 4.511s、final→audio 5.314/5.481s。倍数：**31.8x / 24.2x / 17.1x**。

### 边界（必须写进上线说明）

- **固定议程/预建缓存**：换议程后 opening/advance/prompt/agenda answer 首次 miss，走现场 TTS+渲染（约 2.8–3.5s），命中后写入缓存。
- **自由问答/未缓存 KB 回答**：仍走现场 Qwen TTS，约 2.8–3.5s（1.5–1.9x）；TTS 硬墙未破。
- **audio-first**：未缓存句音频先出，视频约滞后 0.85s；缓存句无此问题。最终 9/9 轮全部缓存，未触发该路径。
- ASR 真实会议准确率与长稳：见 `deploy/docs/ASR-ACCURACY-LONGRUN.md`。SenseVoice 真实片段平均 CER 24.12%、Qwen3-8001 19.49%、主持链路无插话约 32%；`MAX_SPEECH_FRAMES=180`（18s）会丢边界字。**演示前不要切 Qwen/不要改切句**。

## 2. 已验证的候选优化（按“上线前是否执行”分类）

| 候选 | 实测收益 | 质量/风险 | 前置条件 | 结论 |
|---|---|---|---|---|
| **模板缓存 + Phase1a + audio-first** | p50 24.2x / p90 17.1x / 开场 31.8x | 质量零变化；固定议程；audio-first 未缓存句视频滞后 0.85s | 已部署 | **保留** |
| **LLM `max-num-batched-tokens=4096 + MTP=7`** | **生产 TP2 直测**：minutes total −9.2%/−17.7%/−21.1% (c1/c4/c8)，wall +10.1%/+24.8%/+27.4%；但 short Q&A total **+9.2%/+6.9%** (c4/c8)，ctx4000 +3~7.5%；MTP7 接受 5.48/64.0% vs MTP5 4.62/72.5% | 质量 30/30；需重启 18010；npugraph cache 会污染，重启前必须隔离/清空 `/root/llm35b-cache` | 仅用于 minutes 长批/纪要副本，不是整体提速 | **不整体重启；保留现 flags** |
## 2.2 TTS streaming code2wav 直测（2026-12-05，NPU7/18817，8016 隔离 E2E）

- 组件（20 文本，iccf8，c1）：TTFB **0.754s vs 0.910s**；to-1.0 **1.335 vs 1.392**；to-2.5 **3.778 vs 3.426**（差）；total **4.889 vs 4.742**（差）；supply **1.0585 vs 1.064**；max gap **1.842 vs 1.539**（差）；CER 1.20%/p90 3.65 vs 1.19/3.50；duration 0.975；c4 TTFB 1.218 vs 9.339、supply 0.698 vs 0.359。
- E2E（8016，P0.5/F1.92/C2.0，无缓存）：opening **2.859 vs 4.511（−1.652）**；say→audio **2.778 vs 4.163（−1.385）**；final→audio **3.001 vs 5.314（−2.313，其中 −1.0 是 TURN_GAP 0.2）**；CER 0.0368 相同；15 转写/11 动作；播放静音 22s/max3 vs 48s/max5；一次 LLM 瞬断导致一条 fallback。
- 结论：真实首声提升 ~1.4–1.6x，质量非劣；**不是 supply 突破**，to-2.5/total/gap 略差；先 60min pilot，不切生产。

## 2.1 LLM 生产 TP2 直测（2026-12-05，已恢复旧 flags）

- 位置：`optimization/llm_direct_ab/REPORT.md`；18010/8010/8002/18800/18830 未重启（仅 18010 为测试重启并已恢复）。
- 控制对比（旧 flags 新进程 vs 候选新进程，同 bench）：minutes JSON total **−9.2%/−17.7%/−21.1%** (c1/c4/c8)、wall **+10.1%/+24.8%/+27.4%**；short host answer total **+9.2%/+6.9%** (c4/c8)，ctx4000 **+3.0~7.5%**；质量 30/30。
- MTP5 接受 4.62/72.5%，MTP7 5.48/64.0%；收益集中在长批 minutes，交互短问答回退。
- 结论：**不整体重启 18010**；候选只适合纪要专用副本/长批场景。回滚：`bash optimization/llm_direct_ab/restart_llm.sh prod`；任何候选重启前先隔离 `/root/llm35b-cache`。

| **关 prefix caching** | 长上下文 TTFT 0.427→0.289（−32%）；命中省 0.25s，但冷 miss +0.14s；生产命中率 p50 2% | KB 共享前缀风险未测 | 单独重启/AB | **待 AB，不并入上一条** |
| **Matcha 换音色（speed 0.9）** | TTFB 0.077/0.092s、供给 26x；缓存 9/9 E2E 0.255/0.565；未缓存动态 1.854 vs Qwen 2.815（−0.96s） | **门禁 FAIL**：`vc_semantic_cer 0.0357`（“依次”→“一次”）；20 文本 mean 0.0169/p90 0.0556；音色不同；signoff 缺失 | 模板 `依次→按顺序` + 重新生成 A/B + 用户试听 signoff；生产补 `.env`/config/缓存 | **不切换**，除非用户接受音色并修 CER |
| **streaming code2wav + P0.5 + 渲染对齐** | **直测 E2E**：opening 2.859s（baseline 4.511，−1.652）；say→audio 2.778（baseline 4.163，−1.385）；final→audio 3.001（baseline 5.314；其中 −1.0 来自 TURN_GAP 0.2，TTS-attributable −1.385）；组件 TTFB 0.754 vs 0.910；to-2.5/total/gap 略差；supply 1.058 vs 1.064；CER 1.20%/p90 3.65 vs 1.19/3.50 | 真实首声 win，但非供给突破；需 patch TTS 服务端 + 客户端/渲染首片；60min 长稳未测 | 60min pilot 后再 opt-in | **不切生产；pilot 候选** |
| **TTS vLLM 参数** | 无；供给地板 80/74.7=1.071；ACL graph 坏 EOS | 无需重启 | — | **不做** |
| **ASR 自适应端点** | fixed 600ms 0.683s → 0.452s（1.5x）；CER 3.68%；提前动作 0/14 | 14 段过拟合、1.15s outlier、CPU 争用；opt-in | 多会议集验证 + watchdog | **Phase 2，不默认开** |
| **Wav2Lip256 渲染** | full MP4 606ms vs MuseTalk 861ms（~2.3x）；首帧 27.5ms；质量 PASS | 嘴型表达弱于 MuseTalk；Wav2Lip 许可证仅内部/非商用 | 内部演示可选 | **可选，不默认** |
| **Wav2Lip96** | 9x 渲染 | 嘴部绿/糊伪影，质量 FAIL | — | **否决** |
| **Qwen3-TTS-0.6B** | 与 1.7B 同速 | 短句停顿不稳 | — | **否决** |
| **CosyVoice3-0.5B** | 供给 3x、整句 2.5s | TTFB 1.99s、时长 +40–60%、短句 CER 0.37–0.41 | — | **否决** |
| **Matcha/Melo/Kokoro/ZipVoice** | Matcha 最快但换音色；ZipVoice 同音色 3x/TTFB 0.79、动态约 1.3–1.7s；Melo 不可懂；Kokoro fail | ZipVoice CER p90 8.4%、时长 +8%、音色 0.73 | — | ZipVoice 仅 pilot |
| **LLM Qwen3-0.6B** | 快 4–5x | 纪要 JSON 0%、关键词 8–12.5% | — | **否决** |
| **ASR 转 OM/编译** | 无（推理仅 76ms，VAD 600ms 为主） | — | — | **不做** |

## 3. 门禁（已加固，最终上线必须过）

- `scripts/optimization_gate.py`：ASR（延迟/CER/14 段）、TTS（首声/预缓冲/供给/gap/回环 CER/时长）、LLM（TTFT/total/JSON/schema/keyword/owner/due/截断）、渲染（延迟/fps/帧数/时长/配对质量）、E2E（1665 帧/转写≥13/动作/CER/无 ERROR/无提前 stop）。
- 新增 `--tts-profile matcha_zh_baker` / `--voice-change`：旧音色相似度只有在 `optimization/voice_ab/voice_ab_signoff.json`（approved_by/ISO approved_at/baseline/candidate/真实 A/B WAV sha256/notes）存在时才 WAIVED；**signoff 不能豁免 CER**；无 signoff 直接 FAIL。
- 已修复 fail-open：`inf/nan --target`、WARN 被 PASS 掩盖、缺证据当 SKIP、present-null 阈值、零测试/缺模块当 PASS、缺 paired-video 证据、`1.0` 时长解析等。
- 验证：15 模块 / 156 单测通过；voice-change 新 gate 27 项测试通过；`--dry-run` prod_qwen 34 PASS，matcha 模式故意因 signoff 缺失 FAIL（exit 2）。

## 4. 最终上线时的决策矩阵（勾选）

演示前（现在）：
- [x] 保留当前 Qwen 缓存版；不 sync、不重启 8002/18010/8010。
- [x] 关闭 8015 测试 app（只留 8010）。
- [ ] 演示前跑一次 `deploy/agent/deploy.sh verify` + `optimization_gate.py --unit-only`（不跑组件/E2E，避免打扰）。
- [ ] 确认 `meeting_host/cache` 14 条 key 全 HIT（`ClipStore` 校验）。

演示后（统一判断）：
- [ ] **代码回灌**：按 `optimization/integration/PORT-TO-REPO.md` 拷回 `D:\agent\kunyu-ai-host`，commit/push/sync；否则下次 sync 覆盖缓存/Phase1a/HTTPS 修复。
- [ ] **LLM**：保留现 flags（MTP5，未设 batched-tokens）；直测证明 4096+MTP7 只对 minutes 长批有利、short Q&A 反而 +7~9%，不做整体重启。若未来做纪要专用副本，先隔离/清空 npugraph cache，再跑 LLM 门禁。
- [ ] **prefix caching**：单独 A/B 后再决定；不要和 LLM 重启同批。
- [ ] **Matcha**：用户听 `optimization/voice_ab/LISTEN.md`；接受则模板 `依次→按顺序`、重建 A/B/缓存、签 signoff、跑 `--tts-profile matcha_zh_baker` + 8/9 E2E；不接受则保留 Qwen。
- [ ] **streaming code2wav**：直测已做（opening 2.859 / say 2.778 / final 3.001，TTS-attributable −1.385），但 supply 未突破、2.5s/total/gap 略差；先做 60min pilot，再决定 opt-in。
- [ ] **ASR 自适应端点**：多会议集验证 T=150 后再 opt-in；演示前不动。
- [ ] **Wav2Lip256**：仅内部演示可选；商业上线需换许可模型。

## 5. 回滚

```bash
# 当前缓存版回滚到优化前
cp -p /root/kunyu-app-hotfix-20261205/.env.before-activation /root/kunyu-app/.env
systemctl restart kunyu-app

# 只关缓存/音频先行
# .env: HOST_FIXED_CACHE=0 或 REMOTE_RENDER_AUDIO_FIRST=0，重启

# LLM B+MTP7 回滚：恢复 systemd/启动脚本旧 flags，重启 18010
# Matcha 回滚：config.yaml 回 8002/zh_female_ref1/2.5，.env 回 Qwen cache，重启；停 Matcha unit
```

## 6. 相关证据索引

- 基线：`tests/baseline/20261204_full_clean/`
- 优化最终：`tests/baseline/20261204_opt_cache/{summary.md,optimized.json,e2e_result.json,server_log.txt,minutes.md}`
- 渲染：`optimization/render/REPORT.md`、`optimization/render_radical/REPORT.md`、`optimization/model_compile/render/REPORT.md`
- ASR：`optimization/asr/REPORT.md`、`optimization/asr_radical/REPORT.md`、`optimization/asr_endpoint/REPORT.md`、`optimization/model_compile/asr/REPORT.md`
- LLM：`optimization/llm/REPORT.md`、`optimization/llm_profile/REPORT.md`、`optimization/llm_sweep/REPORT.md`
- TTS：`optimization/tts/REPORT.md`、`optimization/tts_radical/REPORT.md`、`optimization/tts_sweep/REPORT.md`、`optimization/tts_code2wav/REPORT.md`、`optimization/tts_pipeline/REPORT.md`、`optimization/tts_fast/`
- 音色 A/B：`optimization/voice_ab/{LISTEN.md,REPORT.md,gate/*.GATE.md,e2e/a,b/metrics.json}`
- 门禁：`scripts/optimization_gate.py`、`tests/optimization/README.md`、`tests/optimization/test_optimization_gate.py`
- 回灌：`optimization/integration/PORT-TO-REPO.md`
