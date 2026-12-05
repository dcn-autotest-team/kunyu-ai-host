# 4 卡容量规划：实时会议 + 知识库/RAG/MinerU

> 目标：在 **4 张 910B4** 上继续保证实时会议（render + TTS + LLM），同时给知识库、RAG、MinerU 文档解析留出空间。
> 结论：**不要把 KB/RAG/MinerU 都塞进 4 张实时卡；按“实时/非实时”分层。**

## 1. 负载分层

| 负载 | 实时性 | 建议位置 | 卡 |
|---|---|---|---|
| WebRTC app / 主持编排 | 实时 | CPU | 0 |
| SenseVoice ASR | 近实时 | CPU | 0 |
| MuseTalk render | 实时（口型） | NPU，独占 | 1 |
| Qwen3-TTS | 实时（首包） | NPU，1 卡（可 vNPU 32GB） | 1 |
| qwen35b 主持 LLM | 实时（回答） | NPU，TP2 | 2 |
| Embedding（bge-m3 等） | 查询时 | **CPU / ONNX** | 0 |
| Rerank（bge-reranker 等） | 查询时 | **CPU / ONNX** | 0 |
| 向量库（Milvus/Qdrant） | 查询时 | CPU + 内存/磁盘 | 0 |
| MinerU（PDF/文档解析） | **离线批量** | CPU，或 TTS 卡的 16GB vNPU；会议中不跑 | 0/共享 |
| 百度千帆/文心商业 API | 查询时 | 外网 API | 0 |
| 第二个会议 | — | 需要第二张 render + TTS | +2 |

## 2. 推荐 4 卡布局

```text
卡 0：MuseTalk render（独占；稳态 39–42GB，别切 vNPU）
卡 1：Qwen3-TTS（21.7–25GB）
      └ 可选 vNPU：32GB 给 TTS + 16GB 给 MinerU/ASR（10+5 AICore）
卡 2：qwen35b TP2 rank0（约 55GB）
卡 3：qwen35b TP2 rank1（约 55GB）
CPU：app、SenseVoice、embedding/rerank、向量库、MinerU 兜底、百度 API 网关
```

- **实时主栈仍占 4 张 NPU**：render 1 + TTS 1 + LLM TP2。
- **KB/RAG 默认不占 NPU**：embedding/rerank 用 CPU（128 核），向量库 CPU，MinerU 离线批量。
- 如果 MinerU 必须本地 NPU：在卡 1 上做 **vNPU 10/32（TTS，实际可用约30GB）+ 5/16（MinerU）**；MinerU 若 >16GB，改 **10/32 + 10/32**，TTS 21.7GB、MinerU ≤30GB。vNPU 容器要映射 `/dev/vdavinci<ID>` → 容器 `/dev/davinciN`，`ASCEND_RT_VISIBLE_DEVICES=N`；本机无 Ascend Docker Runtime，必须原生 Docker；vLLM 对 vNPU 的兼容尚未实测，先别上生产。
- 如果百度商业 API 承担 RAG/LLM：卡 2/3 可释放给第二场会议或本地 RAG 模型；本地 35B 保留为兜底时不能同时释放。
- **render 不能共享**：vNPU 模板最大 32GB，render 39–42GB 放不进去；render 是单会话瓶颈。

## 3. 三种可选路线

### A. 本地优先（推荐先做）
- 4 卡保持现状；KB/RAG 全走 CPU；MinerU 离线 CPU，或卡 1 的 16GB vNPU。
- 百度 API 只做可选兜底/非敏感问答。
- 优点：实时链路不变；缺点：MinerU CPU 慢，文档入库不是秒级。

### B. 商业 API 优先
- 主持答案/RAG 生成走百度千帆/文心商业 API；本地 35B 只做兜底或离线。
- 卡 2/3 可空出：一张给第二 render，一张给 MinerU/embedding/本地小模型；但两场会议需要两张 render，仍至少 4 卡。
- 风险：网络/合规/成本；断网时体验下降。

### C. vNPU 共卡（实验）
- 卡 1：TTS 32GB + MinerU/ASR 16GB；卡 2/3 LLM；卡 0 render。
- 或卡 1：2×32GB 两个 TTS，支持两场会议 TTS；render 仍需两张。
- 必须先验证：vNPU 设备如何进容器、vLLM 是否接受 vNPU ID、TTS/MinerU 并发延迟。
- 未验证前不要作为交付方案。

## 4. 直接回答“4 张卡怎么办”

- **单场会议 + KB/RAG/MinerU（非实时）**：4 张够。KB/RAG 放 CPU/外网；MinerU 离线。
- **单场会议 + 所有模型都本地实时并发**：4 张不够；要么加卡，要么把 MinerU/RAG 挪走/降级。
- **两场会议同时**：至少需要 2 张 render + 2 路 TTS + LLM（TP2），即 5–6 张；vNPU 只能省 TTS，省不了 render。
- **想省到 3 张**：唯一现实路径是 35B 改 TP1 单卡（43–46GB，吞吐未验证）或换小 LLM/外部 LLM；否则不行。
- **vNPU 不要把 render/35B 切进去**：32GB 模板装不下 39–42GB render / 55GB LLM。

## 5. 建议的实施顺序

1. 先做 **KB/RAG CPU 侧**：embedding/rerank/vector DB、MinerU CPU 批量；不占 NPU。
2. 接 **百度商业 API**做可选路由/兜底；记录断网降级。
3. 演示后找维护窗口，测 **卡 1 vNPU TTS+MinerU**（16GB 是否够、TTS 首包/并发）。
4. 若 MinerU 16GB 不够：MinerU 回 CPU/离线上传；不要动 render/LLM 卡。
5. 只有确认 TP1 35B 吞吐可接受，才考虑把 full 压到 3 卡；否则 4 卡是底线。

## 6. 证据与边界

- vNPU 模板：`vir10_3c_32g`（10 AICore/32GB）、`vir05_1c_16g`（5/16）；`vnpu-mode: docker`。
- render 稳态 39–42GB；TTS 21.7–25GB；qwen35b 每卡约 55GB；TTS+render 64.1–65.9GB，已到/超 64GB。
- 卡 7 当前有他人 TTS sweep（18816，24.5GB），不是独占卡；vNPU/共卡测试需等锁释放。
- vNPU 容器映射/vLLM 兼容未在本机验证；官方明确**大模型任务不支持 vNPU**，且静态 vNPU 需要 Ascend Docker Runtime（本机没有）；当前 systemd 裸进程不适用。
- TTS+render 同卡实测约 63.6GB/64GB、仅 1.9GB 余量，AICore TTS 77% + render 41%，不可行；继续分卡。
- 若要软切分共卡，官方路径是 **vCANN-RT + K8s/Volcano/Device Plugin**，只支持推理、串行下发；当前架构不适用。
