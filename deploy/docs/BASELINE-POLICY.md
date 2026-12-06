# 性能基线门禁准则（强制，Markdown 版）

> 目的：性能基线是项目交付物的一部分。**任何涉及主持链路的改动，必须用同一套基线/门禁证明“没有变慢、没有变差”，才能提交、合并、同步、上线。**
> 禁止用“预计/理论上/TP1 推算/模拟管线”更新基线；基线只接受**直接实测**。
> 最后更新：2026-12-06（v0.2.0 m01 基线）。

## 1. 受管范围（改动命中任一项就必须过门禁）

- `host/`：ASR 切句/端点、brain 节奏/话权/LLM 调用、runner、缓存 hint、音色/文本模板。
- `tts/`：TTS 插件、预缓冲、首片、fallback、服务端 flag、模型/音色。
- `avatars/`：remote_m150 分片、缓存播放、音频先行、continuity、渲染协议。
- `server/host_routes.py`、`server/routes.py`：`/api/host/*`、`/human`、`/is_speaking`、`/api/host/audio`。
- `config.yaml` 中 TTS/LLM/render/host 相关键；`.env` 中 `HOST_*`、`REMOTE_RENDER_*`、`OMNI_TTS_*`。
- `meeting_host/cache/` 的 clip 内容、key、pipeline/voice/avatar 变更；缓存重建。
- `scripts/optimization_gate.py`、`scripts/bench_baseline.py`、`tests/tools/run_host_scenario.py`、门禁阈值。
- 渲染/TTS/LLM/ASR 服务的模型、镜像、vLLM flags、Docker unit、systemd drop-in。
- 任何“为了快”而改文本模板（例如“依次→按顺序”）、换音色、换 avatar、换 ASR/LLM。

## 2. 已接受的基线（唯一标准）

| 类别 | 路径 | 用途 |
|---|---|---|
| 组件基线（当前 v0.2.0） | `tests/baseline/20261206_m01/{asr,tts,llm,render}.json` | TTS 为 m01/IC12/1.92 实测（`BASELINE-CHANGE-20261206-V020`）；ASR/LLM/render/E2E 复制自已批准的 `20261206_v2`，render v2 1080p p50 **1.8985s**；旧 f03/v2 基线保留 |
| 旧组件基线（f03） | `tests/baseline/20261205_qwen4_f03/{asr,tts,llm,render}.json` | ASR/LLM/渲染沿用 qwen4；TTS 为 `zh_meet_f03` 实测；仅历史对照 |
| 旧组件基线（ref1/qwen4） | `tests/baseline/20261205_qwen4_full_clean/{asr,tts,llm,render}.json` | 历史对照；TTS 为 `zh_female_ref1` |
| 产品 E2E 基线（当前部署） | `tests/baseline/20261204_opt_cache/{summary.md,optimized.json,e2e_result.json}` | 缓存版 9/9：opening **0.142s**、final→audio **p50 0.220 / p90 0.320s**；v1 对照 |
| v2 产品 E2E | `tests/baseline/gates/PLAYBACK-20261206/` | v2 全缓存 9/9：opening **0.236s**、final→audio p50 **0.300s** |
| 历史 E2E 基线 | `tests/baseline/20261204_full_clean/e2e.json` | 优化前 4.511/5.314/5.481s，仅用于解释提升，不作为回归上限 |
| 质量阈值 | `optimization/quality/thresholds.json`（PROPOSED） | 视频 PSNR/SSIM、TTS 时长/CER、voice-change 等 |
| 门禁实现 | `scripts/optimization_gate.py` | 唯一判定入口；fail-closed |

产品基线适用范围：150 现网、固定 3 项议程、Qwen3-TTS `zh_meet_m01`（IC12/1.92s）、MuseTalk `wave_stage_man` v2（286 帧/1920×1080）、SenseVoice 18800、qwen4-35b 18010、m01 **10 条** + m02 9 条固定句缓存。换议程/换音色/换模型必须建立新基线并更新本文件。m01 TTS 基线按 `BASELINE-CHANGE-20261206-V020` 采用；voice A/B signoff 见 `optimization/voice_ab/voice_ab_signoff.json`。

## 3. 必须执行的五道门（缺一不可）

```bash
cd /root/kunyu-app

# 0) 当前基线（m01 TTS + v2 render；ASR/LLM/E2E 为 v2 同值副本）
BASELINE="--baseline tests/baseline/20261206_m01"

# 1) 静态/配置自检
venv/bin/python scripts/optimization_gate.py --dry-run $BASELINE

# 2) 单测（0 FAIL；已知环境缺口见 gates/*.GATE.md）
venv/bin/python scripts/optimization_gate.py --unit-only $BASELINE

# 3) 组件门（ASR/TTS/LLM/渲染；TTS 时长 5–15% 只 WARN，>15% FAIL）
venv/bin/python scripts/optimization_gate.py --components asr,tts,llm,render $BASELINE

# 4) E2E-A：全缓存（9/9），必须 0 FAIL
venv/bin/python scripts/optimization_gate.py --e2e $BASELINE \
  --target-final-audio 0.5 --target-opening-audio 0.5

# 5) E2E-B：缓存 miss（8/9，指定 KB 回答不缓存），验证现场 TTS 路径
#    在隔离 8016 上跑，不动生产 8010；app 启动见 optimization/integration/ACTIVATE.md
#    准备 cache_miss：复制 meeting_host/cache，删除 `联调验收定在周三。` 的 answer clip
#    （wave_stage_man/1da04bc514878ef1ea5c）；命中/未命中日志见
#    tests/baseline/gates/RELEASE-0.2.0/cache-evidence.txt
BENCH_API=https://127.0.0.1:8016 venv/bin/python scripts/optimization_gate.py --e2e $BASELINE \
  --target-final-audio 3.2 --target-opening-audio 0.5
```

- E2E-A 必须满足：9/9 cache hit、opening ≤0.5s、final→audio p50 ≤0.5s、15 转写/11 动作、CER ≤4.68%、1665 帧、0 ERROR、无提前 stop、无 `Rejecting offer`（或该 offer 在会话建立前被拒且不影响本场）。
- E2E-B 必须满足：8/9 hit + 1 live（指定 KB 回答）、opening ≤0.5s、final→audio p50 ≤3.2s、其余同上。
- 任何 TTS/音色/模型改动：E2E-A + E2E-B + TTS 组件 + 回环 CER + 时长；换音色还必须 `--tts-profile matcha_zh_baker` + 用户 signoff。
- 任何 ASR/端点改动：ASR 组件 + E2E-B（ASR CER/动作）+ 真实会议片段 CER 不退化；`MAX_SPEECH_FRAMES` 不缩短。
- 任何 LLM 改动：LLM 组件（c1/c4/c8、纪要 JSON/schema/keyword/owner/due/无截断）+ E2E-B。
- 任何渲染/avatar 改动：render 组件（延迟/fps/帧数/时长/配对质量）+ E2E-A/B。

## 4. 判定与证据（fail-closed）

- 只有 gate 退出码 0 且 `tests/baseline/gates/<id>.json`/`.GATE.md` 无 FAIL 才算通过。
- 缺指标/缺证据 = **FAIL**，不是 PASS，也不是 SKIP 默认通过；SKIP 必须在 GATE.md 写明原因且不影响硬指标。
- 不允许把阈值改松来让改动通过。阈值变更必须单独提交 `deploy/docs/BASELINE-CHANGE-<date>.md`：
  - 旧阈值、新阈值、测量方法、样本量、证据路径、影响范围、批准人；
  - 旧基线保留；新阈值只用于新基线。
- 不允许用以下“预计”更新基线：
  - TP1 结果推算 TP2；
  - 模拟管线/离线时间线推算真实 E2E；
  - 组件最优值推算整场；
  - 单次最快值代替 p50/p90。
  必须直接实测；若环境被占用（live meeting/他人 NPU），报告 blocker，不得用推算值更新。

## 5. 基线更新流程（新建“已接受基线”）

1. 改动完成，五道门全 PASS；证据落 `tests/baseline/gates/`。
2. 直接跑 E2E-A + E2E-B（隔离 8016），保存 `result.json`/`server_log`/`minutes`/音频。
3. 汇总 `tests/baseline/<new_run>/summary.md` + `optimized.json`，写明版本、配置、缓存 key/数量、适用范围。
4. 用户确认；更新本文件“已接受基线”表 + `optimization_gate.py` 的默认/目标；旧基线转历史。
5. 若换音色/模型：附 `voice_ab_signoff.json`（approved_by/ISO 时间/baseline/candidate/WAV sha256/notes）；gate 只豁免旧音色相似度，不豁免 CER。
6. 任何“先上线后补基线”的做法不允许。

## 6. 演示冻结与上线

- **演示前**：不跑 `sync-150.sh`、不重启 8002/18010/8010、不开第二个页面、不跑回归测试；只做只读检查。
- 演示后：按 `optimization/integration/PORT-TO-REPO.md` 回灌仓库；再按 `deploy/docs/OPTIMIZATION-DECISIONS-20261205.md` 的决策矩阵统一判断。
- 生产变更一次一个执行者；所有变更必须带 gate artifact 和回滚命令；不在会议中重启。
- 回滚后也要跑 gate 的 `--unit-only` + 状态检查，确认回到基线行为。

## 7. 当前已接受的最终数字（用于对照）

| 指标 | 基线（full_clean） | v1 缓存（opt_cache） | **v0.2.0 当前接受** |
|---|---:|---:|---:|
| opening feed→首声 | 4.511s | 0.142s | **0.257s（E2E-A）** |
| final→audio p50 / p90 | 5.314 / 5.481s | 0.220 / 0.320s | **0.102 / 0.251s（E2E-A）** |
| 缓存命中 | 0/9 | 9/9 | **9/9（A）；8/9+1 live（B）** |
| 转写 / 动作 | 15 / 11 | 15 / 11 | **15 / 9** |
| ASR CER | 3.68% | 3.68% | **3.68%** |
| E2E 帧/错误 | 1665 / 0 | 1665 / 0 | **1665 / 0** |

> 注意：0.102s 是固定议程 + 预建缓存结果；自由问答/KB miss 走 E2E-B：
> opening 0.251s、final→audio p50 0.138s，3.2s 上限就是守住这条路径。
> 证据：`tests/baseline/gates/20261206_163214.GATE.md`、`..._163834.GATE.md`、
> `tests/baseline/gates/RELEASE-0.2.0/cache-evidence.txt`。
