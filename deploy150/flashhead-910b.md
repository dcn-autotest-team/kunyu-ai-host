# SoulX-FlashHead-1.3B 在昇腾 910B 上跑通的评估

评估日期：2026-12-03　机器：192.168.41.150（Ubuntu 22.04 aarch64 / 8×910B4-1 / CANN 9.0.0 / 无 NVIDIA 卡）
耗时：88 分钟（超出 90 分钟约束前停止）

---

## 一句话结论

**`soulx-flashhead-1.3b` 在 OmniRT 里是"声明支持 Ascend，但没给安装路径"。** registry 的 manifest 写着 `"ascend": "supported"`，实际 `model_backends/` 目录里**根本没有 flashhead** —— 只有 flashtalk、longcat、musetalk、wav2lip、cosyvoice。

所以：**今晚在 150 上做不出真口型。** 现有 LAM 2D 方案（18080，首句 2.4–3.6s）仍是唯一可用路径。

## 二、精确阻塞（四条，每一条都有原文）

### 阻塞 1（硬）：没有 ascend runtime manifest

```bash
$ omnirt runtime install soulx-flashhead-1.3b --device ascend --dry-run
error: No runtime manifest found for 'soulx-flashhead-1.3b' on 'ascend'
```

`omnirt.runtime.manifest.manifest_path()` 的实现：

```python
candidates = [
    project_root() / "model_backends" / name / f"runtime.{device}.yaml",
    project_root() / "model_backends" / name / f"runtime.{device}_910b.yaml",
]
```

下载 OmniRT 源码后 `model_backends/` 实际内容：

```
cosyvoice  flashtalk  longcat_video_avatar  musetalk  wav2lip  README.md
```

**没有 flashhead。** 而 `omnirt models --tier core` 把 flashhead 列出来并标了 `"ascend": "supported"` —— 这是**声明与实现不一致**。

### 阻塞 2（中）：omnirt 只包装上游 repo，不下权重

源码 `src/omnirt/models/flashhead/pipeline.py:154`：

```python
script_path = runtime_config.repo_path / "generate_video.py"
```

`components.py:61`：

```python
def flashhead_setting(key, *, required=False):
    """Lookup order: OMNIRT_FLASHHEAD_<KEY> env -> configs/flashhead.yaml -> ~/.omnirt/flashhead.yaml"""
```

**omnirt 把 repo_path / ckpt_dir 作为必填参数**，自己不提供下载。所以要跑必须自己：
1. clone `Soul-AILab/SoulX-FlashHead`
2. 下 1.3B 权重
3. 装它的 requirements
4. 设 `OMNIRT_FLASHHEAD_REPO_PATH` / `OMNIRT_FLASHHEAD_CKPT_DIR`

### 阻塞 3（硬）：另外两个有 ascend manifest 的 audio2video 也不可用

| 模型 | 问题 |
|---|---|
| `flashtalk` | ckpt = `modelers.cn/Soul-AILab/SoulX-FlashTalk-14B`，**14B ≈ 28GB**（超 4GB 约束）；`nproc_per_node: 8`；要独立 `torch==2.7.1` + `torch-npu==2.7.1.post2`（与系统 2.10 冲突，需另建 venv） |
| `longcat_video_avatar` | `checkpoint_url:` **为空** —— 无权重来源 |

### 阻塞 4（低）：clone 被网络 reset

```
client_loop: send disconnect: Connection reset
/root/fh/SoulX-FlashHead 目录为空
```

### 阻塞 5（硬，最后确认）：1.3B 权重需登录，无法匿名获取

```bash
$ git ls-remote https://modelers.cn/Soul-AILab/SoulX-FlashHead-1.3B.git
fatal: could not read Username for 'https://modelers.cn': No such device or address
$ git ls-remote https://modelers.cn/Soul-AILab/SoulX-FlashHead.git
fatal: could not read Username for 'https://modelers.cn': No such device or address
```

页面 `curl` 返回 200，但 `<title>魔乐社区</title>` 是 SPA 的万能返回，**不代表仓库存在**。

**所以即使我自己 clone 上游 repo，也拿不到权重** —— 除非有魔乐社区的账号 token。

## 三、但有一件事做成了（对下次有用）
用**带 torch_npu 的 venv**，`--backend ascend` 是能通过的：

```bash
$ source /usr/local/Ascend/ascend-toolkit/set_env.sh
$ /root/asr-npu-venv/bin/pip install omnirt grpcio grpcio-tools
$ /root/asr-npu-venv/bin/python -m omnirt validate --model soulx-flashhead-1.3b \
    --task audio2video --image host.jpg --audio host30.wav --backend ascend

ok=true
resolved_backend=ascend
resolved_config={"device": "npu", "nproc_per_node": 4,
                 "npu_fusion_attention": true, "sample_steps": 2,
                 "model_type": "pro", "audio_encode_mode": "stream"}
```

**关键经验**：`omnirt` 必须装在**继承 torch_npu 的 venv** 里，否则报
`Ascend backend requested but torch_npu/NPU device is unavailable`（用 asr-venv 时就是这个错）。

## 四、FlashHead vs 现有 LAM 2D：诚实对比

| 维度 | LAM 2D（18080，已可用） | flashhead-1.3b（今晚状态） |
|---|---|---|
| 效果 | 下半脸 2D 形变，"照片在张嘴" | **未知**（没跑出来） |
| 帧率 | 451 fps 生成（2.2ms/帧） | **未知**（1.3B + 4 卡，理论 20–40fps） |
| 端到端 | 首句 2.4–3.6s | 未知 |
| 依赖 | onnxruntime + opencv，零额外 | torch-npu + 上游 repo + 1.3B 权重 + torchrun 4 卡 |
| 接入成本 | 0（已接 /api/say_video） | 2–3 小时（clone + 下权重 + 装依赖 + 调试） |
| 风险 | 无 | 高：昇腾适配是上游做的，omnirt 只转发，未验证 |

**即使 flashhead 跑通，也不保证比 LAM 好用**：1.3B 扩散模型在 4 卡上要跑到 25fps，按 FlashTalk 官方数据（8×H800 才 32fps，单卡 5fps）推算，**1.3B 的 4 卡很可能达不到 25fps**。

## 五、如果一定要在 150 上做真口型，三条路

| 路径 | 做什么 | 工时 | 风险 |
|---|---|---|---|
| **A** | clone `Soul-AILab/SoulX-FlashHead` + 下 1.3B 权重（modelers.cn）+ 装 `requirements` + 手设 `repo_path/ckpt_dir` 跑 `omnirt generate` | **2–3 h** | 中：上游是否真在 910B 验证过未知 |
| **B** | `flashtalk-14b`：28GB 权重 + 8 卡 + 独立 torch-npu 2.7.1 环境 | **4 h+** | 高：依赖冲突、NPU 内存、fps 极可能不达标 |
| **C** | 换一台 x86 + NVIDIA 跑 LiveTalking 原版 musetalk | 0（已有） | 零 |

**我的建议：今晚维持 LAM 2D（已可用）；真要真口型，C 是最省的，A 可以明天白天做。**

## 六、复现命令（下次直接从这开始）

```bash
ssh kuntai
source /usr/local/Ascend/ascend-toolkit/set_env.sh

# 已有：/root/fh/omnirt-src（OmniRT 源码，含 model_backends）
# 已有：/root/asr-npu-venv（torch 2.10.0+cpu + torch_npu 2.10.0 + omnirt）

# 1) 确认 manifest 缺失（这是根因，改不了）
omnirt runtime install soulx-flashhead-1.3b --device ascend --dry-run
#   -> No runtime manifest found

# 2) 唯一的替代：手动 clone + 权重 + env
cd /root/fh
curl -fsSL -o fh.tar.gz https://ghfast.top/https://github.com/Soul-AILab/SoulX-FlashHead/archive/refs/heads/main.tar.gz
tar -xzf fh.tar.gz && mv SoulX-FlashHead-main SoulX-FlashHead
# 权重从 modelers.cn: Soul-AILab/SoulX-FlashHead-1.3B（未验证是否存在）
export OMNIRT_FLASHHEAD_REPO_PATH=/root/fh/SoulX-FlashHead
export OMNIRT_FLASHHEAD_CKPT_DIR=/root/fh/weights/SoulX-FlashHead-1.3B
/root/asr-npu-venv/bin/python -m omnirt generate --model soulx-flashhead-1.3b \
  --task audio2video --backend ascend \
  --image /root/avatar-bench/faces/host.jpg --audio /tmp/host30.wav \
  --output-dir /root/fh/out
```

## 七、未验证的（明确列出）

- flashhead-1.3b 是否真能在 910B 上跑（未下权重）
- 真实 fps（未生成，无从测量）
- 帧间差异（未生成）
- NPU 显存占用（未加载模型）
- 上游 `SoulX-FlashHead` 的 `generate_video.py` 是否支持 `torch_npu`
- `modelers.cn` 上是否存在 1.3B 权重仓库

## 八、给主控的一句话

**OmniRT 的 "Ascend 支持" 在 audio2video 这一层是空的**：registry 声明 4 个模型支持 ascend，实际只有 2 个有 manifest，其中 1 个权重来源为空、1 个 28GB 超出预算。**flashhead 连 manifest 都没有。**

这个结论比"跑通了但慢"更有价值——它避免了明天再花 3 小时重走一遍。
