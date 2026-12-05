# 150 卡清理清单（2026-12-04 23:35，只读盘点）

> 只读分析；本文不执行任何 stop/kill/destroys。线上 8010 当前依赖：卡 2 TTS、卡 4/5 LLM、卡 6 render；卡 1 是 ASR 第三层 fallback；卡 0 是 18080 旧栈；卡 3 是 CosyVoice3 实验；卡 7 是他人 TTS/LLM sweep。

| 卡 | 当前进程/服务 | 端口 | 与线上 8010 关系 | 结论 |
|---:|---|---|---|---|
| 0 | `llm-local-svc/server.py`（Qwen3-0.6B）+ `qwen3_server.py` + 18080 host-svc | 18080/18900/18810 | 不参与 8010；是 18080 旧栈/fallback | **可清理**（若确认不再需要 18080 兜底） |
| 1 | `prod-asr` Qwen3-ASR vLLM | 8001 | 8010 的第三层 ASR fallback（`KUNTAI_ASR_URL`） | **可清理但会失去 ASR fallback**；建议保留 |
| 2 | `prod-tts` Qwen3-TTS | 8002 | **线上 TTS** | 保留 |
| 3 | `cv3` CosyVoice3 | 18805 | 不在 8010 配置；实验/对比实例 | **可清理**（先确认无人测试） |
| 4/5 | `llm35b` qwen35b TP2 | 18010 | **线上 LLM** | 保留 |
| 6 | `musetalk-render` | 18830 | **线上 render** | 保留 |
| 7 | 他人 `tts_sweep` / `llm_sweep`（host 进程，flock `/tmp/npu7.lock`） | 18816 | 不参与线上；非本项目测试 | **等测试结束/锁释放后可清理**；现在不要杀 |

## 清理顺序建议

1. **卡 3 `/cv3`**：`docker stop cv3`；无 restart 策略；先把 18805 的客户端/测试确认停掉。
2. **卡 7 sweep**：等 `/tmp/npu7.lock` 释放、18816 无监听、`proc-mem -i 7` 无进程；这是他人测试，必须先确认归属。
3. **卡 0 旧 18080 栈**：确认 18080 不再作兜底后，停 `18080 host-svc`、`18900 llm-local`、`18810 qwen3_server`；不要用 `/root/hostctl.sh stop-all` 盲停（它可能连带停 18800 CPU ASR）。
4. **卡 1 `prod-asr`**：只有在“最多卡数、可放弃第三层 ASR fallback”时才 `docker stop prod-asr`；主 ASR SenseVoice 18800 是 CPU，不受影响，但 Qwen3-ASR 兜底消失。

## 清理前必查

```bash
npu-smi info -t proc-mem -i N
ss -ltnp | grep -E ':8001|:18805|:18816|:18080|:18900|:18810'
docker ps -a --format '{{.Names}} {{.Status}}'
```

- 线上 8010 的 4 卡（2/4/5/6）不要动。
- 卡 3 当前 `cv3` 有 1 个 `CLOSE-WAIT` 连接；先确认不是别人正在测试。
- 卡 7 有 `/tmp/npu7.lock` 与 sweep 进程；现在杀会打断他人测试，且可能损坏结果。
- 没有创建 vNPU：`Total number of vnpu: 0`，无需 `destroy-vnpu`。

## 预计可回收

| 清理组合 | 回收卡数 | 代价 |
|---|---:|---|
| 卡 3 + 卡 7（等 sweep 结束） | 2 张 | 无线上影响；卡 3 实验实例消失 |
| 再加卡 0（旧 18080） | 3 张 | 失去 18080 旧栈兜底 |
| 再加卡 1（prod-asr） | 4 张 | 失去 Qwen3-ASR 第三层 fallback |

推荐先清 **卡 3 + 卡 7**，保留卡 1 作为 fallback；卡 0 看是否还要 18080 兜底。
