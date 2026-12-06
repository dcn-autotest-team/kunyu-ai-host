# 模型 / 权重 / 镜像清单

> 目标：把“部署需要哪些大文件、从哪来、放到哪、多大、哪个镜像”写死，Agent 只按清单校验。
> 权重不烘进镜像；镜像只装运行时。

## 1. 资产总表（150 实测）

| ID | 内容 | 150 路径 | 大小 | Docker 目标路径 | 必需 |
|---|---|---|---|---|---|
| render | MuseTalk V15 代码+模型+avatar | `/root/musetalk-poc`（code/models + wave_stage_man + a36 回退） | 4.3 GB | `${KUNYU_MODELS_DIR}/render` → 容器 `/root/musetalk-poc` | app/render |
| avatar-wave_stage_man | v2 1080p 形象（286 帧） | `/root/musetalk-poc/code/data/avatars/wave_stage_man` | 131 MB | `${KUNYU_MODELS_DIR}/render/code/data/avatars/wave_stage_man` → app `/app/data/avatars/wave_stage_man` | app/render |
| asr-sensevoice | SenseVoice-Small int8 | `/root/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17` | 1.1 GB | `${KUNYU_MODELS_DIR}/asr/sensevoice` → `/models/sensevoice` | asr |
| tts-qwen3 | Qwen3-TTS Base 权重 | `/root/qwen3tts-vllm/weights/Qwen3-TTS-12Hz-1.7B-Base` | 4.3 GB | `${KUNYU_MODELS_DIR}/tts/Qwen3-TTS-12Hz-1.7B-Base` → `/work/weights/...` | tts |
| tts-voice-seeds | m01 默认 + m02/f03 回退 + 用户音色种子 | `/root/kunyu-app/data/voice-seeds` | 9.9 MB | `${KUNYU_STATE_DIR}/data/voice-seeds` | seed-voices/prebuild-cache |
| fixed-cache-wave | m01 9 条 + m02 9 条固定话术 | `/root/kunyu-app/meeting_host/cache/clips/wave_stage_man` | 17 MB | `${KUNYU_STATE_DIR}/meeting_host/cache/clips/wave_stage_man` | 可选（可重建） |
| tts-ref-legacy | 旧 `ref_1.wav` | `/root/qwen3tts-vllm/ref_1.wav` | 126 KB | `${KUNYU_MODELS_DIR}/tts/ref_1.wav` | 可选回退 |
| llm-qwen35b | Qwen3.6-35B-A3B-w8a8 | `/mnt/data1/models/Qwen3.6-35B-A3B-w8a8` | 约 75 GB（目录） | `${KUNYU_LLM_MODELS_DIR}` → `/models` | llm |

> `/mnt/data1/models` 总目录约 170 GB（含 bf16 等）；只挂载/复制需要的 w8a8 目录。
> 默认形象 `wave_stage_man`、默认音色 `zh_meet_m01`；a36 旧形象仍在 `render/code/data/avatars/a36`，仅回退用。

## 2. MuseTalk 权重文件

来自 `TMElyralab/MuseTalk` + `stabilityai/sd-vae-ft-mse` + `openai/whisper-tiny`（`/root/musetalk-poc/download.sh`）：

| 文件 | 大小 |
|---|---|
| `code/models/musetalkV15/unet.pth` | 3.4 GB |
| `code/models/musetalkV15/musetalk.json` | 748 B |
| `code/models/sd-vae/diffusion_pytorch_model.bin` | 335 MB |
| `code/models/sd-vae/config.json` | 547 B |
| `code/models/whisper/pytorch_model.bin` | 151 MB |
| `code/models/whisper/config.json` | 2 KB |
| `code/models/whisper/preprocessor_config.json` | 185 KB |

镜像来源：
- `https://hf-mirror.com/TMElyralab/MuseTalk`
- `https://hf-mirror.com/stabilityai/sd-vae-ft-mse`
- `https://hf-mirror.com/openai/whisper-tiny`

许可：MuseTalk/模型各自许可以原始仓库为准；对外交付前需复核，不能只写“开源”。

## 3. 镜像清单

| 镜像 | Digest | 大小 | 用途 |
|---|---|---|---|
| `quay.io/ascend/vllm-omni:v0.20.0` | `sha256:eecb7bd7708875d4797e745acdc56afb526331711cb12dd1c637fc82c1fffed1` | 24.2 GB | TTS |
| `quay.nju.edu.cn/ascend/vllm-ascend:nightly-main-openeuler` | `sha256:bbd16b80fe39db8e4c75068836734327c3899c8c216830856426a4c6a04341c9` | 33.3 GB | LLM |
| `quay.io/ascend/vllm-omni:v0.20.0` | `sha256:eecb7bd7708875d4797e745acdc56afb526331711cb12dd1c637fc82c1fffed1` | 24.2 GB | TTS、render 基础、app 基础 |
| `kunyu-app:demo` | build on target | **25.5GB**（已构建；本地 base + wheelhouse） | 应用 |
| `kunyu-asr:demo` | build on target | **24.3GB**（已构建；预演 healthy） | SenseVoice |
| `kunyu-render:rehearsal` | build on target | **24.8GB**（已构建；未在 NPU 实跑） | MuseTalk NPU |

镜像 lock 文件：`deploy/images/images.lock`。离线导出：`deploy/images/save-images.sh`（约 57GB+）。

## 4. 容器命令（从现网 `ps` 抄下来的，不是推测）

TTS：
```bash
vllm serve /work/weights/Qwen3-TTS-12Hz-1.7B-Base --omni \
  --host 0.0.0.0 --port 8002 --served-model-name qwen3-tts --trust-remote-code
```

LLM：
```bash
vllm serve /models/Qwen3.6-35B-A3B-w8a8 --served-model-name qwen35b \
  --tensor-parallel-size 2 --trust-remote-code --gpu-memory-utilization 0.85 \
  --max-model-len 8192 --max-num-seqs 32 --port 18010 \
  --speculative-config '{"method":"mtp","num_speculative_tokens":5}' \
  --additional-config '{"multistream_overlap_shared_expert":true}' \
  --compilation-config '{"cudagraph_mode":"FULL_DECODE_ONLY"}'
```

ASR（现网 host 进程，不是容器）：
```bash
ASR_MODEL_DIR=/root/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17 \
  /root/asr-venv/bin/python /root/asr-service/server.py
```

Render（现网 host systemd）：
```bash
source /usr/local/Ascend/ascend-toolkit/set_env.sh
MUSETALK_BATCH=32 ASCEND_RT_VISIBLE_DEVICES=6 \
  /root/musetalk-poc/venv/bin/python /root/musetalk-poc/musetalk_server.py
```

## 5. 导出/校验

```bash
# 同机 Docker 迁移：必须 copy（symlink 在 bind mount 里会失效）
MODE=copy bash deploy/models/export-current.sh /srv/kunyu/models /srv/kunyu

# 另一台机器：在源机 copy 后 rsync；LLM 权重单独 rsync
rsync -a --info=progress2 /tmp/kunyu-bundle/models/ <target>:/srv/kunyu/models/
rsync -a --info=progress2 /tmp/kunyu-bundle/state/ <target>:/srv/kunyu/

# 校验
./deploy/agent/deploy.sh preflight --json
```

`export-current.sh` 会写 `${KUNYU_MODELS_DIR}/local-manifest.json`，记录实际路径；`deploy/models/manifest.json` 是静态清单。

## 6. 磁盘/NPU/端口预算

| 项 | 需求 |
|---|---|
| 磁盘 | 权重/缓存 9.5GB + 镜像 57GB+ + 状态/数据 ≥20GB；建议 ≥150GB 空闲 |
| NPU | 卡 2 TTS、卡 4/5 LLM、卡 6 渲染；卡 0/1/3/7 不归本包 |
| 端口 | 8010 / 8002 / 18010 / 18800 / 18830；8001 可选 |
| WebRTC | 浏览器→8010 走 HTTPS/WSS；UDP 由 aiortc 动态端口，host network 必需 |

## 7. 验证状态

- 150 上 `preflight`（测试状态目录，`MODE=copy` 资产）通过：`missing=[]`，仅旧栈端口 `warn`；`voice:zh_meet_m01`、`cache:wave_stage_man`、`playback:prebuffer` 检查生效。
- `docker compose config`（v5.8.1）通过；app 挂 `render/code/data/avatars/wave_stage_man`，render `MUSETALK_AVATAR_ID=wave_stage_man`，1.28/1.6/1.2s 默认值生效。
- `prebuild-cache --dry-run` 对生产缓存 9/9 命中；空缓存时计划 9 条。
- `render` 镜像已在卡 7 蓝绿实跑（18930）；现网卡 6 仍 host systemd，未切换。
- `docker compose up` 全栈未在 150 执行（端口/NPU 被现网占用）；另一台服务器未实机 `up`。
- 60 分钟长稳、真实 Windows 麦克风/系统音频/Wi-Fi 未测。
