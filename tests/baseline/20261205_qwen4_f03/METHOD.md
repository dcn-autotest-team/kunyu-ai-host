# 基线方法与口径（2026-12-04）

## 测试集

- **端到端**：`web/baseline/meeting.wav`，166.4 秒，16 kHz 单声道，14 个参会人语句；清单 `web/baseline/meeting.json` 带逐句文本、起止时间与预期主持动作。
- **ASR**：从上述 WAV 按清单逐句切片（前后各 150 ms），共 14 段；另加一条 5.66 秒真实语音做“实时喂帧”测试。
- **TTS**：5 条真实主持词（开场 62 字、回答 33 字、换项 29 字、报时 14 字、收尾 32 字），每条 3 次。
- **LLM**：3 个真实主持问法（议程、资料问答、风险判断），每个 2 次；system prompt/context 与 `host/brain.py:_make_answer` 同源。
- **渲染**：TTS“回答”音频重采样到 16 kHz 后取 4 秒，1 次预热 + 3 次测量。

## 指标口径

- 统一报 **p50 / p90**，不取最快值。
- ASR：单请求墙钟延迟、RTF（延迟/音频时长）、CER（去标点/空白后字符级编辑距离）、实时喂帧的“最后一帧语音→final”。
- TTS：首字节、首个音频样本、预缓冲就绪（生产 `omni_tts_prebuffer_sec`）、整句完成、供给比（音频秒/墙钟秒）。供给比 < 1 表示服务生成慢于播放，长句会欠载。
- LLM：首 token（TTFT）、整段完成、输出 token/s。
- 渲染：`POST /render` 墙钟延迟、RTF、MP4 解码后的 fps/帧数。
- 端到端：`[HOST] say` → TTS 首声 → 首个渲染分块完成 = 主持人首声；ASR final → 主持动作入队 = 决策延迟；ASR final → 主持人首声 = 用户说完到主持人开口。

## 运行环境

150 主机（aarch64，8× Ascend 910B4），应用 `https://127.0.0.1:8010`；ASR 18800（CPU SenseVoice int8）、TTS 8002（Qwen3-TTS-1.7B-Base，Docker/vLLM Omni）、LLM 18010（qwen35b，TP=2，MTP 投机解码）、渲染 18830（MuseTalk，卡 6）。详见 `env.json`。

## 复现

```bash
cd /root/kunyu-app
# 全部（约 4 分钟，需空闲：先停掉页面会议）
venv/bin/python scripts/bench_baseline.py all --run <name>
# 单组件
venv/bin/python scripts/bench_baseline.py asr --run <name>
venv/bin/python scripts/bench_baseline.py tts  --run <name>
venv/bin/python scripts/bench_baseline.py llm  --run <name>
venv/bin/python scripts/bench_baseline.py render --run <name>
venv/bin/python scripts/bench_baseline.py e2e --run <name>
# 只重建汇总
venv/bin/python scripts/bench_report.py <name>
```

大文件（E2E 录音、日志、TTS WAV）在 `meeting_host/baseline/<name>/`，不随代码同步。

## 注意

- 端到端测试不能被其他页面/会议同时操作；`server_log` 中出现 `Rejecting offer` 或 WAV 未跑完即 `runner stopped` 的轮次作废。
- ASR 的 CER 主要是数字格式差异（“百分之八十”→“80%”），不是识别错字；其余 13 段 CER=0。
- TTS 供给比会随服务负载波动；对比优化时必须用同一批文本、同一时段、机器空闲。

## 口径补充（E2E）

- `meeting.json` 的 `end` 含句子尾部静音，所以 `e2e.json` 里 `asr.final_latency_s` 可能出现负值；它只用于把转写对齐到清单段，**不作为 ASR 延迟指标**。ASR 延迟以 `asr.json` 的 `streaming_vad.last_voice_to_final_s`（0.73s）为准。
- E2E 进行中如果出现 `Rejecting offer`，表示另一个页面被单会话闸门拒绝；它在创建会话前就被拒，不影响 TTS/LLM/渲染/ASR 的测量。判定作废的标准是：WAV 未跑满 1665 帧、或 WAV 完成前出现 `runner stopped`。

## 采用的 E2E 轮次

2026-12-04 16:15:42–16:19:09（150 本机）：0 次 `Rejecting offer`、0 ERROR、WAV feeder 1665/1665 帧，15 条转写、11 个主持动作；主持人在真实“散会吧”处自然收尾（约 154s），比文件末尾早约 2 秒，feeder 日志确认全量 166s 已喂完。上一轮 16:11–16:14 有 1 次页面抢占，已作废并保留在 `/tmp/e2e_reject1/`。
