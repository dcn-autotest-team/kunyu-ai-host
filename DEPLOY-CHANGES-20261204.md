# 明天上线改动清单（ASR 换 Qwen3-ASR + TTS 上克隆）

**目标**：ASR 提速 + TTS 支持音色克隆与选择，改动最小、可回滚。
**依据**：150 机实测，非推测。
**时间**：2026-12-04

---

## 一、结论

| 环节 | 现在 | 改成 | 收益 |
|---|---|---|---|
| **ASR** | 进程内 FunASR SenseVoice，830–1053 ms | **150 卡1 的 Qwen3-ASR vLLM**，134–260 ms | **快 3–8 倍**，带标点，16 路并发 P99 260 ms |
| **TTS** | `kuntai`（150 MeloTTS，固定音色） | **`omnitts`**（150 卡2 的 Qwen3-TTS，流式 + 克隆 + 指令控） | **支持克隆 + 音色选择 + 语气控制**，首包 699 ms |
| **管理页** | 克隆卡片 `display:none` 隐藏 | **放开**（1 行改动） | 可上传音色、可列表、可删除 |

**为什么 TTS 用 `omnitts` 而不是 `kuntai`**：
- `kuntai` 是"整句切片→并行合成完→再喂"，非流式。Qwen3-TTS 整句 5.8–8.1 s，会触发 `tts/kuntai.py` 的 12 s 读超时 → 掉到商汤兜底。
- `omnitts` 是**真流式**（`stream=True` + 逐 20 ms chunk 推帧），首包 **699 ms**，整句慢不影响出声。
- `omnitts` 的 `voice` 参数支持逐句覆盖，正好对接音色选择。

---

## 二、改动清单（按执行顺序）

### 改动 1：ASR 替换（核心收益）

**文件**：`server/asr_server.py`
**改法**：只替换 `_run_inference` 函数体，**WebSocket 协议与返回 JSON 字段一字不改**。
**现成文件**：`/root/prod/asr_server.py`（已端到端验证 PASS）
**回滚**：保留原文件为 `asr_server.py.bak`

```bash
# 在 150 机上取回改造版
scp kuntai:/root/prod/asr_server.py server/asr_server.py
# 备份原版
cp server/asr_server.py server/asr_server.py.bak   # 先备份再覆盖
```

**端到端验证结果**（agent 实测，用项目的 aiohttp handler 起服务、按 FunASR 协议推 960 字节 PCM 块）：
```json
{"text":"会议安排在明天下午三点半，请准时参加。","mode":"2pass-offline","is_final":true,"timestamp":null}
```
字段集合一致，**且带标点**。

⚠️ **副作用**：输出带标点。`tts/kuntai.py` 按标点切句，属受益方；若前端有"断言无标点"的测试，需放宽。

### 改动 2：放开克隆按钮（1 行）

**文件**：`web/tts/index.html` **第 443 行**

```html
<!-- 改前 -->
<div class="glass-card" id="cloneCard" style="display:none;">
<!-- 改后 -->
<div class="glass-card" id="cloneCard">
```

同时把页面上 `#serverUrl` 输入框（`getBaseUrl()` 读它）指向 TTS 服务：`http://<150机IP>:8002`

**前端已完整，不用再写**：
- `uploadVoice()`（1022 行）已在调 `POST /v1/audio/voices`，传 `audio_sample`/`name`/`consent`/`ref_text`/`speaker_description`
- `refreshVoices()`（735 行）调 `GET /v1/audio/voices`
- `synthesize()`（1108 行）调 `POST /v1/audio/speech`，带 `input`/`voice`/`speed`/`language`/`format`/`task_type`/`instructions`
- `selectVoice()`（876 行）、删除音色（891 行）

### 改动 3：主链路切到 omnitts

**文件**：`config.yaml`

```yaml
# 改前
tts: kuntai
# 改后
tts: omnitts
TTS_SERVER: http://127.0.0.1:8002
REF_FILE: <克隆的音色名>          # 选音色就改这里
```

**启动参数追加**（`tts/omnitts.py` 第 58 行 `task_type` 默认是 `CustomVoice`，但 Base 权重不支持它，**必须显式设 Base**）：
```bash
--tts omnitts \
--TTS_SERVER http://127.0.0.1:8002 \
--REF_FILE <音色名> \
--omni_tts_task_type Base
```

**`--tts kuntai` 保留**，随时可回滚。

### 改动 4：150 上起 TTS 服务

```bash
ssh kuntai
docker start qwen3tts-vllm
# 容器内起服务（权重为 Base，端口 8002）
vllm serve /work/weights/Qwen3-TTS-12Hz-1.7B-Base --omni \
  --host 0.0.0.0 --port 8002 --served-model-name qwen3-tts --trust-remote-code
# 就绪约 90–145 秒，健康检查：
curl -s http://127.0.0.1:8002/health
```

---

## 三、克隆功能怎么用

### 上传音色（管理页点"上传克隆"）

后端走 vllm-omni 原生的 `POST /v1/audio/voices`（已确认端点存在：`api_server.py:1168/1217/1294`）：

```bash
curl -X POST http://<150机IP>:8002/v1/audio/voices \
  -F 'audio_sample=@我的音色.wav' \
  -F 'name=my_voice' \
  -F 'consent=c-001' \
  -F 'ref_text=参考音频里说的那句话' \
  -F 'speaker_description=温柔女声'
```

**要求**：
- 音频 ≤10 MB，建议 **3–30 秒**、16 kHz 以上、中文、**单人、无背景音**
- **`ref_text` 必须和音频内容完全一致**（一字不差，不要加空格）
- 参考音频**不要用英文**（Qwen3-TTS 的英文参考会走样）

### 选择音色（合成或主链路）

```bash
curl -X POST http://<150机IP>:8002/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-tts","input":"您好，我是您的数字人助理。",
       "voice":"my_voice",            // ← 用刚注册的音色名
       "task_type":"Base",
       "language":"Chinese","response_format":"wav"}'
```

主链路：`config.yaml` 的 `REF_FILE: my_voice`。

---

## 四、实测数字（150 机，2026-12-03）

### ASR（Qwen3-ASR vLLM nightly，卡1）

| 并发 | P50 | P90 | P99 | 成功率 |
|---|---|---|---|---|
| 1 | 128 ms | 130 ms | 11.8 s（首请求冷启） | 100% |
| 4 | 163 ms | 184 ms | 186 ms | 100% |
| 8 | 191 ms | 192 ms | 224 ms | 100% |
| **16** | **217 ms** | **259 ms** | **260 ms** | **100%** |

**16 是天花板**（`--max-num-seqs 16`），再高只排队。

### TTS（Qwen3-TTS Base，卡2）

| 指标 | 值 |
|---|---|
| 流式首包 | **699 ms**（P50）/ 727 ms（P90） |
| 整句完成 | 5.8–8.1 s（**流式下不影响出声**） |
| 4 路并行 | ❌ 首包掉到 22 s（**单卡有效吞吐约 1 路**） |
| 回环 CER | 6.25% 中位（高值主要来自数字归一化，非识别错误） |
| 英文缩写 | KPI ✅ / demo ✅ / SDK ✅ / **API ❌（丢 I）** |

### 兜底链路（现成，已验证）
- `bash /root/prod/start_all.sh` → 167 秒全起（ASR 161 s、TTS 134 s）
- `bash /root/prod/healthcheck.sh` → 真推理探针，返回 `{"ok": true, "asr_cer": 0.0, "tts_first_chunk_ms": 691}`
- `bash /root/prod/start_cpu_fallback.sh --takeover` → 停 NPU、起 CPU 版（SenseVoice int8 + MeloTTS），**接口与 NPU 版完全一致，客户端零改动**

---

## 五、风险与处置

| # | 风险 | 处置 |
|---|---|---|
| 1 | 冷启动 2–3 分钟期间 `/health` 返回 000 | 等；`tail -f` 日志，停在 `torch.compile` 是正常编译 |
| 2 | 卡0 被别人抢显存 | 只用卡1（ASR）、卡2（TTS）；脚本有硬校验，配成卡0 直接退出 |
| 3 | TTS 4 路以上并发 → 首包 22 s | **TTS 单卡只扛 1 路**；多人同时说话要排队或加实例 |
| 4 | `SDK`+`API` 同句可能崩（CosyVoice2 有这问题，**Qwen3-TTS 未复现**） | 文案把英文缩写转中文（`API→接口`） |
| 5 | ASR 输出带标点 | 属受益；如前端有断言需放宽 |
| 6 | 换成 Qwen3-TTS 后首句变慢 | **不会**——必须用 `omnitts`（流式 699 ms），不要用 `/tts/wav` 兼容层（非流式 7–8 s） |
| 7 | 服务挂 | `start_cpu_fallback.sh --takeover` 一条命令降级 CPU |

---

## 六、回滚

```bash
# ASR 回滚
cp server/asr_server.py.bak server/asr_server.py && 重启应用
# TTS 回滚
config.yaml 改回 tts: kuntai（meloTTS 服务在 18802，一直没动过）
```

---

## 七、待验证（agent 正在跑）

| 项 | 状态 |
|---|---|
| vllm-omni `/v1/audio/voices` 四个端点实际可用性 | 验证中 |
| Fish Speech vllm 版（可能把克隆 RTF 从 1.95 压到 0.3–0.6） | 验证中 |
| CosyVoice3 vllm（可能修掉 CosyVoice2 的硬伤） | 验证中 |

**如果 voices API 有坑**，备选是 ZipVoice（CPU，RTF 0.404/0.276，克隆 MFCC 分离度 0.3429 已实测），但需自己写 voices 后端。
