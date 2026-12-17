# 鲲语一键部署包（Agent 客户端入口）

> 目标：让 Agent 在一台 150 同构昇腾机器上，**一条命令检查、一条命令拉起**模型服务、权重挂载和镜像；不靠手工记端口。
> 当前 150 现网仍是 **systemd + host 进程**，本包是“可搬走/可一键”的 Docker 目标；两套不能同时跑。

## 目录

```text
deploy/
├── agent/
│   ├── deploy.sh          # 入口：bootstrap/preflight/init/up/down/status/verify/logs/backup/rollback/seed-voices/prebuild-cache
│   └── contract.json      # Agent 可解析的命令/输出/退出码契约
├── cache/
│   ├── seed_wave_m01.json # 默认音色固定话术（prebuild-cache 输入）
│   ├── seed_wave_m02.json # 回退音色缓存种子
│   └── seed_rundown_annual180.json # 内置「年度启动会·180 分钟」节目单串词
├── docker/
│   ├── compose.yaml       # app + asr + render + tts + llm，profiles: core/full/tts/llm
│   ├── config.example.yaml # init 复制到 state/config.yaml（容器内路径）
│   ├── .env.example       # 复制为 .env；不提交真实密钥
│   ├── app/Dockerfile     # 应用镜像（WebRTC + host runner + TTS 编排）
│   ├── render/Dockerfile  # NPU 渲染镜像（MuseTalk on 910B4）
│   └── asr/Dockerfile     # SenseVoice CPU ASR
├── models/
│   ├── manifest.json      # 权重清单/来源/大小；不含 LLM 170GB
│   └── export-current.sh  # 把当前 150 的权重整理成 KUNYU_MODELS_DIR
├── images/
│   ├── images.lock        # vllm-omni / vllm-ascend digest
│   └── save-images.sh     # 离线导出镜像（约 57GB+）
└── docs/                  # Agent 部署、运维 runbook、模型/镜像清单
```

## 快速开始（有 compose 的机器）

```bash
cd deploy/docker
cp .env.example .env
$EDITOR .env                 # 改 state/models/NPU/镜像

cd ../..
# 模型/音色种子/缓存 + 状态（导出到 bundle 目录，再由 bootstrap 拷入 state/models）
MODE=copy bash deploy/models/export-current.sh /srv/kunyu/bundle/models /srv/kunyu/bundle/state
# 或把别处打包好的 models/state 直接放到 /srv/kunyu；LLM 权重单独放 KUNYU_LLM_MODELS_DIR

# 一条命令：init -> 拷贝 -> preflight -> up -> seed-voices -> prebuild-cache -> verify
./deploy/agent/deploy.sh bootstrap --profile full --assets /srv/kunyu/bundle
# 资产已在 /srv/kunyu 时：./deploy/agent/deploy.sh bootstrap --profile full

# 只检查/预览
./deploy/agent/deploy.sh preflight --json
./deploy/agent/deploy.sh bootstrap --dry-run --assets /srv/kunyu/bundle
```

离线预演细节见 `deploy/docs/AGENT-DEPLOY.md` §10–11；踩坑/证据/回滚见 `deploy/docs/PITFALLS.md`；另一台机器的搬运清单/时间见 `deploy/docs/PORTABLE-BUNDLE.md`。

打开 `https://<host>:8010/host.html`（自签证书）。

## 当前 150 的真实缺口（先看这里）

- **Compose 已离线打包**：`deploy/bin/docker-compose-linux-aarch64`（v5.8.1，30MB），`install-compose.sh` 先复制本地二进制，不再现场下载；没有匹配架构才走 ghfast/ghproxy/GitHub。
- **Python 依赖全部离线**：app/asr/render 的 cp311 wheelhouse 已放 `deploy/docker/*/wheels`（168/36/72MB），Dockerfile 用 `--no-index` 构建，不访问 PyPI。
- **`docker compose config` 通过**；`preflight` 现在 `missing=[]`。但 `full up` 未跑（端口/NPU 被现网占用）。
- **150 现网端口被 systemd/老容器占着**：8010/18800/18830/8002/18010。`up` 前必须先停旧栈；不要两套同时跑。
- **权重/形象/音色不在镜像里**：MuseTalk 3.6GB、wave_stage_man v2 131MB、ASR 1.1GB、TTS 4.3GB、voice-seeds 9.9MB、m01/m02 缓存 17MB、LLM 约 75GB，必须挂载/导出；`export-current.sh` 只整理布局，不下载。
- **播放性能默认值已写入**：`compose.yaml`/`.env.example` 默认 `wave_stage_man`、`zh_meet_m01`、audio-first、1.28/1.6/1.2s、prebuffer 1.92；换音色必须 `prebuild-cache`。
- **render 容器已实跑（卡 7 蓝绿）**：`kunyu-render:demo` 24.8GB；load 10.6s，首次 34.7s（CANN 编译），warm 10.56s→3.2s；必须挂可写 `kernel_meta`，首次用 `prewarm-render`。现网卡 6 仍是 host systemd，未切换。
- **app 镜像已构建**：`kunyu-app:demo` 25.7GB（本地 `vllm-omni` base + wheelhouse）；`Dockerfile.cpu` 的小基础路径受 Docker Hub 网络限制，未验证。

## 为什么权重不烘进镜像

镜像只装运行时；模型权重单独挂载：
- 换模型/音色不用重建镜像；
- 170GB LLM 权重不会被复制进镜像层；
- Agent 可以先 `preflight` 报缺哪个文件，而不是拉一个 30GB 镜像后才发现缺权重。

详见 `deploy/docs/MODEL-IMAGE-MANIFEST.md`。

## AI 一键部署（2026-12-08 新增）

新机器（含非 150 的裸机）从零部署，按实测沉淀走这一条路：

- 踩坑手册（驱动/固件基线、HCCL 选网卡、数据盘 fstab、单卡容器设备号等 13 条）：`deploy/docs/AI-DEPLOY-PLAYBOOK-20261208.md`
- 一键执行器（预检 → 计划 → 部署 → 验证门禁，退出码区分缺件/环境漂移/启动/验证失败）：`deploy/agent/ai-deploy.sh`
- 已验证的目标机配置：`deploy/agent/targets/w916.conf`（4×910B4，卡0 LLM / 卡1 TTS / 卡2 ASR / 卡3 render）

```bash
# 在目标机本机执行（agent 负责把脚本 + 配置 + 权重/镜像传过去）
bash deploy/agent/ai-deploy.sh --config deploy/agent/targets/w916.conf --check
bash deploy/agent/ai-deploy.sh --config deploy/agent/targets/w916.conf --dry-run
bash deploy/agent/ai-deploy.sh --config deploy/agent/targets/w916.conf
```

若目标机驱动/固件低于基线（26.2.rc1 / 9.2.0.2.200），执行器返回退出码 3 并给出升级命令，不会带病部署。
