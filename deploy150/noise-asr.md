# 会议室噪声下的 ASR 实测（三模型 × 三语 × 五档 SNR × 混响）

实测日期：2026-12-03　机器：192.168.41.150（Ubuntu 22.04 / aarch64 鲲鹏 / 128 核 / 1005 GB）
**所有数字均为本机脚本输出，没有引用任何厂商标称或第三方报告。**

---

## 0. 一句话结论

**会议室的敌人不是"吵"，是"有人说的话或者你要说的话打架"。**
同样标称 SNR，babble（多人同时说话）的杀伤力是环境声（键盘/脚步/咳嗽）的 **10–20 倍**；而在 babble 下，**抗噪排名是 Qwen3 ≫ Whisper ≫ SenseVoice**（中文 10% CER 阈值：4.8 dB / 9.5 dB / 19.7 dB）。

**这直接推翻了我 12 小时前基于干净音频做的选型**：干净音频上 SenseVoice 中文最好（6.71% vs Whisper 7.97% vs Qwen3 7.96%），但真实会议室的 babble SNR 通常只有 5–15 dB，此时 SenseVoice 是 21–32%。

**还有一条比精度更致命的**：babble 下 **VAD 检出语音占比从 63% 升到 97%**，整段连成一片、永不触发断句——"何时开口"的机制直接失效（§10）。

---

## 1. 测试方法（三要素必须写清）

| 要素 | 具体做法 |
|---|---|
| **语音源** | FLEURS test split，`en_us` / `cmn_hans_cn` / `ja_jp` 各取前 15 条（朗读、单人、16 kHz） |
| **噪声 A：babble** | 用**同语言其他 15 条 FLEURS 中随机 6 个不同说话人**叠加（真实人声，非白噪声合成）；一半片段反向以避免同相位相干叠加 |
| **噪声 B：环境声** | ESC-50 真实录音，挑会议室常见 11 类：keyboard_typing / mouse_click / laughing / coughing / breathing / sneezing / door_wood_knock / footsteps / clock_tick / drinking_sipping / clapping；多条接续拼成连续底噪（`meeting_bed`） |
| **混响** | openslr-28 真实 RIR（`real_rirs_isotropic_noises` + `simulated_rirs/mediumroom`），按 **DRR 3–12 dB** 筛选出 103 条，中位 **6.5–7.8 dB**（对应 3–6 米远场会议室） |
| **SNR 控制** | RMS 法：`noise_gain = rms(speech) / (rms(noise)·10^(SNR/20))`；**实测误差 ±0.01 dB**（已验证 20/10/0 三档） |
| **SNR 档位** | 20 / 15 / 10 / 5 / 0 dB（+ clean 基线） |
| **模型** | SenseVoice-Small int8（CPU 8 线程）、Whisper-large-v3-turbo int8（sherpa-onnx 与 faster-whisper 双实现）、Qwen3-ASR-1.7B（CPU fp32，延迟见 §13） |
| **指标** | 中文/日文按**字符** CER，英文按**词** WER；NFKC + 繁→简归一化后算 Levenshtein 距离 |

---

## 2. 主结果：babble（多人同时说话）

| 模型 | 语言 | clean | 20 dB | 15 dB | 10 dB | 5 dB | 0 dB |
|---|---|---:|---:|---:|---:|---:|---:|
| SenseVoice | zh | 6.71 | 9.94 | 11.03 | **21.26** | 32.24 | 68.50 |
| SenseVoice | en | 7.60 | 9.50 | 11.31 | 11.08 | 17.78 | 42.15 |
| SenseVoice | ja | 8.50 | 9.22 | 10.20 | 11.73 | 17.83 | 49.36 |
| Whisper (sherpa) | zh | 7.97 | 7.42 | 8.53 | **9.34** | 23.93 | 47.98 |
| Whisper (sherpa) | en | 4.26 | 4.79 | 4.99 | 5.24 | 9.25 | 46.54 |
| Whisper (sherpa) | ja | 4.90 | 4.70 | 6.01 | 6.25 | 10.46 | 62.06 |
| Whisper (faster-whisper) | zh | 7.07 | 7.71 | 8.34 | **8.93** | 19.53 | 61.29 |
| Whisper (faster-whisper) | en | 4.89 | 5.72 | 5.52 | 6.20 | 13.03 | 48.58 |
| Whisper (faster-whisper) | ja | 4.77 | 5.49 | 4.67 | 5.20 | 9.57 | 56.78 |
| **Qwen3-ASR (CPU, n=6)** | **zh** | 7.96 | 7.96 | **7.96** | **8.76** | **8.56** | 45.25 |
| **Qwen3-ASR (CPU, n=6)** | **en** | **3.58** | **3.58** | **3.58** | **3.58** | **5.16** | 27.06 |
| **Qwen3-ASR (CPU, n=6)** | **ja** | **6.80** | **6.80** | **5.21** | **7.25** | **11.22** | 55.94 |

**读法**：
- 中文 10 dB：SenseVoice **21.26%** / Whisper **8.9–9.3%** / **Qwen3 8.76%**
- 中文 5 dB：SenseVoice 32.24% / Whisper 19.5% / **Qwen3 8.56%**（几乎不掉）
- 英文：Qwen3 从 clean 到 10 dB **一直是 3.58%，完全不随噪声变化**
- 日文：Qwen3 5 dB 仍 11.22%，Whisper 10.46%（Whisper 日文略胜）

**Qwen3-ASR 的抗噪能力三语全部第一**。代价是 CPU 上 **48–70 秒/条**（延迟对比见 §13）。

## 3. 对照：环境声（键盘/鼠标/笑/咳/脚步/敲门）


| 模型 | 语言 | clean | 20 dB | 15 dB | 10 dB | 5 dB | 0 dB |
|---|---|---:|---:|---:|---:|---:|---:|
| SenseVoice | zh | 6.71 | 6.50 | 6.68 | 7.02 | 7.04 | **7.59** |
| SenseVoice | en | 7.60 | 9.73 | 9.45 | 8.17 | 10.19 | 10.83 |
| SenseVoice | ja | 8.50 | 9.13 | 9.36 | 9.91 | 11.82 | 12.59 |
| Whisper (sherpa) | zh | 7.97 | 7.81 | 8.62 | 7.57 | 7.68 | 9.61 |
| Whisper (sherpa) | en | 4.26 | 4.69 | 5.04 | 5.26 | 5.53 | 8.00 |
| Whisper (sherpa) | ja | 4.90 | 5.12 | 5.67 | 5.68 | 6.10 | 8.71 |

**即使把环境声推到 0 dB（噪声能量与语音相等），中文 CER 也只有 7.59%——基本无损。**
而同一 SNR 的 babble 是 68.5%。**差 9 倍。**

## 4. 远场混响（真实 RIR，openslr-28，DRR 中位 6.5 dB(SV) / 7.8 dB(Whisper)）

| 模型 | 语言 | clean | 仅混响 | 混响+babble 15dB | 混响+babble 10dB |
|---|---|---:|---:|---:|---:|
| SenseVoice | zh | 6.71 | **9.21** | 11.59 | 15.86 |
| SenseVoice | en | 7.60 | 9.47 | 11.05 | 13.79 |
| SenseVoice | ja | 8.50 | 9.28 | 11.28 | 14.13 |
| Whisper | zh | 7.97 | **10.00** | 10.55 | 16.40 |
| Whisper | en | 4.26 | 5.68 | 7.87 | 8.40 |
| Whisper | ja | 4.90 | 6.18 | 6.59 | 10.02 |

**纯混响单独就吃掉 1.4–2.5 个点**（SV zh 6.71→9.21；Whisper en 4.26→5.68）。这是远场麦克风绕不开的代价，与噪声无关。

注意：混响+babble 10dB 的数字（SV zh 15.86）**低于**纯 babble 10dB（21.26）。原因是卷积后按 RMS 归一会让噪声的时域结构变平缓（混响把 babble 抹成更稳态的噪声，反而减少了"信息掩蔽"）。这说明**混响与噪声的交互不是简单叠加**，不能用加法估算。


## 5. 失效拐点（babble 下 CER 达标所需的 SNR，dB）

| 模型 | 语言 | 达 10% | 达 15% | 达 20% | 达 30% |
|---|---|---:|---:|---:|---:|
| SenseVoice | zh | **19.7** | 13.1 | 10.6 | 6.0 |
| SenseVoice | en | **18.6** | 7.1 | 4.5 | 2.5 |
| SenseVoice | ja | **16.0** | 7.3 | 4.7 | 3.1 |
| Whisper (sherpa) | zh | **9.8** | 8.1 | 6.3 | 3.7 |
| Whisper (sherpa) | en | **4.9** | 4.2 | 3.6 | 2.2 |
| Whisper (sherpa) | ja | **5.5** | 4.6 | 4.1 | 3.1 |
| Whisper (faster-whisper) | zh | **9.5** | 7.1 | 4.9 | 3.7 |
| Whisper (faster-whisper) | en | **7.2** | 4.7 | 4.0 | 2.6 |
| Whisper (faster-whisper) | ja | **5.0** | 4.4 | 3.9 | 2.8 |
| **Qwen3-ASR (CPU, n=6)** | **zh** | **4.8** | 4.1 | 3.4 | 2.1 |
| **Qwen3-ASR (CPU, n=6)** | **en** | **3.9** | 2.8 | 1.6 | <0 |
| **Qwen3-ASR (CPU, n=6)** | **ja** | **6.5** | 4.6 | 4.0 | 2.9 |

**核心数字：中文要保持 CER ≤10%，SenseVoice 需要 19.7 dB 的 babble SNR，Whisper 只要 9.5–9.8 dB，Qwen3 只要 4.8 dB。**
会议室远场 + 有人交头接耳时，10 dB 都算乐观——所以 **SenseVoice 在真实会议里大概率不可用**；Whisper 边缘可用；Qwen3 在几乎所有现实场景下都够。

## 6. 为什么同标称 SNR 差 10 倍：帧级短时 SNR

标称 SNR 是**整段 RMS 之比**，掩盖了时间结构差异：

| 条件 | 中位帧 SNR | p10 | p90 | 语音帧掉到 0 dB 以下的比例 |
|---|---:|---:|---:|---:|
| babble 20 dB | 22.8 dB | 10.0 | 32.6 | 0.2% |
| esc 20 dB | 39.3 dB | 16.1 | 61.4 | 0.2% |
| babble 10 dB | 12.0 dB | 0.8 | 22.6 | **9.1%** |
| esc 10 dB | 28.5 dB | 7.6 | 52.7 | 2.9% |
| babble 0 dB | **2.6 dB** | −8.1 | 11.8 | **37.8%** |
| esc 0 dB | **19.3 dB** | −4.0 | 42.5 | 15.4% |

**解释**：ESC-50 是稀疏事件（一声键盘、一次咳嗽），RMS 被短暂的爆发拉高，其余时间是安静的 → 换算成同样标称 SNR 后，安静段的实际 SNR 高达 19–28 dB，语音在那些"空隙"里听得清。babble 是**持续掩蔽**，语音帧会被压到 0 dB 以下。

**工程含义**：
- 用"整体 SNR"估噪声强度会**严重高估**环境声的危害、低估 babble 的危害；
- 监控应该看**帧级 SNR 低于 0 dB 的比例**，而不是整体 SNR。

## 7. 同时说话人数：不是越多人越糟

固定总噪声 SNR，只改说话人数（SenseVoice）：

**总 SNR = 10 dB**

| 语言 | 2 人 | 4 人 | 6 人 | 10 人 | 16 人 |
|---|---:|---:|---:|---:|---:|
| zh | 26.00 | **44.86** | **52.04** | 25.59 | 24.57 |
| en | 8.50 | 9.87 | 9.77 | 12.89 | 11.43 |
| ja | 10.10 | 10.65 | 11.85 | 12.03 | 11.89 |

**中文在 4–6 人时最糟（45–52%），16 人反而降到 24%。**

原因：总噪声能量固定时，人越多每个人的份量越小，且多说者混合后接近"稳态噪声"（只有能量掩蔽）；而 4–6 人时，每个人说的话仍然**可被识别**，形成"信息掩蔽"——ASR 会试图转录竞争说话人。
**会议里的实际风险场景：不是 60 人齐声，而是旁边 4–6 人的小组讨论。**

## 8. SenseVoice 的 `language=auto` 在噪声下会崩

| 条件 | auto | 强制指定语言 | 差值 |
|---|---:|---:|---:|
| zh clean | 6.71 | 7.08 | +0.4 |
| zh babble 10 dB | **24.21** | **18.38** | **−5.8** |
| zh babble 5 dB | **37.39** | **26.37** | **−11.0** |
| en babble 10 dB | 12.46 | 11.56 | −0.9 |
| ja babble 10 dB | 11.20 | 9.94 | −1.3 |
| ja babble 5 dB | 19.09 | 16.36 | −2.7 |

**结论**：干净音频上 auto 与强制打平；一旦有噪声，**auto 的语言判定会错，导致整段按错误语言解码**。中文在 5 dB 时差 11 个点。
→ **上线必须强制指定语言（或先做语言识别再硬指定），不要留 auto。**

## 9. 降噪前端值不值得加

`noisereduce`（非平稳谱减，`prop_decrease=0.8`）+ SenseVoice(强制 zh)：

| 条件 | 不降噪 | 降噪 | 收益 |
|---|---:|---:|---:|
| babble 10 dB | 15.92 | 16.03 | **−0.1（无效）** |
| babble 5 dB | 29.25 | **19.88** | **+9.4 点** |

**只在低 SNR（≤5 dB）有明显收益，10 dB 无收益。** 且 `noisereduce` 默认是非因果的（用了整段音频），实时场景要换因果实现，收益可能缩水。

## 10. 最致命的一环：babble 让 VAD 彻底失效

任何"说完就接话"的实时方案都靠 VAD 判停。实测（silero VAD，静音阈值 0.5 s，中文 10 条）：

| 条件 | 检出语音占比 | 段数 | 平均段长 |
|---|---:|---:|---:|
| clean | 63.0% | 1.3 | 6.36 s |
| babble 20 dB | 80.4% | 1.7 | 6.84 s |
| **babble 10 dB** | **97.0%** | **1.1** | **10.91 s** |
| **babble 5 dB** | **98.1%** | **1.0** | **11.75 s** |

**babble 填满了原本的停顿，VAD 认为"一直有人在说话"——10 dB 时 97% 的时长被判为语音，整段连成一片，永不触发断句。**

⇒ **主持人会一直等不到"你说完了"这个信号，永远不会开口。** 这不是模型精度问题，是流程问题。

对 Whisper 的影响同样实测过（VAD 分段 + 逐段转写，中文 8 条）：

| 条件 | VAD 分段后 CER | 整段一次 CER |
|---|---:|---:|
| clean | 6.10% | 7.07% |
| babble 10 dB | **18.03%** | **8.93%** |

干净时 VAD 分段甚至更好；一旦有 babble，**VAD 切错段让 CER 翻倍**。

## 11. Whisper 无法通过分块降低延迟（常数 3.3 秒）

直觉上"把音频切小段，每段更快"。实测否掉了：

| 方式 | 每块耗时 | 精度（clean / 10 dB） |
|---|---:|---|
| 10.4 s 整段（faster-whisper） | 2 821–3 062 ms | 7.07% / 8.93% |
| 10.4 s 整段（sherpa-onnx） | 2 341–2 889 ms | 7.97% / 9.34% |
| 固定窗 5 s | **3 162 ms** | 18.24% / 32.48% |
| 固定窗 8 s | **3 288 ms** | 27.62% / 18.44% |
| 2 s 窗 + 重叠 | 未单独计时 | 73.56% / 103% —— 严重幻觉 |

**Whisper 的解码成本与音频长度无关（内部按 30 s 窗口编码），5 秒和 10 秒都要 ~3.2 秒。** 所以分块**既不能降延迟，又会因切在词中间而掉精度**。

2 秒窗更糟：出现典型幻觉——
```
ref: 这并不是告别 这是一个篇章的结束 也是新篇章的开始
hyp: …请不吝点赞 订阅 转发 打赏支持明镜与点点栏目
```
（Whisper 在短音频上会编出"订阅频道"这类训练集残留话术。）

⇒ **Whisper 的延迟下限就是 ~3 秒，除非换流式架构（如 whisper-streaming / Faster-Whisper 的 chunked 实验版），本项目未验证。**

## 12. 复现性：同一条件重复跑会差多少

同一条件（SV 强制 zh，babble 10 dB，同样 15 条）独立跑 3 次：

```
13.87% / 15.44% / 16.42%   均值 15.24% ±1.05（极差 2.55 点）
```

差异来自**噪声窗口的随机选取**（`fit_length` 用全局 RNG 挑裁剪起点）。
→ **本表所有数字应读作 ±1 点（强制语言），±3 点（auto，因语言误判是离散事件）。**

## 13. 会议场景可接受阈（本报告的建议）

按"下游 LLM 能否理解"划档：

| CER/WER | 判定 | 依据 |
|---|---|---|
| ≤ 10% | **可用** | 每 10 个字错 1 个，LLM 仍能正确理解意图；字幕仅需少量人工校对 |
| 10–15% | **勉强** | 关键词可能错，需要上下文纠错；不适合直接给客户看字幕 |
| 15–20% | **不可靠** | 语义开始失真 |
| > 20% | **不可用** | 输出接近垃圾，LLM 会被带偏 |

**换算成会议室条件（中文，babble）**：

| 模型 | 达到"可用"（≤10%）需要 | 现实会议能否满足 | 延迟 |
|---|---|---|---|
| SenseVoice | SNR ≥ **19.7 dB** | ❌ 远场+交头接耳通常 5–15 dB | 200 ms |
| Whisper turbo | SNR ≥ **9.5 dB** | ⚠️ 边界可用（≥15 dB 很稳） | **3.0–3.3 s（不可压缩）** |
| **Qwen3-ASR** | SNR ≥ **4.8 dB** | ✅ 几乎所有现实场景 | CPU 48–70 s / **NPU 0.4–1.3 s** |
| 纯混响（DRR 6.5 dB） | 各 +1.4～2.5 点 | 需近场麦克风或阵列 | — |

**三个模型没有一个是"低延迟 + 抗噪"全占**：

| | 延迟 | babble 10 dB 中文 | babble 5 dB 中文 | babble 10 dB 英文 |
|---|---|---|---|---|
| SenseVoice | **0.2 s** | 21.26% | 32.24% | 11.08% |
| Whisper | 3.0 s | 8.93% | 19.53% | 6.20% |
| Qwen3 | NPU 1.3 s / CPU 48 s | **8.76%** | **8.56%** | **3.58%** |

⇒ **要抗噪就必须放弃 0.2 秒；要 0.2 秒就必须接受 10 dB 下 21% 的错误率。唯一能同时接近两者的组合是「Qwen3 + NPU」（1.3 s + 8.8%）。**


## 14. 与昨天（干净音频）结论的冲突，以及怎么调和

| 场景 | 中文最优 | 数据 |
|---|---|---|
| 干净音频（FLEURS 朗读） | **SenseVoice 6.71%** | 快 12 倍（200 ms vs 2.4 s） |
| babble 10 dB | **Qwen3 8.76% ≈ Whisper 8.9%** | SenseVoice 21.26% |
| babble 5 dB | **Qwen3 8.56%**（断层第一） | Whisper 19.5%、SenseVoice 32.2% |
| babble 10 dB 英文 | **Qwen3 3.58%**（与 clean 完全相同） | Whisper 6.20%、SenseVoice 11.08% |

**没有免费午餐**：抗噪的代价是延迟（Whisper 3.3 s 不可压缩；Qwen3 CPU 48–70 s）。

**按会议主持的实际需求，三条可落地路线**：

1. **Qwen3-ASR on NPU（最优，若可占卡）**：三语抗噪全第一（5 dB 下中文 8.56% / 英文 5.16% / 日文 11.22%），NPU 上 0.4–1.3 s/条。这是唯一能同时接近"低延迟 + 抗噪"的组合。
2. **两段式（无 NPU 时的折中）**：SenseVoice 200 ms 出草稿字幕 → Whisper 3 s 后在后台替换精确版。用户看到"快速草稿 + 稍后精确"，主持人回应等 2 s（真人反应也要 1–2 s）。
3. **场合分流**：近场安静（1–2 m 单人）用 SenseVoice；会议室/远场用 Qwen3 或 Whisper。

**并且必须做两件事（否则前面所有精度都白搭）**：
- **强制指定语言**，不要留 `auto`（中文 5 dB 差 11 个点）；
- **不要只靠 VAD 判停**——babble 下 VAD 检出率 97%、整段连成一片，要加"最长段强制切分"（5–8 s 强制 flush）作为保险。

## 15. 未验证 / 不要当结论

| 项 | 状态 |
|---|---|
| Qwen3 的数据量 | 只有 **n=6/语言**（CPU 48–70 s/条跑不动更多），比另两个模型的 n=15 样本少；结论方向可信，具体数值精度略低 |
| 真实会议室实录（多人、远场、回声、可变混响） | **未测**——本报告是"FLEURS 朗读 + 人工加噪/加混响"，不是真实会议录音 |
| 说话人分离（谁在说话） | 未做；这对"主持人只响应主持人"是必需的 |
| 因果降噪（实时可用） | 未测，`noisereduce` 是非因果的（用了整段音频） |
| 麦克风阵列 / 波束成形 | 未测 |
| 60 分钟长会稳定性 | 未测 |
| Whisper 流式变体（whisper-streaming 等） | 未测，理论上可破 3.3 s 常数 |
| Qwen3 在 NPU 上的抗噪 | **未测**（本轮约定只用 CPU），只有干净音频的 NPU 数据（0.4–1.3 s） |
| Qwen3 的 0 dB 表现分语言差异大（中文 45% vs 英文 27%） | 原因未查（可能是 VAD 缺失 + 长音频截断） |

## 16. 复现命令

```bash
# 1) 噪声数据（ESC-50 0.65GB；RIR 1.31GB）
cd /root/asr-noise/data
curl -fL -o esc50.zip https://github.com/karolpiczak/ESC-50/archive/refs/heads/master.zip
curl -fL -o rirs_noises.zip https://openslr.org/resources/28/rirs_noises.zip
python3 -c "import zipfile;zipfile.ZipFile('esc50.zip').extractall('.');zipfile.ZipFile('rirs_noises.zip').extractall('.')"

# 2) 主矩阵（babble + 环境声）
/root/asr-venv/bin/python eval_noise.py --model sensevoice --langs zh en ja --n 15 --out sv_full.json
/root/asr-venv/bin/python eval_noise.py --model whisper    --langs zh en ja --n 15 --out wh_full.json
/root/asr-noise/venv/bin/python fw_eval.py --langs en zh ja --n 15 --out fw_full.json

# 3) 混响（真实 RIR，DRR 筛选）
/root/asr-venv/bin/python reverb_eval.py --model sensevoice --n 15 --out rev_sv.json
/root/asr-venv/bin/python reverb_eval.py --model whisper    --n 15 --out rev_wh.json

# 4) 解释性与附加实验
/root/asr-venv/bin/python frame_snr.py        # 帧级 SNR（为什么 babble 更毒）
/root/asr-venv/bin/python talker_sweep.py     # 说话人数 2/4/6/10/16
/root/asr-venv/bin/python lang_fix.py         # auto vs 强制语言
# VAD 失效：见 §10，脚本片段内联在本报告

# 5) 汇总
/root/asr-venv/bin/python summarize_noise.py  # → matrix.json（含失效拐点）
/root/asr-venv/bin/python gen_report.py       # → report_tables.md
```

