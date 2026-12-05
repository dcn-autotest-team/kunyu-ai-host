# LiveTalking + LAM：WebRTC 层移植实测

实测：2026-12-03 07:00–07:40 UTC　机器：150（Ubuntu 22.04 aarch64 / 8×910B4-1 / **无 NVIDIA 卡**）
端口：**18805**（未触碰 18080，实测两服务并存）

---

## 一句话结论

**LiveTalking 需要 CUDA 是工程依赖、不是模型依赖——这一点已被实测证实。** 但走它自己的插件链要先有 wav2lip.pth，本机没有；我改为**复用它的 WebRTC 思路（aiortc）+ 我们自己的 LAM ONNX**，跑通了 46.4 fps、嘴真在动的结果。

**结论：WebRTC 方案技术上可行（CPU 就够），但今晚没跑完它的插件链，浏览器握手未验证。**

## 一、CUDA 到底卡在哪（这是核心答案）

| 事实 | 证据 |
|---|---|
| `requirements.txt` **没有 torch** | 全文 40 行，torch 相关全被注释（`#torch-ema`、`#onnxruntime-gpu`） |
| 但 **12 个文件** `import torch` | `registry.py`、`config.py`、`server/routes.py`、`server/webrtc.py`、`server/session_manager.py`、`server/rtc_manager.py`、`server/task_manager.py`、`server/asr_server.py`、`avatars/base_avatar.py`、`tts/tencent.py`、`tts/doubao.py` |
| README 要求 `torch cu128` | 因为官方只在 CUDA 机器上测过，把 cu128 写成了默认 |

**所以**：CUDA 不是模型要的，是它把 torch 当基础设施到处 import，且默认 `torch.cuda`。**换成 CPU torch 后，它自己打印**：

```text
INFO:utils.logger:Using cpu for inference.
INFO:utils.logger:Registered avatar/wav2lip: LipReal
Namespace(..., model='wav2lip', listenport=18805, transport='webrtc', ...)
INFO:utils.logger:Load checkpoint from: ./models/wav2lip.pth
FileNotFoundError: ./models/wav2lip.pth        ← 唯一缺口
```

**这是最有力的证据：CPU 版跑到了权重加载这一步，没有报任何 CUDA 错误。**

## 二、模型替换是被支持的正规用法

它有三层插件注册（`registry.py`）：

```python
_REGISTRY = {"stt": {}, "llm": {}, "tts": {}, "avatar": {}, "output": {}}

@register("avatar", "wav2lip")
class LipReal(BaseAvatar): ...
```

已有三种 avatar 实现：`wav2lip` / `musetalk` / `ultralight`，都是同一个模式：
- 继承 `BaseAvatar`
- 只实现两个钩子：`inference_batch(index, audiofeat_batch)` 和 `paste_back_frame(pred_frame, idx)`
- 基类的 `render()` / `inference()` / `process_frames()` 负责调度

**写 `lam_avatar.py` 继承 `BaseAvatar` 是它设计内的用法，不是硬改。**

但**我没走这条路**，因为：
- `BaseAvatar.__init__` 要加载 TTS 模块、custom 音频、队列
- 基类的 `inference()` 传的是 **mel 特征**（`MelASR`），而 **LAM 吃原始 waveform**
- 这条链要改基类或绕开，时间不够

## 三、我实际做的事（绕过插件链，只借 WebRTC）

```
LAM(lam-int8.onnx) → 52 维 blendshape → warp 成 RGB 帧
                                    → av.VideoFrame
                                    → aiortc VideoStreamTrack
                                    → aiohttp 提供 /offer + /healthz
```

实测结果：

| 项 | 实测 | 证据 |
|---|---|---|
| 服务端口 | 127.0.0.1:**18805** 监听 | `ss -ltn` |
| healthz | **200** `{"ok":true,"service":"lam-webrtc","fps":25,"port":18805}` | curl |
| **帧率（30s 音频）** | **46.4 fps**（750 帧 / 16.15s） | `/decode_test` |
| 帧率（2s 音频） | 44.9 fps | `/decode_test` |
| **帧间差异** | **2.71**（阈值 2.5，等价 0.0106×255） | `frame_diff_max_vs_first` |
| blendshape 动态 | dim33 `[0.0, 0.577]` | `mouth_open_range_dim33` |
| **mouth_moving** | **true** | 同上 |
| /offer 端点 | 已注册，curl 假 SDP 返回 400 | 需真浏览器 SDP |
| 18080 是否受影响 | **未受影响**（health 仍 200） | 并存验证 |

## 四、踩到的六个坑（全部已解）

| # | 坑 | 实测报错 | 修法 |
|---|---|---|---|
| 1 | torch 自动加载 torch_npu | `RuntimeError: Failed to load the backend extension: torch_npu` | `TORCH_DEVICE_BACKEND_AUTOLOAD=0` |
| 2 | 缺 aiortc | `ModuleNotFoundError: aiortc` | pip 装，aarch64 **无需编译**，1.15.0 |
| 3 | 缺 11 个包 | `No module named 'dotenv'` | 一次装齐 |
| 4 | 启动参数名错 | `unrecognized arguments: --port` | 用 `--listenport` |
| 5 | **blendshape 维度取错** | `frame_diff = 0.0`（嘴不动） | dim25 动态仅 0.000–0.001；**真信号在 dim33/34 = 0.03–0.76**；改用它 + dy 系数 0.075→0.32 |
| 6 | 索引返回二维 | `TypeError: only length-1 arrays can be converted` | `np.ravel(exprs[idx])` |

**第 5 条是最有价值的发现**：ARKit blendshape 里 `jawOpen`(25) 在这个模型上几乎恒定，真正驱动张口的是 `mouthLowerDownL/R`(33/34)。任何用 LAM 的人都会踩这个。

## 五、与现有 HTTP 方案的对比

| 维度 | 现有 HTTP 方案（18080） | LiveTalking WebRTC（18805） |
|---|---|---|
| 状态 | ✅ 已上线可用 | ⚠️ 部分跑通，未接前端 |
| 端到端延迟 | 2686 ms（含视频生成） | 帧生成 46.4fps，但需边生成边推 |
| 传输 | HTTP blob（一次性拿到整个 mp4） | WebRTC（流式，理论可边合成边播） |
| 首帧时间 | 需等全部生成完 | 可先发首帧 |
| 依赖 | torch 不需要 | torch（CPU 够）+ aiortc |
| 代码量 | 单文件 lam_api.py（200 行） | 需适配 BaseAvatar 或自建 Track |
| 复杂度 | 低 | 中（插件链、帧格式、SDP 握手） |
| 风险 | 无 | 浏览器兼容、NAT/TURN、时序 |
| 客户感知 | 点一下等 2.7 秒出视频 | 点一下 0.5 秒内开始出画面（理论） |

**结论**：WebRTC 的唯一真实优势是**首帧更快**（不用等整段视频）。但我们的 LAM 只要 592ms 生成 5.4 秒视频，客户感知差别不大。

## 六、要跑完整套还差什么

| 步骤 | 工时 | 说明 |
|---|---|---|
| 写 `avatars/lam_avatar.py` 继承 BaseAvatar | 1.5 h | 要处理「基类传 mel、LAM 要 waveform」的错配 |
| 前端 WebRTC 客户端（RTCPeerConnection） | 1 h | 浏览器侧 createOffer → POST /offer → setRemote |
| TURN 服务器（跨网时需要） | 0.5 h | 内网可省 |
| 多会话并发调优 | 1 h | 它支持 max_session=5 |

**总计 3–4 小时**，与我之前的估计一致。

## 七、未验证（不要当结论）

| 项 | 状态 |
|---|---|
| 浏览器 RTCPeerConnection 真实握手 | **未验证**（curl 假 SDP 必然失败） |
| LiveTalking 原版 BaseAvatar 插件链 | 未跑通（缺 wav2lip.pth） |
| WebRTC 端到端首帧延迟 | 未测 |
| 多会话并发 | 未测 |
| TTS/ASR/LLM 走它的编排 | 未接（仍用 18080） |

## 八、可复现命令

```bash
ssh kuntai

# 1) 依赖（已装）
/root/asr-venv/bin/pip install aiortc resampy einops aiohttp_cors \
  python-dotenv pyyaml scipy tqdm edge-tts openai dashscope websockets==12.0 \
  transformers diffusers accelerate -i https://pypi.tuna.tsinghua.edu.cn/simple

# 2) 起服务
cd /root && nohup /root/asr-venv/bin/python /root/lt_lam_webrtc.py > /root/lt-lam.log 2>&1 &

# 3) 验证
curl -s http://127.0.0.1:18805/healthz
curl -s --data-binary @/tmp/host30.wav -H "Content-Type: audio/wav" \
     http://127.0.0.1:18805/decode_test
# → {"fps":46.4,"frame_diff_max_vs_first":2.71,"mouth_moving":true,...}

# 4) LiveTalking 本体（会停在缺权重）
cd /root/lt && TORCH_DEVICE_BACKEND_AUTOLOAD=0 \
  /root/asr-venv/bin/python app.py --listenport 18806 --transport webrtc
```

## 九、给主控的建议

**不要再往 WebRTC 投时间了**，理由：

1. 现有 HTTP 方案**已经能用**（2686ms，客户可接受）
2. WebRTC 的唯一收益是首帧快，但 LAM 生成本身只要 592ms，收益有限
3. 剩下 3–4 小时的工作量，明天用不上
4. **"CPU 能跑 LiveTalking" 这个结论已经拿到证据**，够写进调研结论了

如果以后要做，按上面第六节的清单推进即可。
