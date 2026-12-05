# 基线变更 — LLM: qwen35b → Qwen4-35B-A3B（2026-12-05）

- 状态：**已按用户决定执行**（用户 2026-12-05 会话决定“正式上线就用 Qwen4”）。
- 依据：`deploy/docs/BASELINE-POLICY.md` §4/§5。
- 旧基线保留：`tests/baseline/20261204_full_clean/`、`20261204_opt_cache/`。
- 新基线：`tests/baseline/20261205_qwen4_full_clean/`（仅替换 `llm.json`，ASR/TTS/Render 仍引用 20261204 实测）。

## 1. 变更内容（实际执行值）

| 项 | 旧 | 新 |
|---|---|---|
| 模型 | qwen35b (`Qwen3.6-35B-A3B-w8a8`) | qwen4-35b (`Qwen4-35B-A3B-w4a8`) |
| 服务 | 容器 `llm35b`，卡 4/5 TP2，18010，8192 ctx | 容器 `kunyu-qwen4-prod`，卡 4 TP1，18010，131072 ctx |
| vLLM | `--max-num-seqs 32 --gpu-memory-utilization 0.85` | `--max-num-seqs 32 --max-num-batched-tokens 8192 --async-scheduling --gpu-memory-utilization 0.90`，MTP3，engram CPU offload，prefix caching |
| 应用 | `HOST_LLM_MODEL=qwen35b` | `HOST_LLM_MODEL=qwen4-35b`；`HOST_QA_CONTEXT_TURNS=1000`、`HOST_QA_CONTEXT_CHARS=12000`、`HOST_MINUTES_LLM_MAX_TOKENS=900` |
| 主持人 prompt | 旧长答 | 一句 ≤30 字，`max_tokens=64`，`stop=["。","\n"]`，temperature=0 |
| 纪要 prompt | 5 类型、最多 6 条 | 5 类型（预算约束按 issue/open_question 抽取）、最多 8 条 |
| 下线 | — | `llm35b` 停止但保留容器/权重，回滚用 |

## 2. 旧 vs 新 LLM 指标（gate 口径，c1，n=6）

| 指标 | 旧实测 | 新实测 | 旧阈值 | 新阈值 |
|---|---:|---:|---:|---:|
| TTFT p50 | 0.1662s | 0.264s | 0.1911s | 0.3105s |
| total p50 | 0.4823s | 0.470s | 0.5546s | 0.6325s |
| 关键词 agenda/citation/risk | 1.0 | 1.0 | 1.0 | 1.0 |
| minutes JSON/schema/keyword/owner/due | 1.0 | 1.0 | 1.0 | 1.0 |
| minutes finish_reason=length | 0 | 0 | 0 | 0 |

阈值仍按“实测 * 1.15”，未放宽比例。新基线取 p30 简洁回答口径的 gate 实测（TTFT 0.264 / total 0.470），并留少量波动余量。

## 3. 能力/质量对照（非 gate 指标）

- 自建中文会议集（9 场/39 条 gold）：纪要 F1 0.91 vs 0.77，owner 19/21 vs 7/17，due 11/17 vs 8/15，QA 43/43 平。
- VCSum 中文会议摘要 30 段：ROUGE-L 0.200 vs 0.196（平），TP1 2.5s vs 1.56s。
- 长上下文：16k–124k token 召回全对；qwen35b 上限 8k。
- 推理（thinking=high）：10/10；qwen35b 关闭 thinking 9/10。

## 4. E2E 状态（未通过，阻塞项）

- 组件门：ASR PASS、TTS WARN（时长 +5.68%，允许）、LLM PASS（新基线）、Render PASS。
- E2E-A（8010 全缓存）：`e2e.final_to_audio_p50` 与 `opening_audio` 未测到（None）。已按 Qwen4 答案重建缺失 answer clip，缓存仍 9/9 命中，但 gate 的时间轴采集未产生有效值。
- E2E-B（8016 live 路径）：未执行；预估风险高——E2E-A 首轮 live answer 实测 final→audio 5.385s，Qwen4 回答更长，可能超过 3.2s 目标。
- 结论：**上线验收未闭环**；当前生产已切 Qwen4，但真实演示前必须修 E2E 采集/时延，或由用户明确接受该风险。

## 5. 回滚

```bash
docker stop kunyu-qwen4-prod
docker start llm35b
# 恢复 /root/qwen4-migration/backup/.env.<stamp> 与 config.yaml.<stamp>
systemctl restart kunyu-app.service kunyu-demo.service
```

旧基线仍在，无需回滚数据。
