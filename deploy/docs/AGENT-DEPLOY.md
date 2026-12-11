# Agent 客户端一键部署手册

> 面向自动执行部署的 Agent。入口固定为 `deploy/agent/deploy.sh`，契约固定为 `deploy/agent/contract.json`。
> 不要直接 `docker run`、不要改 systemd。**代码同步统一走 GitHub**：在 150 的 `/root/kunyu-app` 提交后 `git push backup main`，由 `kunyu-git-sync.timer` 自动拉取并重启；旧的 SSH 覆盖脚本 `scripts/sync-150.sh` 已于 2026-12-11 删除。

## 0. 先判断：你要部署到哪

| 场景 | 做法 |
|---|---|
| 150 现网继续用 systemd | 不执行本包 `up`；只用 `preflight/verify` 做体检，见 `RUNBOOK.md` |
| 新同构机器/蓝绿机器 | 一条命令 `bootstrap`（内含 init → models/assets → preflight → up → seed-voices → prebuild-cache → verify） |
| 已有 Docker 但没 compose | 先装 `docker-compose-plugin`；没有它 `up` 不工作 |

**本包不会自动停旧栈。** 旧栈（host systemd / `prod-tts` / `llm35b`）占着 8010/8002/18010/18800/18830，`up` 前必须由人确认并停掉；两套同时跑会抢端口和 NPU。

## 1. 前置检查

```bash
cd <repo-root>
./deploy/agent/deploy.sh preflight --json
```

关键输出：

```json
{"ok":true,"checks":[...],"missing":[],"warnings":["port:8010 ..."]}
```

- `missing` 有值 → 按名字补 `.env`、证书、模型或镜像。
- `compose: fail` → 装 compose：
  ```bash
  sudo apt-get update && sudo apt-get install -y docker-compose-plugin
  docker compose version
  # 离线优先：包内已带 aarch64 二进制，不会现场下载
  bash deploy/agent/install-compose.sh
  ```
  `install-compose.sh` 先复制 `deploy/bin/docker-compose-linux-aarch64`（v5.8.1，30MB）；
  没有匹配架构时才依次尝试 ghfast/ghproxy 国内镜像和 GitHub。
- `port:*` 为 `warn` → 旧栈在跑；确认要迁移后再停，见 §5。

退出码：`0` 通过；`2` 必填项缺失（含 compose）；`3/4` 保留。Agent 应先修 `missing`，不要直接 `up`。

## 2. 初始化状态目录

```bash
./deploy/agent/deploy.sh init
```

会生成/创建：

- `deploy/docker/.env`（从 `.env.example` 复制；**不入库**）
- `${KUNYU_STATE_DIR:=/srv/kunyu}/config.yaml`（Docker 默认从 `deploy/docker/config.example.yaml` 复制；host systemd 可设 `KUNYU_CONFIG_SRC=config.yaml`）
- `certs/cert.pem`、`certs/key.pem`（自签，浏览器首次信任）
- `data/`、`meeting_host/`、`logs/`、`tts_voices/`、`llm-cache/`、`backups/`

**必须手工核对** `state/config.yaml`：

```yaml
model: remote_m150
avatar_id: wave_stage_man        # v2 1080p/286 帧；默认形象
render_url: 'http://127.0.0.1:18830'
tts: omnitts
TTS_SERVER: 'http://127.0.0.1:8002'
REF_FILE: zh_meet_m01            # 150 当前默认；m02 缓存保留回退；f03 已退役
omni_tts_initial_codec_chunk_frames: 16
omni_tts_prebuffer_sec: 1.92     # 1.28 为基线；1.92 消除 m01 长句 157/275ms 空洞
stun: ''                         # LAN 无需 STUN；外网需 TURN
llm_provider: magpie
llm_model: qwen4-35b
```

`.env` 里的 ASR/LLM 地址由 compose 注入应用容器；`config.yaml` 管 TTS/渲染/LLM provider。
Docker 的 `init` 默认复制 `deploy/docker/config.example.yaml`（容器内路径 `/app/certs`、`/app/data/actions`）；host systemd 部署才用仓库根目录 `config.yaml`。需要自定义时设 `KUNYU_CONFIG_SRC=<path>`。
`.env.example` 已带 2026-12-06 播放性能默认值（audio-first、1.28 首片、1.6 后片、0.9 reserve、m01/`wave_stage_man`）。

## 3. 准备模型/权重

### 3.1 同一台 150（只做 Docker 迁移）

**必须用 copy，不能 symlink**：compose 把 `${KUNYU_MODELS_DIR}/render` 挂到容器 `/root/musetalk-poc`；symlink 里的绝对 host 路径会在容器里循环/找不到。

```bash
MODE=copy bash deploy/models/export-current.sh /srv/kunyu/models /srv/kunyu
```

约 9.5GB（MuseTalk 3.6G + wave_stage_man v2 131M + ASR 1.1G + TTS 4.3G + voice-seeds 9.9M + m01/m02 缓存 17M），不含 LLM。
第二个参数是状态目录，会导出 `data/voice-seeds` 和 `meeting_host/cache/clips/wave_stage_man`；不传则导出到 models 目录下的 `voice-seeds/`、`cache/clips/`。

### 3.2 另一台机器

1. 在源机执行 `MODE=copy bash deploy/models/export-current.sh /tmp/kunyu-bundle/models /tmp/kunyu-bundle/state`；
2. `rsync -a /tmp/kunyu-bundle/models/ <target>:/srv/kunyu/models/`；
3. `rsync -a /tmp/kunyu-bundle/state/ <target>:/srv/kunyu/`（含 config.yaml、voice-seeds、m01/m02 缓存）；
4. LLM 权重单独放（默认 `/mnt/data1/models/Qwen3.6-35B-A3B-w8a8`），设 `KUNYU_LLM_MODELS_DIR`。

### 3.3 校验

```bash
./deploy/agent/deploy.sh preflight --json
```

应至少看到：

```
model:unet.pth ok
model:latents.pt ok                  # wave_stage_man v2
model:model.int8.onnx ok
model:Qwen3-TTS-12Hz-1.7B-Base ok
model:Qwen3.6-35B-A3B-w8a8 ok
voice:zh_meet_m01 ok
cache:wave_stage_man ok              # 或 warn=0，bootstrap 会 prebuild
playback:prebuffer ok                # 1.92
```

缺文件时 `preflight` 会精确报路径；不要靠“跑起来再看”。

## 4. 镜像

- `tts` 用 `quay.io/ascend/vllm-omni:v0.20.0`，digest 见 `deploy/images/images.lock`。
- `llm`/`render` 基础用 `quay.nju.edu.cn/ascend/vllm-ascend:nightly-main-openeuler`。
- `app`/`asr`/`render` 由本包 Dockerfile 构建。

离线机器：

```bash
# 源机（有镜像/外网）
bash deploy/images/save-images.sh /srv/kunyu/images
# 目标机
for f in /srv/kunyu/images/*.tar; do docker load -i "$f"; done
```

约 57GB+，磁盘至少预留 150GB。

## 5. 停旧栈（仅迁移时）

> 只做一次，先备份、先确认没有会议在跑。Agent 必须获得人工确认再执行。

```bash
# 1) 先看有没有会议
curl -k -sS https://127.0.0.1:8010/api/host/status
# running 必须为 false，brain 必须为 closed/null

# 2) 备份状态
./deploy/agent/deploy.sh backup

# 3) 停 host 旧栈
sudo systemctl stop kunyu-app musetalk-render
# 旧 ASR 18800 host 进程
sudo pkill -f '/root/asr-service/server.py' || true
# 旧 TTS/LLM/ASR 容器（按实际存在）
docker stop prod-tts prod-asr llm35b 2>/dev/null || true
```

不要停不属于本项目的卡 0–3 服务；不要 `docker rm` 音色容器，先确认音色缓存已挂载/seed。

## 6. 拉起与验收

```bash
# 一键（推荐，新机器/蓝绿机）：
./deploy/agent/deploy.sh bootstrap --profile full --assets /srv/kunyu/bundle
# 等价手工顺序：
./deploy/agent/deploy.sh up            # full: app+asr+render+tts+llm
# 或 ./deploy/agent/deploy.sh up --profile core（只起 app+asr+render，TTS/LLM 用外部）
./deploy/agent/deploy.sh seed-voices
./deploy/agent/deploy.sh prebuild-cache
./deploy/agent/deploy.sh verify --json
```

`bootstrap` 会做 `init -> 拷贝 assets -> preflight -> up -> seed-voices -> prebuild-cache -> verify`；端口被旧栈占用时默认拒绝，确认旧栈已停后才继续。
`prebuild-cache` 默认用 `deploy/cache/seed_wave_m01.json` 生成 m01 9 条固定话术；`--dry-run` 只列计划，`--voice zh_meet_m02` 可建回退音色缓存；默认检查 `/api/host/status`，会议中会拒绝（`--no-idle-guard` 只能用于已确认无会议）。

`verify` 期望：

```json
{"ok":true,"endpoints":[
 {"name":"app","http":200,"ok":true},
 {"name":"asr","http":200,"ok":true},
 {"name":"render","http":200,"ok":true},
 {"name":"tts","http":200,"ok":true},
 {"name":"llm","http":200,"ok":true}
],
"checks":[
 {"name":"voice","voice":"zh_meet_m01","ok":true},
 {"name":"cache","avatar":"wave_stage_man","clips":9,"ok":true}
]}
```

再跑一次真实浏览器（必须）：

1. 硬刷新 `https://<host>:8010/host.html`；
2. 打开画面；
3. 有音频设备：麦克风/电脑声音 → 开始听会；
4. 没有音频设备：仅播放（不听会）；
5. 让开场白播完，手动发一句，结束并出纪要；
6. 确认纪要文件出现、`running=false`。

## 7. 常用 Agent 命令

```bash
./deploy/agent/deploy.sh status --json
./deploy/agent/deploy.sh logs app
./deploy/agent/deploy.sh bootstrap --dry-run --assets /srv/kunyu/bundle
./deploy/agent/deploy.sh prebuild-cache --dry-run
./deploy/agent/deploy.sh backup
./deploy/agent/deploy.sh rollback /srv/kunyu/backups/xxx.tar.gz
./deploy/agent/deploy.sh down --keep-volumes
```

## 8. 验证状态（2026-12-04，150 实机）

| 项 | 状态 |
|---|---|
| `preflight --json`（init + export + compose 后） | **missing=[]**；仅 5 个旧栈端口 `warn` |
| `verify`（对现网 host 栈） | app/asr/render/tts/llm 全部 HTTP 200 |
| 模型布局/证书/镜像 digest 检查 | 通过 |
| `compose.yaml` YAML 解析 | 通过 |
| `app` 镜像构建 | **成功** `kunyu-app:demo` 25.5GB（本地 `vllm-omni` base + cp311 wheelhouse；默认 `Dockerfile` 已改为该路径，`Dockerfile.cpu` 保留通用 Python 基础） |
| `asr` 镜像构建（离线 wheelhouse） | **成功** `kunyu-asr:demo` 24.4GB；`--no-index` 构建；首次因 `opentelemetry-api 1.46` 与 FastAPI telemetry 不兼容，已 pin `1.45.3` 重建并 healthy |
| `render` 镜像构建（离线 wheelhouse） | **成功** `kunyu-render:demo` 25GB；`--no-index` 构建 |
| `docker compose config`（v5.8.1） | **通过**（full/core profiles、app/asr/render/tts/llm 解析正常） |
| `docker compose -f compose.rehearsal.yaml up app+asr`（预演 tag） | **成功**：18001/18000 均 healthy；app `/api/host/status` 200，asr `/healthz` 200 |
| 同上，生产 tag `kunyu-app:demo` + `kunyu-asr:demo` | **成功**：app/asr 均 healthy；start 200；browser 采集 512 帧/12s；max gap 32ms；stop 200 |
| 预演 E2E（app+asr 容器 + host render/TTS/LLM） | start 200；513 帧/12s；max gap 35ms；browser 采集 520 帧/max gap 36ms；stop 200 |
| 预演 UI（headless Chromium） | 「仅播放」可点；video readyState=4/1280×698/currentTime=13.2；结束出纪要 |
| `render` 容器实跑（卡 7 蓝绿 + 真实 compose render） | **PASS**：`kunyu-render:demo` / 18930；load 10.6s；首次 34.7s（CANN 编译）；warm 10.56s→3.2s；`prewarm-render` 200（fixture 必须 2.4s，1s 会 OOM）；必须挂可写 `kernel_meta` |
| app+asr+render 三容器 E2E（卡 7，host TTS/LLM） | **PASS**：start 200；ASR true；504 帧/12s；max gap 46ms；stop 200 |
| `docker compose up` 全栈 | **tts/llm 容器未实跑**（卡 2/4/5 被现网占用）；app+asr+render 已蓝绿实跑，full 仍需蓝绿机/停旧栈窗口 |
| 150 现网 systemd 播放/听会 | 已实测（见 `RUNBOOK.md`） |

### 8.1 播放性能版（2026-12-06）

| 项 | 状态 |
|---|---|
| `compose.yaml` 默认值 | 已改为 `wave_stage_man` + `zh_meet_m01` + audio-first + 1.28/1.6/1.2s + 0.9 reserve |
| `docker compose config` | **通过**（app 挂 `render/code/data/avatars/wave_stage_man`；render `MUSETALK_AVATAR_ID=wave_stage_man`） |
| `preflight`（测试状态目录） | **missing=[]**；`voice:zh_meet_m01`、`cache`、`playback:prebuffer` 检查生效 |
| `prebuild-cache --dry-run` | **通过**；m01 9 条全部命中（生产缓存）或计划 9 条（空缓存） |
| `verify` | 5 端点 200；`voice=zh_meet_m01 ok`、`cache=18 clips ok` |
| `bootstrap --dry-run` | **通过**；只打印步骤，不写文件 |
| 另一台服务器实机 `up` | **未跑**；一键顺序已固化，仍需物理搬运/NPU 首次编译窗口 |

### 8.2 音画对齐 + 30fps（2026-12-07）

| 项 | 状态 |
|---|---|
| 输出帧率 | **30fps**：应用 `.env` `KUNYU_RENDER_FPS=30`；render 容器 `MUSETALK_FPS=30`、`MUSETALK_SOURCE_FPS=25` |
| 首片屏障 | 首片 `/render` 返回后才开音频时钟；`REMOTE_RENDER_AUDIO_FIRST_DECODE_LEAD=0.2` |
| 150 实测 | 1.28s 片 render 0.96s、1.6s 片 1.08s；浏览器 1920×1080 解码 **30.0fps**，丢包 0 |
| 对齐 | trace 修复前 audio 早于 video 750–1843ms；修复后 `render_first_video` → `webrtc_audio_start` **1–3ms** |
| 回滚 | 应用和 render 同时设回 25fps；只改一边会音画变速 |

详见 `PLAYBACK-AVSYNC-30FPS-20261207.md`。

**已知未验证/边界**（承接上面 §9）：

- 150 生产是 host systemd，不是本包 compose；`bootstrap` 只在本机做过 dry-run。
- 另一台服务器的 CANN/驱动、卡号、LLM 路径必须与 150 同构；`preflight` 只查存在，不查卡空闲。
- 60 分钟长稳、真实 Windows 麦克风/系统音频/Wi-Fi、多人抢话未测。
- m01 音色 TTS 基线与 voice signoff 尚未正式签核；v2 render 基线已批准（`BASELINE-CHANGE-20261206-V2`）。
- 代码只在 150 的 `/root/kunyu-app` 维护并 push GitHub；不再有从 Windows 工作树覆盖 150 的路径（`sync-150.sh` 已删除）。

## 9. 已知未验证/边界

1. **150 已装 Compose v5.8.1，`config` 通过**；但真正的 `up` 尚未跑过（端口/NPU 被现网占用），这是本包最大的未验证项。
2. `render` 容器已在**卡 7 蓝绿**实跑（load 10.8s、首次 34.7s 编译、warm 10.56s→3.2s；app+asr+render E2E 504 帧/max gap 46ms）；现网卡 6 仍 host systemd，未切换。
3. `app` 镜像已用本地 `vllm-omni` base + cp311 wheelhouse 构建成功；但它是 25.5GB（继承 vllm 依赖），与 vllm 内部包存在版本告警（app 不调用 vllm）。`Dockerfile.cpu` 的小基础镜像路径仍受 Docker Hub 网络限制，未验证。
4. 权重来源/许可以现场为准；manifest 记录路径和大小，不代替授权。
5. 本包不包含 170GB LLM 权重，也不包含 `SENSETIME_*` 密钥。
6. GitHub 拉取只同步代码，不管理模型/镜像/容器；本包文件与现网热修要分提交推送。

## 10. 蓝绿预演（不占现网 8010/18800/18830）

现网 150 的 8010/18800/18830/8002/18010 和 NPU 卡被生产占用，不能直接 `up`。预演用**备用端口 + 现有 host 服务**：

- app 容器：`18001`（HTTPS）
- asr 容器：`18000`
- render：仍用 host `18830`（不新增 NPU 容器）
- TTS/LLM：仍用 host `8002`/`18010`

```bash
cd deploy/docker
# 这是预演配置，不是正式 compose.yaml
docker compose -f compose.rehearsal.yaml config --quiet
docker compose -f compose.rehearsal.yaml up -d --build
docker compose -f compose.rehearsal.yaml ps

curl -k -sS https://127.0.0.1:18001/api/host/status
curl -sS http://127.0.0.1:18000/healthz
```

预演配置在：

- `deploy/docker/compose.rehearsal.yaml`
- app 配置 `/srv/kunyu-rehearsal/config.yaml`（`listenport: 18001`、`ssl_cert: /app/certs/...`、`render_url: http://127.0.0.1:18830`）
- app/asr 镜像：`kunyu-app:rehearsal` / `kunyu-asr:rehearsal`

停止预演（不影响现网）：

```bash
cd deploy/docker
docker compose -f compose.rehearsal.yaml down
```

**整栈蓝绿（有 4 张空闲卡时）**：compose 的端口已全部参数化；改 `.env` 并同步改 state/config.yaml：

```bash
APP_PORT=18001 ASR_PORT=18000 RENDER_PORT=18930 TTS_PORT=18002 LLM_PORT=18011 \
RENDER_URL=http://127.0.0.1:18930 \
docker compose --profile full up -d --build
./deploy/agent/deploy.sh prewarm-render   # 首次 CANN 编译约 35s；缓存后 3.2s/10.56s
```

state/config.yaml 要同步改 `listenport: 18001`、`render_url: http://127.0.0.1:18930`、`TTS_SERVER: http://127.0.0.1:18002`。150 上卡 2/4/5 仍被现网占用，full 整栈只能在蓝绿机/停旧栈窗口做。

**render 容器已在卡 7 蓝绿实跑**：`/dev/davinci7`、18930、`kunyu-render:demo`；必须挂可写 `kernel_meta`（否则 CANN 500），首次请求约 35s 编译，warm 10.56s→3.2s。现网 8010/卡 6 未被改动；正式 full 的 render 默认卡 6 会冲突，蓝绿需 `RENDER_NPU=7`，TTS/LLM 容器仍受卡 2/4/5 限制。

## 11. 离线/国内源（现场不下载）

| 资产 | 包内路径 | 大小 | 用途 |
|---|---|---|---|
| Compose v5.8.1 aarch64 | `deploy/bin/docker-compose-linux-aarch64` | 30MB | 直接复制到 `~/.docker/cli-plugins/docker-compose`，不联网 |
| app cp311 wheels | `deploy/docker/app/wheels` | 168MB | app 镜像 `--no-index --find-links` |
| asr cp311 wheels | `deploy/docker/asr/wheels` | 36MB | asr 镜像同上 |
| render cp311 wheels | `deploy/docker/render/wheels` | 72MB | render 镜像同上 |
| 静态 ffmpeg 7.0.2 | `deploy/bin/ffmpeg` + `deploy/docker/render/bin/ffmpeg` | 49MB ×2 | app/render 不依赖 apt/系统 ffmpeg |
| 离线验证 | `docker build --network=none` | — | app/asr/render 全部构建成功；app+asr 离线镜像在 18001/18000 healthy，browser E2E 524 帧/max gap 27ms，stop 200 |

**重新生成 wheelhouse（有网时）**：

```bash
PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple python -m pip download -r deploy/docker/app/requirements.app.lock   --only-binary=:all: --python-version 311 --implementation cp --abi cp311   --platform manylinux2014_aarch64 --platform manylinux_2_17_aarch64   --platform manylinux_2_28_aarch64 --platform manylinux_2_34_aarch64   -d deploy/docker/app/wheels
```

ASR/render 同理，requirements 分别在 `deploy/docker/asr/requirements.txt`、`deploy/docker/render/requirements.txt`。

**基础镜像**：app/asr/render 全部用本机已有的 `quay.io/ascend/vllm-omni:v0.20.0`（24.2GB），不再依赖 Docker Hub 的 `python:3.10-slim`；LLM 用 `quay.nju.edu.cn/ascend/vllm-ascend`。新机器离线搬运：

```bash
bash deploy/images/save-images.sh /srv/kunyu/images
# 目标机
for f in /srv/kunyu/images/*.tar; do docker load -i "$f"; done
```

> 只搬 app/asr/render 不够，目标机还需要 vllm-omni/vllm-ascend 基础镜像；这两个最大（24GB+33GB），已包含在 `save-images.sh`。
