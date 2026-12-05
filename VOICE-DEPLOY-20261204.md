# 语音改造交付说明（2026-12-04）

## 一、改了什么

| 项 | 改前 | 改后 | 收益 |
|---|---|---|---|
| **ASR** | whisper（进程内），**1165.8 ms**，识别「一三季度营收增长了」 | 走 18800 SenseVoice，**55 ms**，识别「**第三季度营收增长了多少？**」 | **快 21 倍 + 识别正确** |
| **TTS** | 进程内 vits-zh-ll（5 个固定音色，**不能克隆**） | Qwen3-TTS vLLM（8002，`omnitts`），**支持克隆 + 按名字选音色** | 新增克隆能力 |
| **音色管理页** | 无 | `/static/voice.html`（已连接、2 个音色、克隆/删除/合成/下载） | 可自助管音色 |
| **主操作台入口** | 无 | 顶部「音色管理（克隆 / 选择音色）」按钮 + 当前 TTS 后端显示 | 一键进入 |

## 二、怎么访问

**方式 A（带 SSH 隧道，和以前一样）**
```powershell
ssh -N -L 18080:127.0.0.1:18080 kuntai
```
浏览器打开 `http://localhost:18080`
- 操作台 → 顶部「音色管理」
- 或直接 `http://localhost:18080/static/voice.html`

**方式 B（直连 IP，无需隧道）**
浏览器打开 `http://192.168.41.150:18080`
（我把前端 API base 从硬编码 `localhost:18080` 改成了同源，两种方式都能用）

## 三、实测数据

### ASR（`/api/asr`）
```json
{"text":"第三季度营收增长了多少？","audio_sec":2.06,"asr_ms":55.0,"asr_backend":"qwen3-npu"}
```
- 55 ms（走 18800 SenseVoice CPU，实测 RTF 0.0273）
- 对比：whisper 1165.8 ms、18810 Qwen3-ASR 295 ms（且识别错）

### TTS（`/api/tts`）
```http
POST /api/tts {"text":"会议安排在明天下午三点半。","voice":"zh_female_ref1"}
→ 200  122924 bytes
X-TTS-Backend: omnitts   X-TTS-Voice: zh_female_ref1   X-TTS-RTF: 2.58
```

### 音色管理（`/api/tts/voices` 与 `/v1/audio/*` 代理）
```json
{"voices":["zh_female_ref1","zh_test_low"],
 "uploaded_voices":[{"name":"zh_female_ref1","ref_text":"然而在这方面申根区有点像一个国家",
                     "speaker_description":"种子女声·纯中文","file_size":128684,...}]}
```

## 四、代码改动（全部可回滚）

| 文件 | 改动 | 备份 |
|---|---|---|
| `/root/host-svc/app.py` | +`TTS_BACKEND` 环境变量分支（照抄现有 `ASR_BACKEND` 写法）；+`_omni_tts_synth()`；`api_tts` 加 omnitts 分支；+`/api/tts/voices` GET/POST/DELETE；+`/v1/audio/{path}` 透明代理；health 加 `tts_backend` | `app.py.bak.0035-pre-omnitts`、`app.py.bak.0040-pre-proxy` |
| `/root/host-svc/static/index.html` | 顶部加「音色管理」入口 + 当前 TTS 显示；`AV` 改为同源 | `.bak.0041`、`.bak.0042` |
| `/root/host-svc/static/voice.html` | 新增（由 `web/tts/index.html` 派生，5 处修复 + 同源地址） | — |

### 启动命令（现网就是这么跑的）
```bash
cd /root/host-svc
HOST_ASR=qwen3 \
HOST_QWEN_ASR=http://127.0.0.1:18800 \
HOST_TTS=omnitts \
HOST_OMNI_TTS=http://127.0.0.1:8002 \
setsid nohup /root/asr-venv/bin/python -m uvicorn app:app \
  --host 0.0.0.0 --port 18080 --log-level warning > serve-best.log 2>&1 &
```

### 回滚
```bash
# 回到 vits（不能克隆但快）
HOST_TTS=local bash /root/hostctl.sh status   # 或去掉 HOST_TTS 变量重启
# 回到 whisper ASR
去掉 HOST_ASR=qwen3 即可
# 整体回代码
cp /root/host-svc/app.py.bak.0035-pre-omnitts /root/host-svc/app.py && 重启
```

## 五、依赖服务（都是 150 本机）

| 端口 | 服务 | 角色 |
|---|---|---|
| **18080** | `/root/host-svc`（FastAPI） | 主链路（ASR/LLM/TTS/渲染） |
| **18800** | `/root/asr-service/server.py` | ASR（SenseVoice int8 CPU，55 ms） |
| **18900** | `/root/llm-local-svc/server.py` | 本地 LLM（Qwen3-0.6B） |
| **8002** | `prod-tts` 容器（Qwen3-TTS vLLM） | TTS（克隆 + 音色 + 语气指令），**必须活着** |
| 18802 | MeloTTS（旧） | 未使用，保留可回滚 |
| 18803 / 18810 | Qwen3-TTS 兼容层 / Qwen3-ASR vLLM | 备选 |

## 六、克隆音色使用要求（踩过的坑，务必遵守）

1. **参考音 3–5 秒、纯中文、单人、无背景音**。用带英文数字的 7.3 秒素材当参考音，实测 `SDK` 被念成 `a g k`、RTF 从 1.7 飙到 3.02。
2. **`ref_text` 必须与音频一字不差**（不要加空格）。否则模型会把自己 prompt 的台词念进输出（CosyVoice3 上实测过这个现象）。
3. **任务类型必须是 `Base`**（Base 权重不支持 CustomVoice，选了也不克隆）。
4. 合成页的**超时已放到 30 秒**（默认 5 秒会被前端自己掐断，单句实测 4.9–9.0 秒）。

## 七、已知限制

1. **TTS 单卡只扛约 1 路并发**：4 路并行时首包从 0.7 s 掉到 22 s。会议单人主持够用，多人同时说话会排队。
2. **TTS 非流式整句 5.8–8.1 s**：实时性靠 `stream=true` 流式（首包 0.7 s），但 `/api/tts` 是整包返回，所以接口耗时仍是整句时间。
3. **`SDK` / `API` 这类字母缩写会丢字母**（`API` 丢 I）。文案里建议转中文（`API→接口`、`SDK→开发套件`）。
4. **`asr_backend` 字段显示 `qwen3-npu`** 是代码里硬编码的标签（实际调的是 18800 SenseVoice），只是标签不准，不影响功能。
5. **音色存在容器内** `/root/.cache/vllm-omni/speakers/`：容器 `restart` 会保留，**容器 `rm` 重建会丢**，需用 `/root/prod/seed_voices.sh` 重灌。
