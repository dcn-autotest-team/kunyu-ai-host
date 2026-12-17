# 声音设计、字幕配音与章节朗读

在 `/manage.html#tts` 打开「声音设计」。输入想要的年龄、音色、口音、语气和情绪，选试读语言并输入同语言短句。先生成样音，继续生成可在本页对比最近三次。刷新会清空临时样音。请先下载需要保留的版本。

「验收并入库」将选中的 WAV、描述和试读原文交给既有克隆向导。核对原文，按原有流程试听验收并确认使用权。入库后复用的是那条录音的音色。重新用同一描述生成可能得到不同声音。录入成功后有描述和参考文本的条目可在设计页复用这两项，语言需核对。遵循现有内部测试限制。不会自动切换主持音色、改节目配置、修改缓存或启动会议。

## 安装独立设计引擎

设计引擎不与会议服务共享 Python 依赖。下列命令在 Linux CPU 环境运行，模型来自 [Qwen 官方 VoiceDesign](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign)。使用可信模型目录，按仓库清单校验文件哈希。需要系统 libsndfile 和 SoX。ARM64 测试使用 Python 3.10、PyTorch CPU 2.10.0。先安装适合本机的 CPU wheel，再安装推理依赖。

```bash
python3 -m venv /opt/kunyu-design/venv
/opt/kunyu-design/venv/bin/python -m pip install torch==2.10.0 torchaudio==2.10.0 --index-url https://download.pytorch.org/whl/cpu
/opt/kunyu-design/venv/bin/python -m pip install qwen-tts==0.1.1 transformers==4.57.3 accelerate==1.12.0 librosa==0.11.0 soundfile==0.14.0
/opt/kunyu-design/venv/bin/hf download Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign --local-dir /opt/kunyu-design/model
```

应用进程读取以下环境变量。部署时在空闲窗口加载，生产环境不执行上述安装脚本或自动拉取权重。移除变量并在下一次正常发布中重载即可禁用生成。

```bash
export KUNYU_VOICE_DESIGN_PYTHON=/opt/kunyu-design/venv/bin/python
export KUNYU_VOICE_DESIGN_MODEL=/opt/kunyu-design/model
```

`POST /api/tts/design` 使用节目设置接口的控制令牌策略。配置令牌时带 `X-Control-Token`。一次只生成一个候选，同一进程忙碌或检测到主持会议时返回 409。工作进程离线读取本地权重，仅 CPU，32 线程，使用 FP32 和 SDPA。首次请求加载模型，后续请求复用同一进程。240 秒超时后回收进程，下次请求重新加载，返回 1–10 秒的 WAV。未配置返回 503。试读语言为中、英、日、韩、德、法、俄、葡、西、意。模型按描述生成，不保证精确还原年龄、口音或情绪。不要用来冒充真人。

```json
{"description":"四十岁左右的男声，普通话，低沉亲切，语调从容。","language":"Chinese","text":"各位来宾，大家好。欢迎来到今天的分享会。"}
```

设计只需要同源 API。克隆验收、保存、章节朗读和字幕配音沿用管理页的 Base 引擎连接。HTTPS 管理页缺省使用 `/api/tts/engine`，服务端固定访问本机 8002，支持读取音色、Base 合成及克隆的增删。受保护音色及当前节目音色不可替换或删除。已有 `deploy/relay/kunyu_path_proxy.py` 的部署仍优先使用中继注入的 `_tts` 地址。不要将商汤只读适配器或会强制补默认音色的代理当作克隆后端。内网服务的访问控制沿用部署配置，勿公开无认证的音色写接口。

## 配音与有声书

选择已保存音色，粘贴正文或导入 UTF-8 TXT / SRT。按章节分批处理，每批最多 6000 字、120 段和 10 分钟。关闭窗口会停止后续排队。正文在段落间保留 450 毫秒停顿。字幕使用非重叠时间轴，超长读音会提示具体条目，调整后重新生成。导出为 24 kHz 单声道 WAV，只生成音轨，不做翻译、音源分离或唇形处理。

将导出的字幕配音替换到已有视频，可使用 FFmpeg。以下命令保留原视频流并替换原声，输出到新文件。

```bash
ffmpeg -n -i source.mp4 -i narration.wav -map 0:v:0 -map 1:a:0 -c:v copy -c:a aac -af apad -shortest dubbed.mp4
```

## 实现参考

参考 [VoiceStudio 声音配方与引擎分流](https://github.com/debpalash/VoiceStudio/blob/main/backend/services/voice_design_profiles.py) 和 [Qwen3-TTS 的 Voice Design then Clone](https://github.com/QwenLM/Qwen3-TTS)。使用独立实现，无上游应用源码或权重入库。[OmniVoice 模型卡](https://huggingface.co/k2-fsa/OmniVoice) 列出 646 种语言和预训练权重的非商业限制，本实现未引入这些权重。

## 回归

```bash
venv/bin/python -m unittest tests.test_voice_design tests.test_studio_routes tests.test_manage_pages tests.test_manage_tts_connection tests.test_clone_quality_gate
venv/bin/python scripts/rules_gate.py
venv/bin/python scripts/optimization_gate.py --unit-only --baseline tests/baseline/20261208_t16_30fps
```

接口和页面单测模拟模型或音频，不能衡量真人感。环境验收时用同一段话实听至少两种描述并核对时长。用隔离音色库完成授权、入库和复用，避免在生产场次切换音色。
