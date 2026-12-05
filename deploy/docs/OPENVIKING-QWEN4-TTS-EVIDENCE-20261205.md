# 鲲语 Qwen4 / TTS 实测环境与调优证据（2026-12-05）

> 这是证据归档，不是上线公告。所有新实验都在隔离卡/隔离实例完成；生产
> `kunyu-qwen4-prod`（18010）、`kunyu-app`（8010）、`prod-tts`（8002）、
> render（18830）没有因本文实验重启或改配置。唯一已发生的生产变更是
> 12:30 UTC 把 18010 从 MTP3 切到 MTP2（旧容器保留可回滚）。
> 时间均为 UTC；p50 为同组 3 reps 的中位数，TPOT 单列。

## 1. 环境

### 1.1 主机与 NPU

| 项 | 实测 |
|---|---|
| 主机 | `kuntai`，192.168.41.150（150） |
| OS | Ubuntu 22.04 LTS，kernel `5.15.0-25-generic`，aarch64 |
| CPU/RAM | 128 vCPU，1005 GiB，测试时 load average 约 12–13 |
| NPU | 8 × Ascend 910B4-1，单卡 HBM 65536 MB |
| 驱动/工具 | `npu-smi 26.2.rc1`，CANN `9.3.0.P253` |
| 卡位 | 卡 4 = 生产 LLM；卡 5 = 本轮隔离 LLM 测试；卡 2 = TTS；卡 6 = render；其余卡有 ASR/他人服务，未动 |

### 1.2 生产 Qwen4 容器

| 项 | 实测 |
|---|---|
| 容器 | `kunyu-qwen4-prod`，`--restart unless-stopped`，host network |
| 镜像 | `quay.io/ascend/vllm-ascend:qwen4-35b-a3b`，image id `sha256:bd18973e…` |
| vLLM | `0.1.dev1+g65ada0c40`（镜像内源码） |
| 模型 | `/models/Qwen4-35B-A3B-w4a8`（Qwen4ExpForConditionalGeneration，w4a8） |
| 卡/端口 | `ASCEND_RT_VISIBLE_DEVICES=4`，`127.0.0.1:18010` |
| 并行 | TP1，`max-model-len=131072`，`max-num-seqs=32`，`max-num-batched-tokens=8192` |
| 显存 | `gpu-memory-utilization=0.90`；启动日志模型权重 26.43 GiB |
| 编译 | `cudagraph_mode=FULL_DECODE_ONLY`，NPUGraph Ex，static kernel 默认关闭 |
| 投机 | MTP2（`num_speculative_tokens=2`）；旧 MTP3 容器 `kunyu-qwen4-prod-mtp3-backup` 保留 |
| 缓存/调度 | prefix caching、async scheduling |
| Engram | `{"cpu_offload":true,"dp_shared_memory":false}`；PLE host storage 19.074 GiB int8 |
| 其他 | `enable_cpu_binding=true`、`multistream_overlap_shared_expert=true`、`HCCL_BUFFSIZE=1024` |

生产 MTP2 的官方 LLM 门：`tests/baseline/gates/20261205_123752`，TTFT p50
**0.2187s**、total p50 **0.4033s**（阈值 0.3105/0.6325），PASS。另有同轮
MTP 扫描文档记录 TTFT 0.2165/total 0.4029，属同配置不同采样，量级一致。

### 1.3 隔离 LLM 测试环境

- 测试树：`/root/kunyu-8016`（候选代码 + 生产模型/venv），不是 `/root/kunyu-app` 生产树。
- 测试容器：卡 5，`127.0.0.1:18012`，镜像/模型/chat template/TP1/131k/batch 8192/
  prefix cache/async/engram 与生产相同；除特别标注外 `gpu-memory-utilization=0.90`。
- MTP 扫描阶段曾用 0.80（文档 `QWEN4-MTP-SCAN-20261205.md`）；本文其他表均为 0.90。
- 生产 18010 全程未被压测或重启（除 12:30 UTC 的 MTP3→MTP2 切换）。

### 1.4 TTS 容器

| 项 | 实测 |
|---|---|
| 容器 | `prod-tts`，host network，`0.0.0.0:8002` |
| 镜像 | `quay.io/ascend/vllm-omni:v0.20.0` |
| 卡 | `ASCEND_RT_VISIBLE_DEVICES=2` |
| 模型 | `/work/weights/Qwen3-TTS-12Hz-1.7B-Base`（Qwen3TTSForConditionalGeneration，`tts_model_size=1b7`） |
| 采样 | 24 kHz，单声道；app 侧 `omni_tts_src_sr=24000` |
| 启动 | `vllm serve ... --omni --host 0.0.0.0 --port 8002 --served-model-name qwen3-tts --trust-remote-code` |
| 生产音色 | `/root/kunyu-app/config.yaml` `REF_FILE: zh_meet_f03` |
| 预缓冲 | `omni_tts_prebuffer_sec: 2.5`、`omni_tts_initial_codec_chunk_frames: 8` |
| TTS 后端 | `tts: omnitts`；`REMOTE_RENDER_AUDIO_FIRST=0` |
| 音色库 | 测试时 `/v1/audio/voices` 有 12 个已注册音色，含 `zh_meet_f03`，**不含 `zh_female_ref1`** |

### 1.5 Render

- systemd `musetalk-render.service`，`/root/musetalk-poc`，卡 6，`127.0.0.1:18830`。
- `/health` 实测 `load_sec=22.82, frames=840, fps=25, api=2`；
  app 使用 `remote_m150`，`REMOTE_RENDER_AUDIO_FIRST=0`，`MUSETALK_BATCH=32`。

## 2. Qwen4 测试方法

- 脚本：`/root/kunyu-8016/optimization/llm/bench_llm.py`。
- 场景：`host_answer_short`（约 200 token 上下文、短答）、
  `host_answer_ctx4000`（约 4000 字上下文）、`minutes_json`（长输出纪要 JSON）。
- 并发：c1/c4/c8，每格 3 reps；`temperature=0.0`；p50 取同格所有请求/rep 的中位。
- TPOT 定义：`(total_s - ttft_s) / (completion_tokens - 1)`；不是 total，也不是
  “1/总耗时”。短答 completion 只有 9–12 token，TPOT 噪声大；minutes 236 token
  是最可靠的单并发 TPOT 指标。
- 冷启动单独记录：第一个真实 c1/c4/c8 的墙钟，不混进 p50。
- 隔离：测试实例 `--skip-guard`，不写生产；不与其他 benchmark/会议共用 8002/18830。

## 3. Qwen4 结果

### 3.1 MTP 深度扫描（卡 5，0.80；3 reps，p50）

| 配置 | short c1 TTFT/total/tok/s | ctx4000 c1 | minutes c1 | MTP 接受率 |
|---|---|---|---|---|
| MTP1 | **0.213 / 0.319 / 76.0** | 0.215 / 0.343 / 85.9 | 0.216 / **2.783** / 90.4 | **96.9%** |
| MTP2 | 0.217 / 0.331 / 70.4 | **0.222 / 0.314 / 119.2** | **0.219 / 2.317** / 111.5 | 81.5% |
| MTP3 | 0.263 / 0.391 / 63.1 | 0.274 / 0.348 / 147.7 | 0.210 / 2.383 / 108.1 | 62.2% |

结论：MTP2 是单实例 host 默认；MTP1 只适合纯短问答；MTP3 不适合默认 Q&A。
生产 12:30 UTC 已切 MTP2，旧容器可回滚。

### 3.2 冷启动惰性捕获（真实产品风险）

每次新容器健康后，第一个真实请求仍会触发惰性图捕获/编译：

| 首个请求 | 实测墙钟 |
|---|---:|
| c1 短问答 | **49.0–49.6s** |
| c4（4 并发） | **5.05s**；无预热时 p50 4.798s、p90 7.832s |
| c8（8 并发） | **8.17–62.1s**（不同轮次/图数量差异） |
| c16/c32（在 c8 已热后） | 0.83–0.97s |

这不是 bench 自身 warmup 能覆盖的：`bench_llm` 的 warmup 与真实 prompt/批次
形状不同，之后第一个 c1 仍可能 49s。

**已验证的 warmup 顺序：c8 → c4 → c1。**

- c8 首次 62.13s，第二次 0.71s；
- c4 首次 0.49s（已被 c8 覆盖），第二次 0.48s；
- 之后 c1 TTFT **0.2228 / 0.2085 / 0.2150s**，控制组 **0.2145 / 0.2117 / 0.2130s**；
- 反序（先 c1 再 c4/c8）会把 c1 稳态推到 0.25–0.27s。

warmup 要使用与 `host/runner.py` 实际 system prompt 前缀一致的文本，最后跑 c1，
把 system prompt 留在 prefix cache；预热结束前用 c1 短问答确认稳态。

### 3.3 TPOT：static kernel（全量 capture，maxseq32）

配置：生产同参 + `ascend_compilation_config.enable_static_kernel=true`，
`FULL_DECODE_ONLY`，默认 capture。首次冷启动 **约 25 分钟**（18 decode + 18 draft
图，每图 static kernel 编译 30–62 个 kernel）。

| 场景 | 控制组 TTFT/total/TPOT | static TTFT/total/TPOT | TPOT 变化 |
|---|---:|---:|---:|
| short c1 | 0.2145 / 0.3300 / 14.44ms | 0.2186 / 0.3259 / **13.03ms** | **−9.8%** |
| ctx4000 c1 | 0.2117 / 0.3061 / 8.59ms | 0.2177 / 0.3030 / **7.78ms** | **−9.4%** |
| minutes c1 | 0.2130 / 2.3529 / 9.13ms | 0.2140 / 2.1584 / **8.29ms** | **−9.2%** |
| minutes c4 | 0.510 / 2.841 / 11.11ms | 0.441 / 2.627 / **10.52ms** | −5.3% |
| minutes c8 | 0.721 / 3.435 / 12.73ms | 0.723 / 3.234 / **12.16ms** | −4.5% |

逐 rep minutes TPOT：控制 9.13/9.05/9.14ms，static 8.29/8.21/8.29ms。
**static 只降 decode TPOT，不降 TTFT**；全量 cold start 25 分钟，生产必须先
预构建/持久化缓存。

### 3.4 TPOT：maxseq1 + 只 capture c1（已被产品否决）

配置：`--max-num-seqs 1`、`decode_cudagraph_capture_request_sizes=[1]`、
`max_decode_cudagraph_capture_requests=1`、`max_decode_cudagraph_capture_tokens=3`。
捕获 1 target decode + 1 draft prefill。

- 首次冷启动约 **8 分钟**；同容器 `docker restart` 到健康 **152s**；
- TPOT：short **12.94ms**、ctx **7.74ms**、minutes **8.24ms**（−9.7%～−10.4%）；
- 重启后 TPOT 13.28/7.94/8.43ms，仍低 8%～10%；
- 官方 LLM 门 `20261205_c1_static_gate` PASS（11 PASS / 0 FAIL）；
- **但 maxseq1 会让并发请求排队；用户明确“不允许单并发”，该方案作废。**

### 3.5 TPOT：maxseq8 + static（支持并发）

配置：`max-num-seqs=8`、`decode_cudagraph_capture_request_sizes=[1,2,4,8]`、
`max_decode_cudagraph_capture_requests=8`、`max_decode_cudagraph_capture_tokens=24`。
实际捕获 target 4 图、draft 4 图、decode 7 图；首次冷启动 **823s（13.7 分钟）**。

| 场景 | 并发 | 控制组 TTFT/TPOT | maxseq8 static TTFT/TPOT | TPOT 变化 |
|---|---:|---:|---:|---:|
| short | 1 | 0.214s / 14.44ms | 0.231s / **13.17ms** | **−8.8%** |
| ctx4000 | 1 | 0.212s / 8.59ms | 0.223s / **7.89ms** | **−8.1%** |
| minutes | 1 | 0.213s / 9.13ms | 0.222s / **8.41ms** | **−7.9%** |
| short | 4 | 4.798s* / 13.83ms* | 0.441s / **12.81ms** | −7% |
| short | 8 | 0.470s / 17.38ms | 0.444s / **17.04ms** | −2% |
| ctx4000 | 4 | 0.481s / 11.28ms | 0.423s / **11.06ms** | −2% |
| ctx4000 | 8 | 0.530s / 15.05ms | 0.542s / **14.62ms** | −2.9% |
| minutes | 4 | 0.510s / 11.11ms | 0.447s / **10.52ms** | −5.3% |
| minutes | 8 | 0.721s / 12.73ms | 0.731s / **12.16ms** | −4.5% |

\* 控制组 c4 含首次图捕获尖峰，TPOT 仅方向参考。

代价：c1 TTFT +7.8%（0.2145→0.2313s），ctx/minutes +4%～5%；仍低于官方
0.3105s 阈值，但对首字敏感体验是负向。支持 1/2/4/8 并发，不违反“不允许单并发”。

### 3.6 static 缓存与重建

- 同容器 `docker restart` 可复用 `/root/.cache` 中的 torch.compile/static 缓存；
  c1-only 实测 **152s** 到健康，decode 图 0.1s、draft 图 1.8s。
- **跨 `docker rm` 重建**：只挂 `/root/.cache` 时，torch.compile 能复用，但
  static run package 仍会重新编译（实测编译 start/success 再次出现）。必须同时
  持久化容器内 `/workspace/static_kernel_compile_outputs`，否则重建退化为冷启动
  （maxseq8 约 13.7 分钟，全量约 25 分钟）。

### 3.7 已排除的方向（不要重复）

| 方向 | 实测 | 结论 |
|---|---|---|
| `FULL_AND_PIECEWISE` + capture sizes | c1 TTFT +26%～31%；c4 p90 5.13s | 否决 |
| 关闭 `--async-scheduling` | c1 TTFT +31% | 保持开启 |
| `cpu_offload=false` | PLE host storage 19.074 GiB，加 26.43 GiB 权重放不进 0.90 预算 | 不可行 |
| 删 CPU length sync | 隔离实例打印全部条件为真，生产本来已跳过；profile 的 14 次同步是 async token 回读（约 7.5ms/step） | 无可再省 |
| 上游 cherry-pick | 截至该镜像版本无安全 Qwen4 性能 PR；#23576 已在镜像，#23997 在 FULL_DECODE_ONLY 仅噪声级，#24730 高风险，#24749 有 TP1 崩溃风险 | 不采用 |

### 3.8 Profiler 事实（2 请求 × 12 token）

- 28,996 个 kernel / 933ms；device busy 415ms（44.5%）；host API 473.6ms / 44,106 次调用。
- `aclrtSynchronizeEvent` 14 次 / 105.2ms，约 7.5ms/step；`aclmdlRIExecuteAsync` 仅 38 次，
  而 `launch` 7,812 次，说明 cudagraph 只覆盖部分 decode。
- top kernel：MatMulV2 96.8ms、GroupedMatmulSwigluQuant 61.5ms、TextGatedResidual 61.4ms。
- 冷启动：首个 short TTFT 49.8s、首个 c4 12.57s（未计 p50）；profile 自身 TTFT 0.348s
  比 bench 0.240s 高，占比可信，绝对值以 bench 为准。
- prefix cache：profile 内两次相同请求 hits=0；但生产累计
  `prefix_cache_hits_total/queries_total = 89,856/149,941 ≈ 60%`，该 trace 的 0 命中存疑。

## 4. TTS 测试方法

- 隔离 app：`/root/kunyu-8016`，8018，`cache_b2`（8 条固定台词 + 1 条故意
  miss），WAV `web/baseline/meeting.wav`，agenda 用 `20261205_ttsprofile_run1`。
- 生产依赖只读：8002、18830、18010；测试期间无其他 benchmark 连接。
- 指标：PCM 首非零、首词持续（20ms 帧 RMS≥0.01）、final→首声、first chunk、
  prebuffer flush、render 首片、>50/100ms 帧间隔、TTS supply（audio/wall）。
- TTS 探针请求体与 app 一致：`/v1/audio/speech`，`stream=true`，
  `stream_format=audio`，`initial_codec_chunk_frames=8`，`task_type=Base`。

## 5. TTS 结果

### 5.1 旧音色 `zh_female_ref1` 的 live 首声分解

run1 干净快样本（9 字 live 句 `联调验收定在周三。`）：

| 段 | 起止 | 耗时 |
|---|---|---:|
| ASR final → HOST say | 13:06:10.885 → 13:06:11.300 | 0.415s |
| say → TTS first chunk | 13:06:11.299 → 13:06:12.261 | **0.961s** |
| first chunk → 预缓冲 flush | 13:06:12.261 → 13:06:13.838 | **1.577s** |
| flush → render 首片完成 | 13:06:13.838 → 13:06:14.710 | **0.872s** |
| render → PCM 首非零 | 13:06:14.710 → 13:06:14.856 | 0.146s |
| PCM 首非零 → 首词持续 0.2s | 13:06:14.856 → 13:06:15.796 | **0.940s**（TTS 前导静音） |
| **final → PCM 首非零** | | **3.971s** |
| **final → 首词持续** | | **4.911s** |

12:43 慢样本（30 字 live 答案，8002 慢供给）：first chunk **4.264s**、
prebuffer flush **2.699s**、render **1.308s**、final→PCM 首非零 **9.385s**、
final→首词 **9.811s**；TTS supply **0.65x**。

### 5.2 8002 独立探针（旧音色 ref1）

- 干净窗口（13:02–13:03，8019 启动前）：30 字 6 次，first_chunk
  **0.870–0.978s**，wall 5.855–5.975s，audio 6.80–7.28s，supply **1.15–1.23x**。
- 有并发/排队（13:08 后，另一 agent 的 8019 E2E）：first_chunk 升到
  **1.5–4.0s**，部分 supply 0.22–0.95x；9 字短句甚至 3.74–3.96s /
  supply 0.22–0.31x。这不是模型回归，是 8002 排队/并发污染。
- 结论：8002 干净时首包约 0.9s、供给大于实时；live 首声慢主要来自排队/首包
  波动和预缓冲/render 固定段。

### 5.3 当前生产音色 `zh_meet_f03` 的直接探针

文本 9/33/62 字，16k 重采样后 20ms 帧 RMS≥0.01：

| 文本 | 时长 | 首个持续语音帧 | 首个非零样本 |
|---|---:|---:|---:|
| 9 字 | 2.08s | **0.04s** | 0.001s |
| 33 字 | 6.56s | **0.04s** | 0.001s |
| 62 字 | 8.64s | **0.04s** | 0.001s |

33 字 5 次干净窗口流式探针：first_chunk **0.91–1.00s**、supply **1.01–1.11x**
（0.94/0.91/0.92/0.91/1.00s）。**f03 句首静音只有约 40ms**，所以 live 首静音
裁剪对当前生产音色几乎没有收益。

### 5.4 prebuffer 2.5 vs 2.0（f03，8018）

同一 live 句、同一 cache_b2、8002 干净窗口：

| 配置 | first chunk | flush audio | waited/first sound | trimmed |
|---|---:|---:|---:|---:|
| prebuffer 2.5 + trim 0 | 0.97s | **3.92s** | **3.57s** | 0 |
| prebuffer 2.0 + trim 0 | 0.95s | **3.92s** | **3.58s** | 0 |

原因：8002 后续音频块约 3.9s 才到，阈值在块边界才检查；2.0 与 2.5 落在同一个
块里，**prebuffer 2.0 对当前 TTS 分块无效，保持 2.5**。

### 5.5 live 首静音裁剪（ref1 离线 + f03 E2E）

补丁：`/root/kunyu-tts-trim-20261205/omnitts_trim.patch`，默认关闭，
`OMNI_TTS_TRIM_LEAD_SILENCE=1` 才启用；20ms 帧、RMS 0.01、保留 20ms 前卷、
最多裁 1.2s；只裁句首。

ref1 探针 9 条：裁掉 **0.14–0.80s**，均值 0.54、中位 0.58；首 20ms 帧有声时间
0.16–0.82s → 0.02s；9/9 输出为原音频精确后缀、能量突变帧保留。长句有效预缓冲
从 2.56s 降到 1.90–2.06s，慢供给 0.65x 下长句可能更早欠载。

f03 E2E：`trimmed` 只有 **0.06s**（E2E 一轮）；trim on/off 的 first sound 分别为
4.41s / 8.09s，但对应 first chunk 1.33s / 3.34s，差异主要来自 8002 首包，不能
归因裁剪。结论：**当前 f03 不启用 trim；补丁只保留给换回长静音音色时评估。**

## 6. 证据路径

- Qwen4：
  - `/root/kunyu-8016/deploy/docs/{LLM-UPSTREAM-CHERRY-20261205.md,LLM-PROFILE-20261205.md,QWEN4-MTP-SCAN-20261205.md,QWEN4-10X-ASSESSMENT.md,LLM-TUNING-20261205.md}`
  - `/tmp/bench_skip_control.json`、`bench_fullgraph.json`、`bench_noasync.json`、
    `bench_static.json`、`bench_static_c1.json`、`bench_static_c1_restart.json`、
    `bench_static_c8.json`
  - gate `tests/baseline/gates/20261205_123752.GATE.md`（生产 MTP2）；
    `20261205_c1_static_gate.GATE.md`（c1-only 候选，已因单并发否决）
- TTS：
  - `/root/kunyu-8016/deploy/docs/TTS-PROFILE-20261205.md`、`TTS-TRIM-20261205.md`
  - `/root/kunyu-tts-trim-20261205/{RESULTS.md,omnitts_trim.patch,raw/}`
  - `/tmp/e2e-trim-on2/`、`/tmp/e2e-trim-off/`、`/tmp/e2e-pre25/`、`/tmp/e2e-pre20/`
    （`result.json` 含逐帧 PCM；应用日志含 first chunk/flush/trimmed）
- 归档包：
  - `/root/kunyu-backups-20261205-llm-tts-tuning.tar.gz`
    sha256 `ea4471c004fb5e6e45ba18198e4a0e507b9ed6017aa408ab645f0cea426fdfcc`
  - `/root/kunyu-backups-20261205-tpot-multi.tar.gz`
    sha256 `8e2a25c3afe9b4bff83396dde6ae79f74df4ec71b142968add98721cbe748607`

## 7. 复现命令（隔离环境）

```bash
# Qwen4 bench（卡 5/18012 测试实例；生产 18010 不动）
cd /root/kunyu-8016
./venv/bin/python optimization/llm/bench_llm.py \
  --base-url http://127.0.0.1:18012/v1 --model qwen4-opt \
  --label my_test --out /tmp/bench_my.json --skip-guard

# TTS 8002 短探针（干净窗口）
# 请求体：voice=zh_meet_f03, task_type=Base, stream=true,
# stream_format=audio, initial_codec_chunk_frames=8

# TTS live E2E（8018，cache_b2）
cd /root/kunyu-8016
./venv/bin/python tests/tools/run_host_scenario.py \
  --server https://127.0.0.1:8018 --wav web/baseline/meeting.wav \
  --agenda meeting_host/gates/20261205_ttsprofile_run1/e2e/agenda.json \
  --meeting-id host-baseline-v1 --out /tmp/e2e_my --pcm-timing
```

## 8. 限制与不要误读

1. 所有 p50 是 3 reps 的统计，主机 load/其他 NPU 负载会带来 ±5%～10% 波动；
   c4 的 p50 常被首次惰性捕获污染，必须同时看 p90/首次值。
2. MTP 扫描用 0.80 显存，其余 TPOT 表用 0.90；不要把两张表混成同一基线。
3. static 全量/ maxseq8 的冷启动是 **首次构建成本**；同容器重启可复用缓存，
   跨 `docker rm` 必须持久化 `/root/.cache` + `/workspace/static_kernel_compile_outputs`。
4. `max-num-seqs=1` 的 TPOT 最低，但不符合“不允许单并发”，仅保留实验记录。
5. 生产 TTS 当前音色是 `zh_meet_f03`，而组件门/旧 TTS profile 的探针基线是
   `zh_female_ref1`；两套音色的首静音/时长/首包不可互换。8002 音色库状态会变，
   复用前先 `GET /v1/audio/voices`。
6. 测试时 `zh_female_ref1` 不在 8002 已注册列表，8016 测试树仍指向它，曾导致
    live TTS HTTP 400 并回退 Kuntai；这不是生产 8010 的问题，生产用 f03。
7. 没有做真实 Windows 麦克风/系统音频、60 分钟会议长稳、真实 LED/PA；不要把
    bench/E2E 数据当成现场验收。
