# 鲲语 · AI 会议主持（KunVoice AI Host）

面向 **2026-12-28 神州鲲泰 FDE 启动会**的数字人 AI 主持演示项目。

> “鲲语”为项目工作名，商标与正式命名待核定；代码基于 [LiveTalking](https://github.com/lipku/LiveTalking)（Apache-2.0）二次开发。

## 它做什么

- 实时数字人画面与口型（MuseTalk V15，1280×698 / 25fps）
- 商汤 `seed-tts-2.0` 流式语音合成（玲玲 / 多个合成男声可选）
- 商汤 VAD 实时 ASR（按停顿逐句返回）
- Magpie 本地网关对话模型（默认 `npu/deepseek-v41-flash-1017-w4a8`）
- 会议主持状态机：开场、议程推进、提问回答、打断、收尾、纪要
- 会议大屏全屏模式（KUTAI 白色 LOGO、时钟、字幕、退出）
- 麦克风 / 系统 loopback 两种听会输入

## 仓库不含什么

以下内容**不在本仓库**，需在部署机本地准备：

- 模型权重（MuseTalk V15、SD-VAE、Whisper）
- 数字人形象素材（`data/avatars/<avatar_id>`）
- 商汤 API Key（以及 fde_v2 加密凭据库）
- Magpie 网关与模型
- 会议纪要、测试截图、录制的音视频
- 演示用 a36 形象（社区素材，来源/授权不明，且画面带 `LiveVLLng` 水印，禁止对外使用）

## 快速开始

### 1. 环境

- Windows 10/11 或 Linux
- NVIDIA GPU（本机验证：RTX 4090 24GB；MuseTalk 实时）
- Python 3.12、ffmpeg
- 本仓库的 `requirements.txt`

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
pip install torch==2.9.1 torchvision==0.24.1 torchaudio==2.9.1 --index-url https://download.pytorch.org/whl/cu128
pip install -r requirements.txt
pip install soundcard
```

### 2. 放模型与形象

```text
models/
├── musetalkV15/unet.pth
├── musetalkV15/musetalk.json
├── sd-vae-ft-mse/            # 代码还会找 models/sd-vae，需建目录联接/副本
└── whisper/
data/avatars/<avatar_id>/     # 已授权的 MuseTalk 形象包
```

Windows 上 `models/sd-vae` 目录联接示例：

```powershell
New-Item -ItemType Junction -Path "models\sd-vae" -Target "models\sd-vae-ft-mse"
```

形象包需包含 `latents.pt`、`mask_coords.pkl`、`coords.pkl`、`full_imgs/`、`mask/`。

### 3. 配置密钥与模型

```bash
# 商汤 token plan 生产 key（不要把 key 写进仓库）
set SENSETIME_API_KEY=...
# 可选：Magpie 网关与模型
set MAGPIE_BASE_URL=http://127.0.0.1:3425/v1
set HOST_LLM_MODEL=npu/deepseek-v41-flash-1017-w4a8
```

如果沿用 fde_v2 的加密凭据库，则设置：

```bash
set SENSETIME_KEY_DB=D:\agent\fde_v2\code\fde_training.db
set SENSETIME_KEY_ENV=D:\agent\fde_v2\code\.env
```

### 4. 启动

```powershell
.\scripts\start_windows.ps1 -AvatarId <avatar_id> -Port 8010
```

或手动：

```bash
python app.py --transport webrtc --model musetalk --avatar_id <avatar_id> --listenport 8010
```

打开：

- 工作台：[http://127.0.0.1:8010/index.html](http://127.0.0.1:8010/index.html)
- 会议主持：[http://127.0.0.1:8010/host.html](http://127.0.0.1:8010/host.html)
- 形象管理：`/avatars.html`
- 管理后台：`/admin.html`
- TTS 语音：`/tts/index.html`

## 1228 启动会

交接文档、会前检查单、当天 Runbook、降级方案见：

[docs/交接文档-鲲语-1228启动会.md](docs/交接文档-鲲语-1228启动会.md)

## 安全边界

- `/api/host/*`、`/v1/audio/*` 默认无鉴权，**只允许本机/内网使用**，不要直接暴露公网。
- 商汤 Key、Magpie 凭据、会议纪要、客户材料不要提交到仓库。
- 数字人形象必须有明确的肖像授权；领导声音必须有本人书面授权，禁止从会议录音中采样克隆。
- 对外演示标注“AI 合成”，避免误认为真人。

## 许可与归属

- 本项目基于 LiveTalking（Apache-2.0），保留原始版权与许可。
- 第三方模型、API 与素材的许可见 [NOTICE](NOTICE)。
- KUTAI / 神州鲲泰名称与 LOGO 归神州鲲泰所有，仅用于本项目内部演示。
