# NPU 切分 / 多模型共卡调研（2026-12-04）

> 结论先行：**910B4 硬件/驱动支持 vNPU，但按当前模型尺寸，vNPU 不能把 render/35B LLM 塞进一张卡；full 生产栈仍需 4 张 NPU。**
> 本文件只记录实测/命令输出；未做的运行验证明确标注。

## 1. 150 上的实际能力（卡 7 只读查询）

```bash
npu-smi info -t vnpu-mode -i 7
# vnpu-mode : docker

npu-smi info -t template-info -i 7
# vir10_3c_32g   10 AICore / 32GB
# vir05_1c_16g    5 AICore / 16GB

npu-smi info -t info-vnpu -i 7 -c 0
# AICORE 20/20, Memory 60/64GB, AICPU 6/6, VPC 9/9 ...
# Total number of vnpu: 0
```

- 910B4 一张卡物理资源约 **20 AICore / 64GB HBM**；vNPU 模板实际可用显存约 **30GB（32GB 模板）**，整卡约 4GB 被系统占用（`info-vnpu` 显示 60/64GB）。
- 可创建例如：
  - 2× `vir10_3c_32g`（20 AICore / 64GB）
  - 1×10/32 + 2×5/16（20 AICore / 64GB）
  - 4× `vir05_1c_16g`（20 AICore / 64GB）
- `npu-smi set -t create-vnpu -i <card> -c 0 -f <template> -v <id>`；`destroy-vnpu` 反向；`vnpu-cfg-recover` 当前 `Enable`（重启会恢复配置，必须显式销毁）。
- **容器映射**：创建后宿主机出现 `/dev/vdavinci<vNPU_ID>`；本机没有 Ascend Docker Runtime，原生 Docker 需要 `--device=/dev/vdavinci<ID>:/dev/davinci<N>`，并设 `ASCEND_RT_VISIBLE_DEVICES=<N>`。7 号卡 vNPU ID 范围是 `[212,227]`（`card*16+100`）。
- 一个推理服务只能绑定一个 vNPU，不能两个模型共享同一 vNPU。
- 创建前目标卡必须无进程；`reset-vnpu` 官方警告可能 hang/异常复位。当前 8 张卡都有业务，不能安全切分。

> **没有在卡 7 创建 vNPU**：卡 7 上是他人 TTS sweep `tts-sweep-seqs4`（18816，HBM 24.5GB，AICore 86–100%），且 `/tmp/npu7.lock` 被占；不是独占卡。创建/销毁 vNPU 需要卡空闲且属于我们，不能擅自动。

## 2. 当前模型/显存账

| 模型 | 实测/估算 HBM | 能否放进 32GB vNPU | 能否放进 16GB vNPU |
|---|---:|---|---|
| MuseTalk render（卡 6 稳态） | **约 39–42GB**（长跑；加载态约 7.2GB，随请求涨到 39–42） | ❌ | ❌ |
| Qwen3-TTS（卡 2 生产） | **约 21.7–25GB**（权重3.64GiB+KV14.58GiB；默认 util 0.3） | ✅（有 7–10GB 余量） | ❌ |
| Qwen3-TTS（卡 7 测试实例；受他人服务干扰） | 约 44GB | ❌ | ❌ |
| qwen35b（TP2，每卡） | **约 52–55GB** | ❌ | ❌ |
| Qwen3-ASR-1.7B（NPU 兜底） | 约 5GB | ✅ | ✅ |
| SenseVoice ASR | CPU | — | — |

关键：**render 稳态 39–42GB > 32GB 模板上限；qwen35b 55GB > 32GB 模板上限**。vNPU 不是“把 64GB 卡切成两个仍能跑大模型”的银弹。

## 3. 能/不能的组合

| 组合 | 结论 |
|---|---|
| render + TTS 放同一张 **物理卡**（不切 vNPU） | **不稳定**：render 稳态 39.1 + TTS 21.7 + 固定 3.35 ≈ 64.1GB；render 长跑 40.9 时 ≈65.9GB，超过 64GB；且 render 突发会把 TTS 首包拖慢。**不建议生产** |
| render 放 vNPU + TTS 放另一个 vNPU | ❌ render 39–42GB > 32GB |
| qwen35b 放 vNPU | ❌ 单卡 55GB > 32GB；TP2 必须两张物理卡 |
| TTS + Qwen3-ASR 放一张卡的两个 vNPU | 理论可行（30+16GB，10+5 AICore）；但 ASR 主链路是 CPU SenseVoice，收益有限 |
| 2 个 TTS 放一张卡（2×30GB 实际可用） | 理论可行，用于多会议并发 TTS；算力各 10 AICore，需实测延迟 |
| TTS + MinerU/小模型（32+16/32GB） | TTS 21.7GB 放 30GB 实例；MinerU 需确认 ≤16/30GB；这是 KB 场景最值得做的共卡 |

## 4. 卡数结论

| 场景 | NPU 卡 |
|---|---:|
| full 当前模型（render 1 + TTS 1 + qwen35b TP2） | **4** |
| full + Qwen3-ASR NPU 兜底 | 5（或把 TTS+ASR 塞一张 vNPU 卡，理论 4；未验证） |
| 蓝绿并行 full | 8 |
| 只做 TTS+ASR 共卡 | 可省 1 张，但 ASR 本来 CPU，不解决主栈 |
| render+TTS 物理共卡（不切 vNPU） | 显存 64.1–65.9GB，已到/超 64GB，且算力争用；**不建议** |

## 5. 容器/vLLM 限制（待官方/实测确认）

- vNPU 设备如何映射到容器：`npu-smi info -m`、`/dev/davinci*` vs vNPU 设备名；`ASCEND_RT_VISIBLE_DEVICES` 是否接受 vNPU ID，需要在**独占卡**上实测。
- vLLM-Ascend 对 vNPU 的支持没有在 150 上验证；vLLM 可能只接受物理卡 ID。
- TTS vLLM 的 HBM 预留（gpu-memory-utilization）和双 stage 行为使“显存够”不等于“能共卡”；必须用真实 TTS 启动 + 并发测试。
- 生产不建议直接改；先在 4 卡蓝绿机的空闲卡上做：
  1. 创建 2×32GB vNPU；
  2. 容器内跑 TTS 和一个小模型；
  3. 测首包/RTF/并发；
  4. 失败则 `destroy-vnpu` 回滚。

## 6. 官方/社区证据（交叉核对）

- 华为 MindCluster 模板表：910B4-1（Atlas A2 推理 20 核）只有 `vir10_3c_32g`、`vir05_1c_16g`；**官方明确“对算力需求较大的大模型任务，不支持使用昇腾虚拟化实例”**。  
  https://github.com/Ascend/mind-cluster/blob/master/docs/zh/scheduling/04_usage/02_virtual_instance/00_virtual_instance_with_hdk/03_virtualization_templates.md  
  https://github.com/Ascend/mind-cluster/blob/master/docs/zh/scheduling/04_usage/02_virtual_instance/00_virtual_instance_with_hdk/02_application_scenarios_solutions.md
- 静态 vNPU 容器：`ASCEND_VISIBLE_DEVICES=100`、`ASCEND_RUNTIME_OPTIONS=VIRTUAL`，需要 Ascend Docker Runtime；本机没有该 runtime，且当前是 systemd 裸进程，不能直接按官方容器方式使用。  
  https://github.com/Ascend/mind-cluster/blob/master/docs/zh/scheduling/04_usage/02_virtual_instance/00_virtual_instance_with_hdk/04_static_vnpu_scheduling/02_mounting_vnpu_static.md
- 官方另一条 **vCANN-RT 软切分**（时分复用、可设 AICore %/HBM MB）只支持 **K8s + Volcano + Ascend Device Plugin + Ascend Docker Runtime**，且**推理任务、串行下发、一个容器一个 NPU**；当前 systemd 栈不适用。  
  https://github.com/Ascend/mind-cluster/blob/master/docs/zh/scheduling/04_usage/02_virtual_instance/01_virtual_instance_with_vcann_rt/00_description.md
- vLLM-Ascend 整数卡多实例：v0.18+ 有工程案例，但**无官方文档承诺**；须严格预算 `gpu-memory-utilization` 总和 <1-初始显存占比，并设 `PYTORCH_NPU_ALLOC_CONF=expandable_segments:True`；同 vNPU 内多实例不支持。  
  https://github.com/vllm-project/vllm-ascend/issues/5707  
  https://github.com/vllm-project/vllm-ascend/issues/8621
- vLLM-Ascend 在 vNPU/软切分 + `CUDAGraphMode.PIECEWISE` 不支持，需 eager/调整图模式。  
  https://docs.vllm.ai/projects/ascend/en/v0.18.0/user_guide/feature_guide/graph_mode.html
- Qwen3-TTS 官方支持矩阵写 Ascend 910B3，未逐型号列 910B4；本项目 910B4 属于自验证。  
  https://docs.vllm.ai/projects/vllm-omni/en/latest/models/supported_models/
- MuseTalk 官方只面向 NVIDIA/CUDA；150 的 NPU 版是自研移植，性能和显存无官方保证。  
  https://github.com/TMElyralab/MuseTalk

## 7. 当前建议

- **不要为了省卡把 render/LLM 塞进 vNPU**：尺寸不匹配，且官方明确大模型任务不支持 vNPU；TTS+render 同卡实测 42.4+21.2≈63.6GB、仅 1.9GB 余量，AICore 77% vs 41%，不可行。
- **vCANN-RT 软切分**是官方更灵活的共卡方式，但要 K8s/Volcano/Device Plugin，且只支持推理、串行下发；当前 systemd 部署不适用，除非整体迁移 K8s。
- 如果目标是“多会议并发”，优先用 vNPU 做 **2×TTS**（一卡两路）或 **TTS+Qwen3-ASR**，而不是动 render/35B。
- 如果目标是“生产少一张卡”，唯一现实路径是 **render+TTS 物理共卡**（不切 vNPU）或换小 LLM；两者都必须先在独占卡实测，当前未验证。
- 全栈生产仍按 **4 张 NPU** 规划；蓝绿 **8 张**。
