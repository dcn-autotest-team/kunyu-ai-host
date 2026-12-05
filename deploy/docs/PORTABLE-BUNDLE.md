# 可搬运 Bundle 计划（另一台 150 同构机）

> 这不是“已经搬过”的证明；是下一台服务器部署的精确清单、命令和预计时间。
> 当前已在 150 本机完成：离线 Compose 包、app/asr/render 镜像、app+asr 蓝绿预演。
> **未完成**：render/tts/llm 容器实跑、另一台机器全量搬运/`up`。

## 1. 要搬什么

| 类别 | 内容 | 大小 | 现场命令 |
|---|---|---|---|
| Compose | `deploy/bin/docker-compose-linux-aarch64` | 30MB | 包内，复制即可 |
| Python 依赖 | app/asr/render 三个 wheelhouse | 168+36+72MB | 包内，`--no-index` 构建 |
| 自定义镜像 | `kunyu-app:demo` 25.7GB、`kunyu-asr:demo` 24.4GB、`kunyu-render:demo` 25GB | 约 75GB | `docker save` / `docker load` |
| 基础镜像 | `vllm-omni:v0.20.0` 24.2GB、`vllm-ascend:nightly` 33.3GB | 约 57GB | `docker save` / `docker load` |
| 小模型 bundle | MuseTalk 3.9G + ASR 1.1G + TTS 4.3G + avatar 126M | 约 9.2GB | `MODE=copy export-current.sh` + rsync |
| LLM 权重 | `Qwen3.6-35B-A3B-w8a8` | 约 75GB（目录） | rsync/挂载 |
| 状态 | config.yaml、certs、data、meeting_host | 小 | tar/rsync |

**合计约 215GB**（132GB 镜像 + 9GB 小模型 + 75GB LLM；不含构建缓存）。这是物理传输，不是脚本能消除的时间。

## 2. 源机打包

```bash
cd /root/kunyu-app
# 1) 代码/文档/Compose/轮子
tar czf /srv/kunyu/bundle/kunyu-deploy.tar.gz deploy AGENTS.md

# 2) 镜像（约 132GB；磁盘先留够）
bash deploy/images/save-images.sh /srv/kunyu/bundle/images

# 3) 9GB 小模型
MODE=copy bash deploy/models/export-current.sh /srv/kunyu/bundle/models

# 4) LLM 权重单独（75GB）
rsync -a --info=progress2 /mnt/data1/models/Qwen3.6-35B-A3B-w8a8 \
  /srv/kunyu/bundle/models/llm/

# 5) 状态
tar czf /srv/kunyu/bundle/state.tar.gz -C /root/kunyu-app \
  config.yaml .env certs data meeting_host
```

## 3. 目标机导入

```bash
mkdir -p /srv/kunyu/{models,bundle,state}
tar xzf /srv/kunyu/bundle/kunyu-deploy.tar.gz -C /opt/kunyu
for f in /srv/kunyu/bundle/images/*.tar; do docker load -i "$f"; done
rsync -a /srv/kunyu/bundle/models/ /srv/kunyu/models/
rsync -a /srv/kunyu/bundle/models/llm/Qwen3.6-35B-A3B-w8a8 /mnt/data1/models/
tar xzf /srv/kunyu/bundle/state.tar.gz -C /srv/kunyu/
```

然后：

```bash
bash /opt/kunyu/deploy/agent/install-compose.sh
/opt/kunyu/deploy/agent/deploy.sh preflight --json
/opt/kunyu/deploy/agent/deploy.sh up --profile full
/opt/kunyu/deploy/agent/deploy.sh verify
/opt/kunyu/deploy/agent/deploy.sh seed-voices
/opt/kunyu/deploy/agent/deploy.sh prewarm-render   # 2.4s fixture；首次 CANN 编译 ~35s
```

## 4. 时间估算（不是承诺）

| 场景 | 预计 |
|---|---|
| 目标机已有镜像+权重，只做 load/解包/`up` | **15–40 分钟**（TTS/LLM vLLM 启动 90s–5min；render 首次加载约 10s；应用启动 10s） |
| 目标机需要 `docker load` 132GB 镜像 | 100MB/s≈22min；10MB/s≈3.7h |
| 75GB LLM 权重 | 100MB/s≈13min；10MB/s≈2h |
| 9GB 模型 | 100MB/s≈1.5min；10MB/s≈15min |
| 没有镜像，靠现场 build（有本地基础镜像+wheelhouse） | app≈5–10min、asr≈1–2min、render≈2–5min；仍需基础镜像 |
| 没有基础镜像，靠外网 pull | 57GB，取决于出口带宽；Docker Hub 已证明不可靠，必须预拉/预 load |

## 5. 另一台机器最容易卡的地方

1. **CANN/驱动版本不同** → render 的 `torch_npu` 可能起不来；必须同版本或先做 NPU 冒烟。
2. **卡号不同** → `.env` 里 `RENDER_NPU/TTS_NPU/LLM_NPUS` 必须改；`preflight` 只查设备存在，不查卡空闲。
3. **TTS 音色缓存** → 新容器没有 `zh_female_ref1`，必须 `seed-voices`。
4. **LLM 权重路径** → `KUNYU_LLM_MODELS_DIR` 必须指向实际 w8a8 目录。
5. **render 容器从未实跑** → 这是当前最大未知，不是搬运问题。
6. **证书/HTTPS** → `init` 可自签；浏览器首次信任。
7. **单页面/端口** → 目标机旧栈必须先停。

## 6. 结论

- 已经消除：Compose 下载、PyPI、Docker Hub 基础镜像、ASR 依赖漂移。
- 不能消除：约 140GB 物理传输、目标机 NPU/CANN 兼容、render/tts/llm 容器首次实跑。
- 因此：**不能保证“另一台服务器一定 15 分钟上线”**；能保证“不会卡在下载源和依赖解析”，但物理搬运和 NPU 实跑仍需窗口。
