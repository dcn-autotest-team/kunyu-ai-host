# 鲲语 AI 一键部署手册（2026-12-08 实测沉淀）

> 来源：w916（`192.168.41.54`，openEuler 24.03 / aarch64 / 4×910B4-64GB）从零到端到端跑通的完整过程。
> 目的：让任意 agent 按本文 + `deploy/agent/ai-deploy.sh` 在**一台新机器**上一次部署成功，不用重新试错。
> 与 `AGENT-DEPLOY.md`（compose 离线预演）互补：本文记录**宿主侧**环境陷阱与“非 compose”落地路径。

---

## 1. 目标环境基线（缺一不可）

| 项 | 基线值 | 检查命令 |
|---|---|---|
| 驱动 | **26.2.rc1**（CANN 9.3 镜像必需；26.1.1 下 `hcclGetRootInfo` 曾失败） | `cat /usr/local/Ascend/driver/version.info` |
| 固件 | **9.2.0.2.200** | `cat /usr/local/Ascend/firmware/version.info` |
| 服务器/架构 | KunTai R624 K2（Kunpeng 920）或同级 aarch64 服务器 | `dmidecode -t 1` / `uname -m` |
| NPU 卡 | ≥4 张 **Atlas 300I A2（300IA2，板卡 Part No. IT22PDHC）**，每卡 1 颗 Ascend 910B4-1（64GB HBM）；LLM/TTS/ASR/render 各一张（LLM 单卡 46G 权重 + ~25GB KV） | `npu-smi info` / `npu-smi info -t board -i 0` |
| 磁盘 | 根盘 ≥50G 给镜像；权重放数据盘（LLM 46G + TTS 4.3G + ASR 4.4G + render 5.5G） | `df -h` / `findmnt` |
| Docker | 有且可用（openEuler 上 `docker.service` 常为 **disabled**） | `systemctl is-active docker` |

驱动/固件升级（openEuler 用公开 rpm 仓库，无需登录）：

```bash
cat /etc/yum.repos.d/ascend.repo   # baseurl=https://repo.oepkgs.net/ascend/cann/$basearch/
dnf download Ascend910B-driver-26.2.rc1 Ascend910B-firmware-9.2.0.2.200
systemctl stop docker docker.socket          # 必须先停，否则 davinci_manager 被占，安装被拒
dnf install -y ./Ascend-hdk-910b-npu-firmware-9.2.0.2.200-1.noarch.rpm   # 先固件
dnf install -y ./Ascend-hdk-910b-npu-driver-26.2.rc1-1.aarch64.rpm       # 再驱动
reboot
```

---

## 2. 部署顺序（8 步，`ai-deploy.sh` 按此实现）

1. **预检**：驱动/固件/卡/端口/磁盘/镜像/权重/挂载点逐项判定，缺什么直接给修复命令并退出。
2. **数据盘**：确认权重盘已挂载且**写进 fstab**（否则重启即灾难，见 §3.3）。
3. **证书**：自签证书必须带 `subjectAltName=IP:<host>`（见 §3.9）。
4. **镜像**：`docker load`（离线包，或从源机 `docker save | pigz | ssh 'gunzip | docker load'`）。
5. **服务容器**：LLM → TTS → ASR → render，绑定固定卡与端口（参数见 §4）。
6. **应用**：写 `/etc/systemd/system/kunyu-app.service`（日志用 journal，见 §3.8）并 `enable --now`。
7. **等健康**：LLM 冷启 9–11 分钟、TTS ~5 分钟、ASR ~4 分钟、render ~1.5 分钟，轮询 5 端点。
8. **验证门禁**：5 端点 200 + 真实 TTS 合成 + 该音频送 render 出帧 + LLM 热态问答 <1.5s。

---

## 3. 实测踩过的坑（现象 → 根因 → 处理）

### 3.1 单卡容器里 `ASCEND_RT_VISIBLE_DEVICES` 必须写 `0`
- **现象**：`AssertionError: Invalid device id` / `set default device id failed, ret:107001`，容器起不来。
- **根因**：只 `--device /dev/davinciN` 时容器内只暴露一个设备，`ASCEND_RT_VISIBLE_DEVICES=N`（N 为宿主卡号）指向不存在的序号。
- **处理**：容器内一律 `ASCEND_RT_VISIBLE_DEVICES=0`，物理卡由 `--device /dev/davinciN` 决定。

### 3.2 HCCL 选网卡失败 → `HCCL_SOCKET_IFNAME=lo`
- **现象**：`RuntimeError: createHCCLCommOrigin ... hcclGetRootInfo(&hcclID), error code is 19 (call network api fail)`，vLLM 引擎初始化即崩。
- **根因**：宿主除管理口外多张卡口为 `DOWN`（如 `enp125s0f0-3`），HCCL 自动选口失败；显式传业务网卡名会变成 `error code 1 (parameter error)`。
- **处理**：单卡 TP=1 场景直接 `HCCL_SOCKET_IFNAME=lo`；多机/多卡再考虑 HCCN 网络配置。**与驱动版本无关，升级驱动不解决。**

### 3.3 权重盘不在 fstab → 重启后“权重消失”
- **现象**：重启后目录变空、`ls /data/xxx` 不存在、容器内模型路径 404；同机其他项目共用该盘的业务一起受影响。
- **根因**：数据盘原本手工 `mount`，`/etc/fstab` 无条目。
- **处理**：`blkid /dev/sdaX` 取 UUID → 写 `/etc/fstab`（`UUID=... /data xfs defaults 0 0`）→ `mount -a` 验证。**已被容器 bind mount 的，需要重启容器才能看到新挂载**。

### 3.4 `docker.service` 是 disabled
- **现象**：重启后所有容器消失，`docker ps` 为空。
- **处理**：脚本先 `systemctl is-active docker || systemctl start docker`；是否 `enable` 需与机器其他业务方确认。

### 3.5 装驱动被拒：`The davinci nodes are occupied by some processes`
- **根因**：docker 持有 `/dev/davinci_manager`（存在带 NPU 设备的容器，即使已停止的容器条目也会持有）。
- **处理**：`systemctl stop docker docker.socket` → 装驱动 → 重启 → `systemctl start docker`。

### 3.6 `gpu-memory-utilization` 给小了
- **现象**：`ValueError: No available memory for the cache blocks. Try increasing gpu_memory_utilization`。
- **处理**：ASR 1.7B 至少 `0.18`（150 用 0.7）；TTS omni 至少 `0.10`（150 不设，走默认）。模型 + 激活固定开销比按参数量估算的大。

### 3.7 MuseTalk 在共享卡上 HBM 膨胀 → `NPU out of memory`
- **现象**：短音频正常，长音频 `NPU out of memory ... reserved in total by PyTorch`。
- **处理**：`PYTORCH_NPU_ALLOC_CONF=expandable_segments:True`；`MUSETALK_BATCH` 共享卡降到 8、独占卡用 32；`kernel_meta` 必须**可写挂载**，否则 CANN 首次编译 500。

### 3.8 SELinux Enforcing 下 systemd `StandardOutput=append:` 起不来
- **现象**：`kunyu-app.service: Control process exited, code=exited, status=209/STDOUT`，日志文件为空。
- **处理**：改 `StandardOutput=journal` / `StandardError=journal`，用 `journalctl -u kunyu-app`。

### 3.9 自签证书必须带 SAN
- **现象**：浏览器直接拒绝、连“继续前往”都没有（`ERR_CERT_COMMON_NAME_INVALID`）。
- **处理**：`openssl req -x509 ... -addext "subjectAltName=IP:<host>,DNS:localhost"`；换 IP 后重签并重启应用。

### 3.10 openEuler 的 `findmnt` 不支持 `-q`
- **现象**：脚本首行误判“未挂载”直接 exit，后续步骤全部静默跳过。
- **处理**：用 `grep -q " /data " /proc/mounts` 判断挂载。

### 3.11 模型目录未挂载时，`--speculative-config`(MTP) 会报 HF 仓库错误
- **现象**：`OSError: Repo id must be in the form 'repo_name' or 'namespace/repo_name': '/models/xxx'`。
- **根因**：模型目录实际不可见，vLLM 走 transformers 在线解析本地路径。
- **处理**：先确认 `docker run --rm -v <weights>:/models <img> ls /models/<model>` 可见；可见后 MTP/Engram 均正常。

### 3.12 高频/并发 SSH 口令登录触发 sshd 限流
- **现象**：`Permission denied, please try again.`，几分钟后自行恢复。
- **处理**：ControlMaster 复用单连接（`-o ControlMaster=auto -o ControlPath=/tmp/x.sock -o ControlPersist=900`）；批量传输串行 + 失败重试；目标机无 rsync 时用 `tar | ssh 'tar -x'` 或 `ssh 'cat >'`。

### 3.13 复用他人正在使用的卡之前必须核对
- `npu-smi info`（每卡 HBM/进程）+ `ss -ltn`（端口）+ `docker ps`（谁在跑），确认目标卡与端口空闲；
- 停别人容器只用 `docker stop`（不要 `rm`），并先 `docker inspect` 备份到 `/root/kunyu-npu-backup/`；
- 若该机有他人实时运维（容器会被重新拉起），先沟通，别反复抢占。

---

## 4. 四卡参数表（已验证，性能与 150 现网对齐）

| 服务 | 卡 | 端口 | 镜像 | 关键参数 |
|---|---|---|---|---|
| LLM Qwen4-35B-A3B-w4a8 | 0 | 18010 | `quay.io/ascend/vllm-ascend:qwen4-35b-a3b` | `--max-model-len 131072 --max-num-seqs 32 --max-num-batched-tokens 8192 --gpu-memory-utilization 0.90 --enable-prefix-caching --enable-auto-tool-choice --tool-call-parser qwen4 --reasoning-parser qwen4 --compilation-config {"cudagraph_mode":"FULL_DECODE_ONLY"} --speculative-config {"method":"mtp","num_speculative_tokens":2} --engram-config {"cpu_offload":true,"dp_shared_memory":false} --additional-config {"enable_cpu_binding":true,"multistream_overlap_shared_expert":true} --async-scheduling`；env 追加 `HCCL_SOCKET_IFNAME=lo`、`HCCL_BUFFSIZE=1024`、`HCCL_OP_EXPANSION_MODE=AIV`、`OMP_PROC_BIND=false`、`OMP_NUM_THREADS=1`、`OPENBLAS_NUM_THREADS=1`、`VLLM_EXECUTE_MODEL_TIMEOUT_SECONDS=3000` |
| TTS Qwen3-TTS-1.7B | 1 | 8002 | `quay.io/ascend/vllm-omni:v0.20.0` | `vllm serve /work/weights/Qwen3-TTS-12Hz-1.7B-Base --omni --host 0.0.0.0 --port 8002 --served-model-name qwen3-tts --trust-remote-code`（不设 util；挂 `ref_1.wav` 与 speakers 缓存目录） |
| ASR Qwen3-ASR-1.7B | 2 | 8001 | `quay.nju.edu.cn/ascend/vllm-ascend:nightly-main-openeuler` 或 `quay.io/ascend/vllm-ascend:v0.23.0` | `--max-num-seqs 16 --max-model-len 32768 --gpu-memory-utilization 0.7 --allowed-local-media-path / --no-enable-prefix-caching --async-scheduling`；env `TORCH_DEVICE_BACKEND_AUTOLOAD=1` |
| render MuseTalk | 3 | 18830 | `kunyu-render:demo`（或 `:rehearsal`） | `MUSETALK_BATCH=32`、`MUSETALK_FPS=30`、`MUSETALK_SOURCE_FPS=25`、`MUSETALK_AVATAR_ID=tpl_meeting_room_man`、`PYTORCH_NPU_ALLOC_CONF=expandable_segments:True`；`musetalk` 目录 ro + `code/kernel_meta` rw |
| kunyu-app | — | 8010 | 宿主 venv（或 `kunyu-app:demo`） | `app.py --transport webrtc --model remote_m150 --avatar_id <同 render> --listenport 8010 --config config.yaml`；`TORCH_DEVICE_BACKEND_AUTOLOAD=0` |

app 侧性能参数（`config.yaml`/`.env`，直接沿用 150 文件）：`KUNYU_RENDER_FPS=30`、`REMOTE_RENDER_FIRST_CHUNK_SEC=1.28`、`REMOTE_RENDER_CHUNK_SEC=1.6`、`REMOTE_RENDER_CHUNK_MIN_SEC=1.2`、`OMNI_TTS_PREBUFFER_FLOOR_SEC=0.6`、`omni_tts_prebuffer_sec: 1.92`、`omni_tts_initial_codec_chunk_frames: 12`、`KUNYU_TTS_WARMUP=0`、`LLM_DISABLE_THINKING=1`。

---

## 5. 实测性能基线（w916，4×910B4-64GB，驱动 26.2.rc1）

| 项 | 数值 |
|---|---|
| LLM 冷启 | 570s（MTP 草稿 + Engram CPU offload + 131072 上下文，KV 25.05GiB） |
| LLM 热态短问答 | 0.83s / 1.00s（150 基线 0.70s / 1.05s） |
| TTS 冷启/首个合成 | 161s（CANN 首次编译）；热态 ~2.4s 音频 4.9s（含 1.92s 预缓冲） |
| render | 冷 45.8s；热 **0.88s / 0.86s**（46 帧 / 1.84s 音频 @30fps） |
| 单卡占用 | LLM 57.4GB / TTS 24.5GB / ASR 46.7GB / render 40.2GB（上限 65.5GB） |
| 五端点 | app 8010 / asr 8001 / tts 8002 / render 18830 / llm 18010 全 200 |
| app 健康字段 | `llm_error/tts_error/render_error/asr_error` 全 null |

---

## 6. 一键执行器

```bash
# 在目标机上（agent 把脚本 + 配置传过去后执行）
bash deploy/agent/ai-deploy.sh --config deploy/agent/targets/w916.conf --check   # 只预检
bash deploy/agent/ai-deploy.sh --config deploy/agent/targets/w916.conf --dry-run # 打印步骤
bash deploy/agent/ai-deploy.sh --config deploy/agent/targets/w916.conf           # 执行
bash deploy/agent/ai-deploy.sh --config deploy/agent/targets/w916.conf --verify-only  # 只跑验证门禁
```

退出码：`0` 成功；`2` 预检缺失（镜像/权重/挂载）；`3` 环境漂移（驱动/固件不匹配）；`4` 启动失败；`5` 验证失败。

---

## 7. 回滚

```bash
docker rm -f kunyu-llm kunyu-tts kunyu-asr kunyu-render
systemctl disable --now kunyu-app
# 驱动回滚（如需）：dnf install Ascend910B-driver-26.1.1 + Ascend910B-firmware-9.0.0.9.220，然后 reboot
```
