# Qwen4 LLM 调优实验记录（2026-12-05，卡 5 隔离）

> 生产 `kunyu-qwen4-prod`（18010，卡 4，MTP2）全程未重启、未改参数、未压测。
> 本文所有新实验都在卡 5 / 18012 的临时容器完成；生产门禁仍以
> `tests/baseline/gates/20261205_123752` 为准。结论只用于决定下一步，不代表上线。

## 1. 已确认的生产基线

| 项目 | 值 |
|---|---|
| 生产容器 | `kunyu-qwen4-prod`，卡 4，18010，MTP2，TP1，131072，max-num-seqs 32，batch 8192，`FULL_DECODE_ONLY`，prefix caching，async，engram `cpu_offload=true`，mem 0.90 |
| 官方组件门 | `20261205_123752` PASS；LLM TTFT 0.2165s、total 0.4029s、34.8 tok/s |
| bench 控制组（卡 5 冷启动后） | short c1 0.2145/0.3300/69.3；ctx4000 c1 0.2117/0.3061/116.4；minutes c1 0.2130/2.3529/109.5 |
| 回滚 | 旧 MTP3 容器 `kunyu-qwen4-prod-mtp3-backup` 保留 |

## 2. 实验 A：`FULL_AND_PIECEWISE` + 显式 capture sizes（已否决）

参数：

```bash
--compilation-config '{"cudagraph_mode":"FULL_AND_PIECEWISE","decode_cudagraph_capture_request_sizes":[1,2,4,8,16,32]}'
```

结果（同卡 5，MTP2，其余同生产；`bench_llm.py` c1/c4/c8 各 3 reps，p50）：

| 场景 | c | FULL_AND_PIECEWISE | 控制组 | 变化 |
|---|---:|---:|---:|---:|
| host_answer_short | 1 | 0.2704 / 0.3845 / 71.0 | 0.2145 / 0.3300 / 69.3 | TTFT **+26%** |
| host_answer_ctx4000 | 1 | 0.2759 / 0.3669 / 120.6 | 0.2117 / 0.3061 / 116.4 | TTFT **+30%** |
| minutes_json | 1 | 0.2788 / 2.3714 / 112.3 | 0.2130 / 2.3529 / 109.5 | TTFT **+31%** |

c4/c8 同轮也有惰性捕获尖峰（FULL_AND_PIECEWISE c4 的 p50 0.542s、p90 5.133s），
说明它并没有消除首次多并发批次的 5s 停顿；不同轮次 c4 的 p50 不可直接比，
因此只把 c1 作为稳定对照。

结论：**不采用**。FULL_AND_PIECEWISE 把 prefill 也切图，图启动/回放开销大于收益，c1 TTFT 全面回退；启动时间还从约 2–3 分钟增加到 7 分钟。容器已删除。

## 3. 实验 B：关闭 `--async-scheduling`（已否决）

同一镜像/权重/MTP2/0.90，仅去掉 `--async-scheduling`：

| 场景 | c | 无 async | 控制组（async） | 变化 |
|---|---:|---:|---:|---:|
| host_answer_short | 1 | 0.2810 / 0.3941 / 70.7 | 0.2145 / 0.3300 / 69.3 | TTFT **+31%** |
| host_answer_ctx4000 | 1 | 0.2780 / 0.3704 / 118.8 | 0.2117 / 0.3061 / 116.4 | TTFT **+31%** |
| minutes_json | 1 | 0.2787 / 2.3869 / 111.4 | 0.2130 / 2.3529 / 109.5 | TTFT **+31%** |

结论：**保持 async scheduling 开启**。关闭后 TTFT 稳定回退约 30%，吞吐无收益。

## 4. 实验 C：CPU length sync 是否可去掉（结论：生产已跳过，无可再省）

profile 记录 `aclrtSynchronizeEvent` 14 次 / 105.2ms（约 7.5ms/step），曾怀疑是
`num_computed_tokens` 的 D2H 同步。对镜像内
`vllm_ascend/models/qwen4_exp/cpu_length_sync.py` 加只读调试后，在卡 5 启动的同参数实例打印：

```text
state=AscendQwen4ExpModelState
spec=AscendMTPSpeculator
arch=Qwen4ExpForConditionalGeneration('Qwen4ExpForConditionalGeneration')
cond pairs=True target_qsa=True draft_qsa=True arch=True('QSA')
     draft_backend=True impl=True(AscendQSAImpl)
```

即 `can_skip_qwen_cpu_length_sync()` 全部条件为真，生产同样会跳过
`num_computed_tokens_event.synchronize()` 及其 D2H producer。profile 里的 15 次同步
应是 async scheduling 每步等待 sampled token 回读的 `copy_event.synchronize()`
（`vllm/v1/worker/gpu/async_utils.py`），是自回归解码的固有依赖，不是可删除的
CPU length 同步。**该方向不再投入。**

补充：`cpu_offload=false` 也不可行。启动日志显示 PLE host storage 为
`160,003,584 rows × 128, int8, 19.074 GiB per rank`；模型权重本身 26.43 GiB，
0.90 的 HBM 预算约 58.9 GiB，放不下 19 GiB PLE + 权重 + 131k KV。保持
`engram cpu_offload=true`。

## 5. 冷启动惰性捕获尖峰（真实产品风险，待修）

每次新容器健康后，第一个**真实请求**仍会触发一次惰性图捕获/编译：

| 首个请求批次 | 实测墙钟 |
|---|---:|
| c1（短问答） | **49.0–49.6s** |
| c4（4 并发） | **5.05s** |
| c8（8 并发） | **8.17–24.9s**（不同轮次波动） |
| c16 / c32 | 0.83–0.97s（在 c8 已热后） |

这不是 bench 的 warmup 能覆盖的：bench 自身 warmup 后第一个 c1 仍会 49s，说明
`bench_llm` 的 warmup 与真实 prompt/批次形状不同。生产 Docker 重启后，如果 app
在容器健康后立刻发第一句主持问答，用户会等到约 49s；多人同时提问的第一个 c4
批次会等到约 5s。**这是比稳态 TTFT 更严重的体验风险。**

更细的 c4 数据：未预热时 `host_answer_short c4` 的 p50 **4.798s**、p90 **7.832s**；
预热后同一场景 c4 p50 可到 **0.270s**。也就是说，多说话人场景的第一批问题会
被惰性捕获拖到 5–8s，之后才恢复正常。

预热顺序会显著影响 c1。第一次实验先测 c1、再预热 c4/c8，之后 c1 稳态
0.25–0.27s；随后在另一个全新实例上按 **c8 → c4 → c1** 顺序预热，c1 恢复
0.2228s，ctx4000 0.2085s，minutes 0.2150s，与控制组一致。说明之前是
“c1 先暖、随后大 batch 把它的缓存/图状态挤掉”，不是 warmup 本身退化。

**已验证的 warmup 配方（卡 5 隔离，MTP2，async，与生产同参）：**

1. 健康后先发 **c8** 并发短问答 2 次：第一次 62.1s，第二次 0.71s；
2. 再发 **c4** 2 次：第一次 0.49s（已被 c8 覆盖），第二次 0.48s；
3. 再发 **c1** 短问答 / c1 4000 字上下文各 2 次：此时 bench 的 c1 warmup
   不再出现 49s，直接进入测量；
4. 预热总墙钟约 60–70s，之后 c1 TTFT 0.2228/0.2085/0.2150、c4 0.267、
   c8 0.479，均无首次尖峰。

因此生产 warmup 应：

- **先 c8 → c4，最后 c1**，不能反过来；
- c1 用与 `host/runner.py` 实际 system prompt 前缀一致的文本；
- warmup 结束前再用一次 c1 短问答确认稳态 TTFT，不达标就不对外放流量。

可行修法（尚未上线、尚未过官方门）：

1. 在 `kunyu-qwen4-prod` 启动脚本里，健康检查通过后、对外提供服务前，按
   c8→c4→c1 顺序各跑 2 次，丢弃结果，把 49s/5s/8s 惰性捕获前移到启动阶段。
2. warmup 必须用与 app 相近的 chat template / system prompt 长度，不能只用
   极短 prompt；否则真实第一句仍可能重新捕获。
3. warmup 会额外占用约 1 分钟启动时间和少量 NPU 时间；会议前重启必须留足
   窗口，且不能在会议中做。
4. 上述 c1 0.2228s 是同一实例的 bench 结果；上线前仍必须用官方
   `--components llm` 门禁复测，若 TTFT 回退超过 5% 则不采用 warmup 方案。

## 6. 实验 D：`enable_static_kernel=true`（已否决）

官方 GLM5.3 文档建议“形状稳定的 Decode 可尝试 `ascend_compilation_config.enable_static_kernel=true`，
但会显著增加启动时间”。Qwen4 decode 形状稳定，profile 又显示 host 派发是瓶颈，
因此在卡 5 启动同参数 + static kernel 实例（18012），完整捕获 18 个 decode 图 +
18 个 draft prefill 图后跑同一 bench。

启动：14:21:01 起容器，约 **14:46 才健康（约 25 分钟）**；普通实例通常 2–7 分钟。
启动日志中每个图都触发一次 static kernel 编译（30–62 个 kernel），这是主要成本。

结果（同卡 5，MTP2，其余同生产）：

| 场景 | c | static kernel | 控制组 | 变化 |
|---|---:|---:|---:|---:|
| host_answer_short | 1 | 0.2186 / 0.3259 / 76.8 | 0.2145 / 0.3300 / 69.3 | TTFT +1.9%，total −1.2%，tok/s **+10.8%** |
| host_answer_ctx4000 | 1 | 0.2177 / 0.3030 / 128.5 | 0.2117 / 0.3061 / 116.4 | TTFT +2.8%，total −1.0%，tok/s **+10.4%** |
| minutes_json | 1 | 0.2140 / 2.1584 / 120.7 | 0.2130 / 2.3529 / 109.5 | TTFT +0.5%，total **−8.3%**，tok/s **+10.2%** |
| host_answer_short | 4 | 0.4332 / 0.6379 / 78.3（p90 12.57） | 冷启动 p50 4.798 | 仍有 12.6s 惰性尖峰 |
| minutes_json | 8 | 0.7227 / 3.2339 / 84.3 | 0.7211 / 3.4355 / 78.5 | total −5.9%，tok/s +7.4% |

结论：**暂不采用**。它把长输出的 decode 吞吐提高约 10%、minutes total 降低 8%，
但 **TTFT 没有改善**（+0.5%–2.8%），首次 c4 仍有 12.6s 惰性尖峰，而启动时间从
2–7 分钟增加到 25 分钟。对主持问答（7–30 token）的总收益只有约 1%，不值得用
25 分钟重启窗口和更高的启动风险换取。除非先把 static kernel 编译缓存持久化并
预构建、把重启时间压回可接受范围，否则不进入生产候选。容器已删除，卡 5 已释放。

## 7. 当前判断

- 单请求 10x 不现实；本轮四个参数方向（FULL_AND_PIECEWISE、关闭 async、
  CPU length sync、static kernel）都没有给出可信的 TTFT 收益，其中前两个和
  static 还引入回退/启动成本。生产 18010 保持 **MTP2 + async +
  FULL_DECODE_ONLY + engram cpu_offload** 不动。
- 唯一已实测、可落地的 LLM 改进是**启动 warmup（c8→c4→c1）**：把第一个
  c8 的 62s、c4 的 5s、c1 的 49s 惰性捕获前移到服务对外之前；按该顺序预热后
  c1 稳态恢复到 0.2228/0.2085/0.2150，与控制组一致。它仍需在生产同参实例
  上过 `--components llm` 官方门，并确认约 1 分钟的启动开销可接受；本次未改
  生产启动脚本。
- TTS 侧：live 首静音裁剪对旧音色 ref1 有效（0.5s），但当前生产音色
  `zh_meet_f03` 只有 40ms 首静音，trim 无收益；prebuffer 2.0 也被 TTS 3.9s
  块边界抵消。**两项都不改生产**，详见 `TTS-TRIM-20261205.md`。
- 下一步优先级：先做启动 warmup 的隔离门禁；若门禁 TTFT 回退 >5%，停止 LLM
  参数探索，转产品层缓存/首句模板与 TTS 8002 首包治理；不再尝试改模型结构
  或未合并上游 PR（上游报告已判定无低风险 cherry-pick）。
- 任何 LLM/TTS 变更都必须在空闲窗口、按 AGENTS §8 五道门执行；会议中不重启。

## 8. 证据

- `/tmp/bench_fullgraph.json`、`/tmp/bench_skip_control.json`、`/tmp/bench_noasync.json`、
  `/tmp/bench_async_warmed.json`、`/tmp/bench_async_warmed2.json`、`/tmp/bench_warm148.json`、
  `/tmp/bench_static.json`
- 容器：已删除 `qwen4-opt-static`、`qwen4-opt-fullgraph`、`qwen4-opt-skip`、`qwen4-opt-noasync`；
  卡 5 已释放
- 调试副本：`/root/qwen4-skip-sync/cpu_length_sync.py`（只读挂载，未进生产）
- TTS：`/root/kunyu-8016/deploy/docs/TTS-TRIM-20261205.md`、`/root/kunyu-tts-trim-20261205/`
