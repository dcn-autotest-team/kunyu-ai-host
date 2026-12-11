# 性能基线门禁准则（强制，Markdown 版）

> 目的：性能基线是项目交付物的一部分。**任何涉及主持链路的改动，必须用同一套基线/门禁证明“没有变慢、没有变差”，才能提交、合并、同步、上线。**
> 禁止用“预计/理论上/TP1 推算/模拟管线”更新基线；基线只接受**直接实测**。
> 当前渲染基线：[T16 / 30fps 批准记录](BASELINE-CHANGE-20261208-RENDER-30FPS.md)（2026-12-08）。本文区分门禁输入、历史样本与现场验收。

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
| 当前组件基线 | [20261208_t16_30fps](../../tests/baseline/20261208_t16_30fps) | 渲染为 T16 / 30fps / 4 秒输入 120 帧；此次批准只替换 render，其他组件及 E2E 沿用原口径。不代表新提交或场地已达标。 |
| 旧组件基线（25fps） | [20261206_m01](../../tests/baseline/20261206_m01) | `wave_stage_man` / 25fps；只用于历史对照，或明确回滚旧配置后使用。 |
| 旧组件基线（f03） | `tests/baseline/20261205_qwen4_f03/{asr,tts,llm,render}.json` | ASR/LLM/渲染沿用 qwen4；TTS 为 `zh_meet_f03` 实测；仅历史对照 |
| 更早的对照（ref1/qwen4） | 12 月 5 日旧记录 | TTS 为 `zh_female_ref1`；不作本次运行的输入。 |
| 历史产品 E2E（v1） | 12 月 4 日 opt_cache 记录 | 缓存版 9/9：opening **0.142s**、final→audio **p50 0.220 / p90 0.320s**；不是当前门禁输入。 |
| v2 产品 E2E | `tests/baseline/gates/PLAYBACK-20261206/` | v2 全缓存 9/9：opening **0.236s**、final→audio p50 **0.300s** |
| 历史 E2E（full_clean） | 12 月 4 日原始对照 | 优化前 4.511/5.314/5.481s，仅用于解释历史结果，不作为回归上限。 |
| 执行阈值 | [门禁实现](../../scripts/optimization_gate.py)与已批准的变更记录 | 未归档的阈值提案不能作为已生效规则。 |
| 组件与 E2E 判定 | [门禁实现](../../scripts/optimization_gate.py) | 与[舞台实机验收](STAGE-DEMO-ACCEPTANCE-20261209.md)互补，单一脚本不能签发现场通过。 |

T16 基线包的 [render.json](../../tests/baseline/20261208_t16_30fps/render.json) 记录 30fps；[tts.json](../../tests/baseline/20261208_t16_30fps/tts.json) 记录 m01。这是比较条件，不是现场音色声明。换议程、音色或模型须重新建立相应证据；12 月 6 日 `wave_stage_man` v2 / m01 的数字留在第 7 节作历史对照。

## 3. 必须执行的五道门（缺一不可）

```bash
cd /root/kunyu-app

# 0) 从项目根目录运行；即使是独立门禁脚本也显式传入本次批准的基线
BASELINE="tests/baseline/20261208_t16_30fps"

# 1) 静态/配置自检
venv/bin/python scripts/optimization_gate.py --dry-run --baseline "$BASELINE"

# 2) 单测（0 FAIL；已知环境缺口见 gates/*.GATE.md）
venv/bin/python scripts/optimization_gate.py --unit-only --baseline "$BASELINE"

# 3) 组件门（ASR/TTS/LLM/渲染；TTS 时长 5–15% 只 WARN，>15% FAIL）
venv/bin/python scripts/optimization_gate.py --components asr,tts,llm,render --baseline "$BASELINE"

# 4、5) 隔离 E2E；须已有目标形象和固定话术缓存，且共享模型服务空闲。
# hit 保留缓存副本；miss 只从隔离副本移除指定话术。不要手工删线上缓存。
venv/bin/python tests/tools/e2e_b_gate.py --mode hit --baseline "$BASELINE" \
  --target-final-audio 0.5 --target-opening-audio 0.5
venv/bin/python tests/tools/e2e_b_gate.py --mode miss --baseline "$BASELINE" \
  --target-final-audio 3.2 --target-opening-audio 0.5
```

- E2E-A 必须满足：9/9 cache hit、opening ≤0.5s、final→audio p50 ≤0.5s、15 转写/11 动作、CER ≤4.68%、1665 帧、0 ERROR、无提前 stop、无 `Rejecting offer`（或该 offer 在会话建立前被拒且不影响本场）。
- E2E-B 必须满足：8/9 hit + 1 live（指定 KB 回答）、opening ≤0.5s、final→audio p50 ≤3.2s；还要看 `e2e.live_final_to_audio` 的现场合成样本最大值 ≤3.2s，不能让命中缓存的低延迟掩盖 miss。其余同上。
- 上述验收清单与脚本断言分开看：`evaluate_e2e` 自动检查转写数 ≥13、必需动作种类齐全，并不自动证明清单要求的 15 条转写 / 11 个动作。额外要求须逐项核对证据；条数不符应如实记录，不能用总状态替代。
- 任何 TTS/音色/模型改动：E2E-A + E2E-B + TTS 组件 + 回环 CER + 时长；换音色还必须 `--tts-profile matcha_zh_baker` + 用户 signoff。
- 任何 ASR/端点改动：ASR 组件 + E2E-B（ASR CER/动作）+ 真实会议片段 CER 不退化；`MAX_SPEECH_FRAMES` 不缩短。
- 任何 LLM 改动：LLM 组件（c1/c4/c8、纪要 JSON/schema/keyword/owner/due/无截断）+ E2E-B。
- 任何渲染/avatar 改动：render 组件（延迟/fps/帧数/时长/配对质量）+ E2E-A/B。

独立脚本与发布代理的默认参数可能不同；不要省略示例中的 `--baseline`。分场景保留样本数、命中/未命中和接收端计时口径。缓存命中的 p50、单次 miss 和渲染帧率都不能折算为首声 P99；现场口型还须单独验收。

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

- **演示前**：不推送 main（`kunyu-git-sync.timer` 会自动拉取部署）、不重启 8002/18010/8010、不开第二个页面、不跑回归测试；只做只读检查。
- 演示后：按[当前发布交接](../../AGENTS.md)核对代码与证据，再提交审批；[12 月 5 日决策记录](OPTIMIZATION-DECISIONS-20261205.md)只供追溯。
- 生产变更一次一个执行者；所有变更必须带 gate artifact 和回滚命令；不在会议中重启。
- 回滚后也要跑 gate 的 `--unit-only` + 状态检查，确认回到基线行为。

## 7. 历史样本：12 月 6 日 v0.2.0（不作当前验收）

| 指标 | 基线（full_clean） | v1 缓存（opt_cache） | **v0.2.0 当次记录** |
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
