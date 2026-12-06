# 鲲语 · AI 会议主持（KunVoice AI Host）

面向 **2026-12-28 神州鲲泰 FDE 启动会**的数字人 AI 主持项目。

> “鲲语”为项目工作名，商标与正式命名待核定；代码基于 [LiveTalking](https://github.com/lipku/LiveTalking)（Apache-2.0）二次开发。
>
> **当前版本 `v0.1.1`（2026-12-06）**：150 生产链路为 app HTTPS `8010`、MuseTalk render `18830`、Qwen3-TTS `8002`（默认音色 `zh_meet_f03`，音色库 20 个）、SenseVoice ASR `18800`、Qwen4-35B LLM `18010`。配置、同步和门禁以 `AGENTS.md` 为准；本文下面的 Windows 本机步骤是 4090 回退/开发路径。

## 它做什么

- 实时数字人画面与口型（MuseTalk，25fps；150 渲染服务 `18830`）
- Qwen3-TTS 克隆音色库与主持页按会话选音色（150 `8002`，默认 `zh_meet_f03`）
- 150 SenseVoice ASR（`18800`；可选 Qwen3-ASR `8001`，无自动 fallback 前不切默认）
- Qwen4-35B 会议问答与纪要（150 `18010`，OpenAI 兼容 `/v1`）
- 会议主持状态机：开场、议程推进、提问回答、打断、收尾、纪要
- 会议资料库（轻量版本地包）：上传 PDF/Word/PPT/Markdown 后，主持人回答带「资料n」依据，答不出会明确拒答并记入纪要缺口
- 浏览器声纹说话人标注（CAM++ + 服务端 SQLite；按 `meeting_key` 隔离每场会议）
- 语音/字幕双通道：结构化图表/表格/代码只做摘要，原文保留在侧栏与纪要
- 会议大屏全屏模式（KUTAI 白色 LOGO、时钟、字幕、退出）
- 麦克风 / 系统 loopback / 外挂采集器三种听会输入

## 版本与发布

- 当前版本：`v0.1.1`（2026-12-06；v0.1.0 初始版 + 文本保真/种子脚本/显示名补丁）
- 发布说明：[deploy/docs/RELEASE-0.1.1-20261206.md](deploy/docs/RELEASE-0.1.1-20261206.md) / [v0.1.0](deploy/docs/RELEASE-0.1.0-20261205.md)
- 门禁/已知限制/回滚：[AGENTS.md](AGENTS.md)、[deploy/docs/TODO-MASTER-20261205.md](deploy/docs/TODO-MASTER-20261205.md)
- 源码协作：GitHub `dcn-autotest-team/kunyu-ai-host`；`main` 是发布快照，完整 150 历史在 `deploy-150-20261205` 分支。

## 仓库不含什么

以下内容**不在本仓库**，需在部署机本地准备：

- 模型权重（MuseTalk V15、SD-VAE、Whisper）
- 数字人形象素材（`data/avatars/<avatar_id>`）
- 商汤 API Key（以及 fde_v2 加密凭据库）
- Magpie 网关与模型
- 会议纪要、测试截图、录制的音视频
- 演示用 a36 形象（2026-12-04 已替换为本地 Z-Image Turbo 生成的专业主持人形象；形象包只放本地，不入库；对外使用前确认生成模型许可与使用范围）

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

视频输出默认不叠加第三方角标；如需恢复上游 `LiveTalking` 角标，设 `LIVETALKING_WATERMARK=1`。

### 3. 150 生产语音服务（ASR/TTS）

150 现网由 systemd/容器托管，正常不需要从本机起隧道：

- 应用：`https://192.168.41.150:8010`（`kunyu-app.service`）
- 渲染：`http://192.168.41.150:18830`（`musetalk-render.service`，卡 6）
- TTS：`http://127.0.0.1:8002`（容器 `prod-tts`，Qwen3-TTS，默认 `zh_meet_f03`）
- ASR：`http://127.0.0.1:18800`（SenseVoice CPU；主持链路 `HOST_ASR_BACKEND=kuntai`）
- LLM：`http://127.0.0.1:18010/v1`（qwen4-35b）

**本机 4090 回退/开发**：如需从 Windows 连 150 的 ASR/TTS，可保留 SSH 隧道方式，但端口以现网 `.env` 为准（ASR `18800`、TTS `8002`）；`tts: kuntai` 是旧 `vits-melo` 回滚路径，不是当前默认。TTS 失败时仍会按 `.env` 配置回退商汤/EdgeTTS；`GET /api/host/status` 的 `asr_backend` / `tts_backend` 显示实际后端。商汤 key 通过 `SENSETIME_KEY_DB` / `SENSETIME_KEY_ENV` 从加密库读取。

### 4. 配置密钥与模型

```bash
# 商汤 token plan 生产 key（/v1/audio/* 适配与回退用，不要把 key 写进仓库）
set SENSETIME_API_KEY=...
# 150 生产 LLM（OpenAI 兼容）
set MAGPIE_BASE_URL=http://127.0.0.1:18010/v1
set HOST_LLM_MODEL=qwen4-35b
set LLM_DISABLE_THINKING=1
```

如果沿用 fde_v2 的加密凭据库，则设置：

```bash
set SENSETIME_KEY_DB=D:\agent\fde_v2\code\fde_training.db
set SENSETIME_KEY_ENV=D:\agent\fde_v2\code\.env
```

### 5. 启动

```powershell
.\scripts\start_windows.ps1 -AvatarId <avatar_id> -Port 8010
```

或手动（`config.yaml` 已设 `tts: kuntai`；也可以用 `--tts kuntai` 显式指定）：

```bash
python app.py --transport webrtc --model musetalk --avatar_id <avatar_id> --listenport 8010 --tts kuntai
```

打开：

- 工作台：[http://127.0.0.1:8010/index.html](http://127.0.0.1:8010/index.html)
- 会议主持：[http://127.0.0.1:8010/host.html](http://127.0.0.1:8010/host.html)
- 形象管理：`/avatars.html`
- 管理后台：`/admin.html`
- TTS 语音：`/tts/index.html`

## 日志

服务日志统一写到公共目录，不再落在仓库工作区：

- Windows 默认 `D:\agent\logs\kunyu-ai-host\livetalking.log`（`D:\agent` 不存在时用 `%LOCALAPPDATA%\kunyu-ai-host\logs`）
- Linux 默认 `/var/log/kunyu-ai-host/livetalking.log`（不可写时用 `$XDG_STATE_HOME/kunyu-ai-host/logs`）
- `KUNYU_LOG_DIR` 可覆盖目录；单文件 10 MB 滚动，保留 5 份

## 会议知识库（轻量版）

主持页新增「会议资料」卡：上传 PDF / DOCX / PPTX / MD / TXT，或直接在「资料卡」里写关键事实；点「试问」可以在上场前验证回答和引用。

- 解析：优先复用 OpenViking；未配置时用本机 `pandoc`（docx/pptx）和 `pdftotext`（pdf）。都不行时 `.md/.txt` 仍可用，资料卡始终可用。
- 检索：纯 Python 字符二元组 BM25，会议中不查网络、不依赖 OpenViking；3 份资料通常 100–300 段，查询约 1 ms。
- 回答：只依据检索到的片段，带 `[资料n]`；数字/日期/版本会做原文校验，资料没有就拒答。引用在页面上显示为 chip，点击可看原文；纪要新增「资料依据」「资料缺口」。
- 隔离：每场会议一个 `meeting_id`（页面首次使用自动生成），资料目录物理隔离，接口不接受任意路径。

数据位置：

```text
meeting_host/kb/<meeting_id>/
  raw/           原始文件（sha256 去重）
  docs/*.md      解析后的文本
  chunks.jsonl   检索索引（纯文本，可直接查看）
  brief.md       会议资料简报
  meta.json      文档状态
```

配置（`.env.example` 有完整清单）：

```bash
KB_ENABLED=1
KB_PROVIDER=local          # local（默认）/ openviking（预留的远端只读适配）
KB_DIR=meeting_host/kb
KB_BRIEF=1                 # 0 可跳过简报生成
```

接口：

```text
POST /api/kb/upload         # multipart: meeting_id, files[]
GET  /api/kb/status         # ?meeting_id=
POST /api/kb/ask            # {meeting_id, question} → answer + citations
GET  /api/kb/chunk          # ?meeting_id=&id= 读引用原文
POST /api/kb/manual         # {meeting_id, text} 保存资料卡并重建
POST /api/kb/rebuild
GET  /api/kb/metrics        # ?meeting_id= 查询耗时/拒答率
GET  /api/kb/providers      # 可用后端
```

设计、验收门槛与升级路径见 [docs/知识库功能方案-会议助手-轻量版.md](docs/知识库功能方案-会议助手-轻量版.md)。当前限制：扫描版 PDF/图片型 PPT 不做 OCR；词面检索对同义改写可能漏召回（Recall@5 低于 85% 时按文档升级到 OpenViking 在线检索）。

**扩展其他知识库**：实现 `host/kb/base.py` 的 `KBProvider` 六个方法（`status/build/retrieve/read/brief/delete`），在 `get_provider()` 注册后端名，设 `KB_PROVIDER=<name>` 即可；brain、页面、引用协议不用改。仓库已带 `openviking` 只读适配（`retrieve/read/brief`），入库仍走 OpenViking 自己的 `/api/v1/resources`，不复制它的写入能力。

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
