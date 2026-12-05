# 收音准确率与长稳实测（2026-12-05，含已部署修复）

> 结论先行：**256 秒链路稳定；18s 硬切丢字修复已部署到 8010 并通过生产烟测；Qwen3 可选后端验证通过但未启用。**
> 真实 Windows 麦克风/系统音频、多人抢话、60 分钟以上仍未测；Qwen 仍关闭，主持人播报期间人声被防回声置零的限制没有变。

## 1. 测试环境与边界

| 项 | 值 |
|---|---|
| 应用（SenseVoice 轮） | 蓝绿预演 `kunyu-app-rehearsal`，`https://127.0.0.1:18001`，生产 tag |
| 应用（Qwen 轮） | 蓝绿 `kunyu-app-qwen-test`，同端口 18001，新镜像 `kunyu-app:qwen-test` |
| ASR（SenseVoice） | 预演容器 `127.0.0.1:18000`，SenseVoice CPU（与现网 18800 同模型） |
| ASR（Qwen3） | 现网 `127.0.0.1:8001/v1/audio/transcriptions`（容器 `prod-asr`，卡 1） |
| 渲染 | 现网 `127.0.0.1:18830`，systemd `musetalk-render`，卡 6，`MUSETALK_BATCH=32` |
| TTS | 现网 `127.0.0.1:8002`（OmniTTS/Qwen3-TTS，`zh_female_ref1`） |
| LLM | 现网 `127.0.0.1:18010/v1`（qwen35b，TP2 卡 4/5） |
| 音频 | AISHELL-4 真实中文会议 30s 片段（4 位说话人）；人工 babble/reverb 条件 |
| 未覆盖 | Windows 真实麦克风/系统音频、远场噪声、多人抢话、60 分钟以上、24 小时泄漏 |

时间线注意：

- SenseVoice 256s 轮期间，生产 8010 空闲；测试结束仍 `running=false`，未重启。
- **2026-12-05 00:58 已部署 18s 重叠修复到生产 8010**：`systemctl restart kunyu-app`，4 秒恢复；30s 生产烟测 `backend=kuntai`、2 段、CER **30.25%**、出现“必须来**我们**社区”；日志确认首段 `overlap=0.5s`，无异常。Qwen 未启用。
- Qwen 256s 轮期间，生产 8010 出现一场**非本测试发起的仅播放会议**（`capture=none`，00:42:26 开始，`running=true` 持续到测试结束）。Qwen 轮与它共用 render/TTS/LLM，**不是隔离环境**；本测试没有停止、重启或改配置 8010。
- 卡 7 当时有他人的 `kunyu-llm-sweep-*` 容器；本测试没有使用卡 7，也没有动他人的服务。

## 2. 直接 ASR 准确率（不经过主持编排）

数据：`/root/cnmeet/wav3` 下 4 个说话人片段 × 5 种条件，各 30s；去掉标点、保留口语填充词后按字符 CER 计算。  
命令/结果：`scripts/qwen3_cer_eval.py`、`qwen3_8001_eval.json`；SenseVoice 结果来自 `/root/cnmeet/out/eval3.json`。

| 条件 | SenseVoice CPU 平均 CER | Qwen3-ASR 8001 平均 CER | 00L 片段 SenseVoice / Qwen3 |
|---|---:|---:|---:|
| clean | 24.12% | **19.49%** | 28.57% / 26.89% |
| babble10dB | 29.56% | **23.09%** | 36.97% / 31.93% |
| babble5dB | 35.18% | **30.39%** | 41.18% / 35.29% |
| reverb | 31.44% | **22.66%** | 42.02% / 28.57% |
| babble10dB+reverb | 40.62% | **31.45%** | 51.26% / 35.29% |

观察：

- Qwen3-ASR 在 5 种条件下都更好，混响条件提升最明显（平均 31.44%→22.66%；00L 42.02%→28.57%）。
- Qwen3 对 30s 片段的请求耗时约 **0.55–0.87s**；接进主持链路后，18s/12s 分段实测 **0.30–0.45s**。
- 这些是“单片段、单说话人窗口”的字符 CER，不等于多人会议整体可读性；没有做说话人分离。

## 3. 经过主持链路后的准确率

### 3.1 30 秒片段：被主持人播报截断

同一段 00L clean 音频经浏览器 WebSocket `/api/host/audio` 推入，首轮结果为：

| 指标 | 值 |
|---|---:|
| 参考字符 | 119 |
| 转写字符 | 61 |
| CER | **57.14%** |

原因不是 ASR 模型突然变差：第一段 final 后主持人开始回应，`_gated_frame` 在主持人播报期间把上行音频置零（防自回声），剩余约一半音频没有进入 ASR。  
这在真实会议里同样会发生：**主持人说话时，参会人同时说的话不会被转写**。这是当前防回声设计的直接代价，不是测试脚本独有。

### 3.2 256 秒重复片段：没有主持人插话时的稳定基线

用同一段 00L clean 重复 8 次（每次 30s + 2s 静音）走 `/api/host/feed` WAV 模式，主持人只在开场和散会说话，中途不插话：

| 指标 | 值 |
|---|---:|
| 源音频 | 256s / 2560 个 100ms 帧 |
| 转写段数 | 16（8 次 × 2 段），空段 0 |
| 首轮 CER（1 次重复） | **31.93%**（95/119 字符） |
| 8 次重复合计 CER | **32.67%**（767/119×8 字符） |
| 直接 ASR 同片段 CER | 28.57% |

即：没有主持人抢话时，主持链路比直接 ASR 多约 **3–4 个百分点**的 CER；主要来自切句边界，不是随机崩溃。

## 4. 已实施/已部署的修复

### 4.1 18s 硬切：尾部重叠 + 去重

原代码：

```python
MAX_SPEECH_FRAMES = 180     # 18 s
```

连续说 18 秒、中间没有 600ms 静音时，客户端强制 flush；旧实现 flush 后 `_pre=[]`，下一段从当前帧重新开始，切点没有重叠。  
离线复现脚本 `scripts/segment_boundary_probe.py` 对 00L clean：

| 配置 | 段数 | 结果 |
|---|---:|---|
| `max_frames=180`（旧行为） | 2 | 第一段到“必须来”，第二段从“社区进行报备”开始，**丢“我们”** |
| `max_frames=300`（30s） | 1 | 保留“必须来**我们**社区进行报备” |

同一片段直接 ASR 也是“必须来我们社区”，说明不是模型听不见，是切句把“我们”切掉了。  
把 `PRE_ROLL_FRAMES` 从 3 改到 6/9 在旧 `max_frames=180` 下**没有修复**，因为强制 flush 把 pre-roll 清空了；根因是硬切本身。

现在 `host/kuntai_asr.py` 默认：

```python
MAX_SPEECH_FRAMES = 180                         # 仍 18s，首包延迟不变
HOST_ASR_SPLIT_OVERLAP_SEC = 0.5                # 默认 0.5s
```

- 硬切时把当前段最后 0.5s 音频保留给下一段（`_pending_overlap`）；
- 下一段转写结果如果以相同文本开头，用 `_trim_overlap()` 去掉重复前缀；
- 正常静音 flush 不重叠，普通短句行为不变。

20 组真实片段（4 片段 × 5 条件）平均 CER：

| 条件 | 旧：overlap=0 | 新：overlap=0.5s | 变化 |
|---|---:|---:|---:|
| clean | 24.28% | 24.42% | +0.14（在噪声范围内） |
| babble10dB | 30.14% | **28.57%** | -1.57 |
| babble5dB | 36.74% | **34.79%** | -1.95 |
| reverb | 33.24% | **30.92%** | -2.32 |
| babble10dB+reverb | 43.14% | **41.34%** | -1.80 |

00L clean 单片段：CER 31.09%→**30.25%**，输出从“必须来/社区…”变成“必须来/**我们**社区…”。  
Qwen3 轮同一片段：CER 28.57%→**26.05%**，同样恢复“我们社区”。

回归测试：

```bash
PYTHONPATH=. /root/kunyu-app/venv/bin/python tests/test_kuntai_asr_overlap.py -v
# 3 tests OK
PYTHONPATH=. /root/kunyu-app/venv/bin/python tests/test_turn_detector.py -v
# 5 tests OK（ONNX 模型测试按原环境 skip）
PYTHONPATH=. /root/kunyu-app/venv/bin/python tests/test_voice_failover.py -v
# 10 tests OK
```

**状态：已部署到生产 8010（2026-12-05 00:58）；30s 生产烟测通过，Qwen 未启用。改动只在 150 工作树，尚未回源 Windows/git，下一次 `sync-150.sh` 会覆盖。**

### 4.2 Qwen3 可选后端

新增 `host/qwen_asr.py`：复用 `KuntaiASR` 的 VAD/切句/重叠逻辑，只把批量转写换成 8001 的 OpenAI 接口。  
`host/runner.py` 在 `HOST_ASR_BACKEND=qwen3`（或 `qwen`/`8001`）时选择它；默认仍是 `kuntai`，生产 `.env` 未改。

20 组真实片段，经过同一套 VAD/切句后的平均 CER：

| 条件 | SenseVoice + 0.5s overlap | Qwen3 + 0.5s overlap | 相对下降 |
|---|---:|---:|---:|
| clean | 24.42% | **19.80%** | -4.62 |
| babble10dB | 28.57% | **22.95%** | -5.62 |
| babble5dB | 34.79% | **31.33%** | -3.46 |
| reverb | 30.92% | **25.34%** | -5.58 |
| babble10dB+reverb | 41.34% | **34.89%** | -6.45 |

端到端 WAV 30s（`/api/host/feed` + WebRTC 收流）：

| 指标 | SenseVoice | Qwen3 |
|---|---:|---:|
| `asr_backend` | kuntai | **qwen3** |
| 转写段数 | 2 | 2 |
| 参考字符 | 119 | 119 |
| 转写字符 | 95 | 98 |
| CER | 31.93% | **26.05%** |
| 单段推理 | 0.26–0.38s | 0.30–0.37s |

Qwen 256s 长稳：16 段、0 空段、0 日志异常；8 次重复 CER 均为 **26.05%**；单段 Qwen 推理 **0.297–0.454s**。

**状态：可选后端已验证；未启用，QwenASR 目前没有自动 fallback，不能直接作为生产默认。** 若 8001 不可达，整场 ASR 会失败；上线前需要加“Qwen → Kuntai/SenseTime”降级封装并测试。

## 5. 长稳结果

### 5.1 SenseVoice 256 秒

测试方式：WAV 上传 → app 起主持 → WebRTC 客户端持续消费音视频 → 每 10–12 秒采样容器内存、卡 6 HBM、render 健康、源帧/转写/错误。  
证据：`soak_run.log`、`soak_monitor.log`、`soak_status.json`、`transcript.txt`、`summary.json`。

| 指标 | 开始 | 峰值 | 结束 |
|---|---:|---:|---:|
| app 容器 RSS | 406.6 MiB | 683.2 MiB | 674.4 MiB（stop 后 486.4） |
| ASR 容器 RSS | 400.7 MiB | — | 400.9 MiB |
| 卡 6 HBM 使用率 | 68% | 68% | 68% |
| render `/health` | ok, 25fps | ok | ok, 25fps |
| 源帧 | 0 | — | **2560（精确走完 256s）** |
| 转写 | 0 | — | **16 段，0 空段** |
| app/ASR 日志 Traceback/Exception/ERROR | — | — | **0 / 0** |
| `error` / `tts_error` / `render_error` | null | null | null |
| WebRTC 视频帧 | 0 | — | **6767（约 24.5fps）** |

### 5.2 Qwen3 256 秒（与 8010 的仅播放会议并行）

| 指标 | 值 |
|---|---:|
| 源音频 | 256s / 2560 帧 |
| 转写 | 16 段，0 空段 |
| app RSS | 465.6 → 666.7 → 536.8 MiB |
| 卡 1 HBM（Qwen） | 71% 全程不变 |
| 卡 6 HBM（render） | 68% 全程不变 |
| render health | 25fps |
| Qwen 单段推理 | 0.297–0.454s |
| app 日志异常 | 0 |
| WebRTC 视频 | 6787 帧 |
| CER | 26.05%（首轮与 8 次重复相同） |

注意：Qwen 轮与生产 8010 的会议共用 render/TTS/LLM，**不是隔离长稳**；它证明 Qwen 后端不崩、不涨 HBM，但不能代替隔离的 60 分钟真实会议。

补充：

- app 内存在开场/TTS 高峰后回落，没有逐分钟单调上涨；256s 只能证明“本轮无泄漏”，不能证明 24 小时无泄漏。
- ASR 容器 RSS 基本不动；CPU 在每段推理时短暂冲高（观察到单核 131%），随后回落。
- 卡 6 HBM 全程 68%（约 44.6GB），没有随请求增长。
- render 进程 RSS 约 12.4GiB→13.7GiB（+1.3GiB，进程已运行约 1 小时），单次长稳不足以排除慢泄漏；需 24h HBM/RSS 曲线复核。
- 音轨没有断：长稳里 WebRTC 音频帧在开场后停在 540/496，是因为主持人中途不说话、没有音频帧；两段 `/api/host/speak` 单独验证同一音轨分别新增 **161 / 157** 帧，见 `audio_track_test.log`。
- 结束散会：TTS first sound +3.50s，render 每 2.2–2.4s 音频约 0.83–0.95s；开场 first sound +3.42–3.54s。与现有首包结论一致。

## 6. 建议（按优先级）

1. **18s 重叠修复已部署到 8010，Qwen 仍关闭。** 演示前不要再重启；页面重新连接后直接使用。
2. **演示后补 60 分钟真实麦克风/系统音频长稳**：包含多人抢话、主持人插话、静音段；记录 ASR p95、空转写率、`_gated_frame` 置零时长。当前 30s 生产烟测只验证了修复生效，不等于真实会议验收。
3. **Qwen3 上线前必须加 fallback**：当前 `QwenASR` 没有自动降级；建议 Qwen primary → Kuntai 18800 → SenseTime/local，且 8001 健康检查失败时立刻回落。
4. **修防回声限制**：`_gated_frame` 在主持人播报时置零，参会人抢话不会被转写。需要 AEC/双讲检测或 barge-in，不是改 ASR 能解决的。
5. **监控补两项**：`asr_empty_rate`、`asr_final_p95_ms`；现有只记录单句日志，无法在管理后台看准确率趋势。

## 7. 证据文件

目录：`deploy/evidence/20261205-accuracy-soak/`

| 文件 | 内容 |
|---|---|
| `soak_run.log` / `soak_monitor.log` / `soak_status.json` | SenseVoice 256s 状态、资源、完整转写 |
| `transcript.txt` / `summary.json` | SenseVoice 16 段转写与汇总 |
| `audio_track_test.log` | 两段播报音轨连续性（+161/+157 帧） |
| `qwen3_8001_eval.json` | 20 组 Qwen3 直接 CER |
| `qwen_pipeline_eval.json` | Qwen3 经 VAD 后 20 组 CER（overlap 0/5） |
| `split_overlap_eval.json` | SenseVoice overlap 0/5 的 20 组 CER |
| `qwen_feed_test.log` | Qwen 后端 30s 端到端（26.05%、backend=qwen3） |
| `qwen_soak_run.log` / `qwen_soak_monitor.log` / `qwen_soak_status.json` | Qwen 256s 长稳 |
| `qwen_soak_app.log` | Qwen 长稳 app 日志（0 异常） |
| `qwen_summary.json` | Qwen 长稳汇总 |
| `kuntai_asr-overlap.patch` | `host/kuntai_asr.py` 18s 重叠修复 diff |
| `deploy-overlap-20261205.log` | 生产 8010 重启/健康检查 |
| `deploy-overlap-smoke-20261205.log` | 生产 30s 烟测：kuntai、2 段、CER 30.25% |
| `deploy-overlap-verify-20261205.log` | 部署后 5 端点 verify 全 200 |
| `scripts/` | 长稳、音轨、CER、Qwen、重叠回归脚本 |

复现命令：

```bash
# 18s 重叠回归 + Qwen 单测
PYTHONPATH=. /root/kunyu-app/venv/bin/python tests/test_kuntai_asr_overlap.py -v
PYTHONPATH=. /root/kunyu-app/venv/bin/python tests/test_qwen_asr.py -v

# 20 组 CER：SenseVoice / Qwen
/root/kunyu-app/venv/bin/python -I \
  deploy/evidence/20261205-accuracy-soak/scripts/split_overlap_eval.py
/root/kunyu-app/venv/bin/python -I \
  deploy/evidence/20261205-accuracy-soak/scripts/qwen_pipeline_eval.py

# 256s Qwen 长稳（需要 18001 的 Qwen 后端容器）
/root/kunyu-app/venv/bin/python -I \
  deploy/evidence/20261205-accuracy-soak/scripts/kunyu_wav_soak.py
```

## 8. 不要据此得出的结论

- 不能说“生产已经完全修复”：18s 重叠已部署，但真实麦克风/60 分钟未验收；Qwen 仍未启用。
- 不能说“真实会议室收音已验收”：没有真实麦克风/系统音频、没有多人抢话、没有 60 分钟。
- 不能说“ASR 准确率已解决”：干净片段仍有约 20–24% CER，噪声/混响更高；Qwen 也远远不是完美。
- 不能说“Qwen3 可以直接替换”：没有自动 fallback，没有 60 分钟真实会议，没有双讲/打断测试。
- 不能说“没有内存泄漏”：只有 256s 单轮证据，render RSS 还有 +1.3GiB 未解释。
