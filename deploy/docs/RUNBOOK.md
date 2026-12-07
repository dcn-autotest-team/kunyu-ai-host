# 运维 Runbook — 鲲语 150

> 适用：`192.168.41.150` / aarch64 / 8×910B4-1；当前生产是 **host systemd + host 进程**，不是 Docker Compose。
> 本文件只写当前可执行事实；Docker 目标见 `AGENT-DEPLOY.md`；踩坑时间线/证据见 `PITFALLS.md`。

## 1. 拓扑（当前生产）

| 端口 | 服务 | 进程/单元 | 模型/设备 | 日志 |
|---|---|---|---|---|
| 8010 | 应用 + 浏览器 WebRTC | `systemd kunyu-app` | 代码 `/root/kunyu-app`；HTTPS 自签 | `/var/log/kunyu-ai-host/livetalking.log` |
| 18830 | MuseTalk 渲染 | `systemd musetalk-render` | NPU 卡 6，`/root/musetalk-poc` | `journalctl -u musetalk-render` |
| 8002 | Qwen3-TTS | 容器 `prod-tts` | NPU 卡 2，`quay.io/ascend/vllm-omni:v0.20.0` | `docker logs prod-tts` |
| 18010 | qwen35b LLM | 容器 `llm35b`（host network） | NPU 卡 4/5，`vllm-ascend` | `docker logs llm35b` |
| 18800 | SenseVoice ASR | host 进程 `/root/asr-service/server.py` | CPU | `journalctl` 无；进程 stderr / `/root/asr-service` |
| 8001 | Qwen3-ASR（独立服务/评估用；主持链路当前未接） | 容器 `prod-asr` | NPU 卡 1 | `docker logs prod-asr` |
| 18080 | 旧 host-svc 2D 兜底 | host 进程 | LAM/2D | 非本链路，保留 |

**一个节目、多观众**：8010 只保留一路数字人渲染。第二个页面通过 `MediaRelay` 订阅同一节目，不新建 avatar/渲染线程，也不会关掉正在播的会议；刷新/切页用 `resume` + `viewer_id` 接回同一会话，只替换自己那一路。WHEP 外部集成仍保持显式 sessionid 独占。详见 `STAGE-MULTIVIEW-20261207.md`。

## 2. 今天已加载的运行时配置（必须知道）

| 项 | 值 | 作用 |
|---|---|---|
| `MUSETALK_BATCH` | **32**（systemd drop-in `/etc/systemd/system/musetalk-render.service.d/batch.conf`） | 30fps 下 1.28s 片约 0.96s、1.6s 片约 1.08s |
| `KUNYU_RENDER_FPS` / `MUSETALK_FPS` | **30 / 30**（`/root/kunyu-app/.env` + render drop-in `fps.conf`） | 播放器、渲染服务、缓存播放必须一致；只改一边会音画变速 |
| `omni_tts_prebuffer_sec` | **1.92**（`/root/kunyu-app/config.yaml`） | m01 稳定值；1.28 为基线，1.92 消除长句 157/275ms 空洞 |
| `REF_FILE` | **`zh_meet_m01`**（周明远 · 清朗男声） | 默认音色；m02 缓存保留回退；f03 已退役 |
| `REMOTE_RENDER_AUDIO_FIRST` | **1**，首片等 render 后才开音频时钟，`DECODE_LEAD=0.2`，lookahead 0.25 | 修复音快嘴慢；首片 1.28s、后片 1.6s、下限 1.2s |
| `stun` | `''`（LAN 无 STUN） | 首次连接不再等 5s；外网仍需 TURN |
| 固定缓存 | `meeting_host/cache/clips/wave_stage_man`，**m01 9 + m02 9** | 固定话术 0.24–0.26s；换音色必须重建 |
| `_remote_tts_generation` | `tts/base_tts.py` | 打断/旧句帧不混入新句 |
| `capture=none` | `host/runner.py` + `web/host.html` | 「仅播放（不听会）」；无音频设备也能开会 |
| 节目/观众 | `server/rtc_manager.py` `_programs` + `MediaRelay` | 多屏共享单路渲染；WHEP 仍独占 |
| 会话续接 | `resume` + `viewer_id`（`web/host.html`/`web/index.html`） | 刷新/切页接回，只替换本标签页连接 |
| 页面自动重连 | `web/host.html` | 连接失败后 1.5s 尝试 `connect(true)` + `rebind` |

**这些是 150 热修，不在 git HEAD。** 快照：`/root/kunyu-backups/kunyu-demo-snapshot-20261204-1612.tar.gz` 和 `SHA256SUMS-final`；2026-12-06 播放补丁已整理为 `PLAYBACK-CHAT-V2-20261206.patch`，发布前需回灌 Windows 源仓。

## 3. 体检（30 秒）

```bash
# 单元
systemctl is-active kunyu-app musetalk-render
systemctl show kunyu-app musetalk-render -p NRestarts,ActiveEnterTimestamp

# 端口/进程
ss -ltnp | grep -E ':8010|:8002|:18010|:18800|:18830'

# HTTP
curl -k -sS https://127.0.0.1:8010/api/host/status
curl -sS http://127.0.0.1:18830/health
curl -sS http://127.0.0.1:18800/healthz
curl -sS http://127.0.0.1:8002/v1/audio/voices
curl -sS http://127.0.0.1:18010/v1/models
```

期望：前三个 200；`/api/host/status` 的 `running=false` 且 `brain=null/closed`（没人开会）；TTS/LLM 200。

## 4. 启停

```bash
# 应用（会断开页面；会议中不要重启）
systemctl restart kunyu-app

# 渲染（首次约 8s 加载；卡 6）
systemctl restart musetalk-render

# TTS/LLM（容器；TTS 重建会丢容器内音色，需 seed）
docker restart prod-tts
docker restart llm35b

# ASR 18800（host 进程）
cd /root/asr-service && nohup /root/asr-venv/bin/python server.py >/tmp/asr18800.log 2>&1 &
```

停止应用前先确认没有会议：

```bash
curl -k -sS https://127.0.0.1:8010/api/host/status | grep -o '"running": [a-z]*'
```

## 5. 常见故障

### 5.1 右上角「未连接」/ 数字人突然不说话

1. 先看 `/var/log/kunyu-ai-host/livetalking.log` 最后 50 行：
   - `Single-session policy: closing ...` → 另一个页面/测试连进来。现在策略已改为拒绝新页面，不再关进行中的会议；确认没有第二个标签页/回归测试。
   - `Connection state is closed` + `Removing session` → WebRTC 掉线；页面应自动重连，没接回点「重新连接画面」。
2. 页面刷新/硬刷新后，会议若还在后台，会显示「会议仍在进行」；点「打开画面」接回。
3. 不要开两个页面；不要同时跑其他 Agent 的测试。

### 5.2 找不到音频设备 / 不能开始

- 点 **「仅播放（不听会）」**：不连 ASR、不开音频设备，主持人照常播。
- 要听会：必须用麦克风或「电脑声音」（共享时勾选“分享系统音频”）；150 没有声卡，不能用服务端采集。

### 5.3 首声慢/句间顿

- 看 `journalctl -u musetalk-render` 的 `/render` 时间和 `[RemoteM150] chunk audio=... render=...`。
- `render` 应约 0.76–1.05s/1.6s；若 3–4s，检查 `MUSETALK_BATCH` 是否仍是 32、`.env` 的 `REMOTE_RENDER_CHUNK_SEC=1.6`/`CHUNK_MIN=1.2` 是否被旧值覆盖，卡 6 是否被别的任务占用。
- TTS 看 `docker logs prod-tts` 和 `OmniTTS first sound`；`omni_tts_prebuffer_sec` 现为 1.92，不要改回 1.28 以下（1.28 是基线，1.92 消除 m01 长句 157/275ms 空洞）。
- 检查 `.env`：`REMOTE_RENDER_AUDIO_FIRST=1`、`STARTUP_RESERVE=0.9`、`FIRST_CHUNK=1.28`；若 audio-first 被关，首声会重新叠加首片渲染。
- 固定话术慢：确认缓存是 m01（9 条）且 `REF_FILE` 与缓存音色一致；换音色后用 `deploy/agent/deploy.sh prebuild-cache` 重建。
- 仍顿：先 `systemctl restart musetalk-render`；再 `systemctl restart kunyu-app`（会议中不要）。

### 5.4 TTS 报错/降级

```bash
curl -sS http://127.0.0.1:8002/v1/audio/voices
docker logs prod-tts --tail=100
```
- 500/timeout：TTS 单卡约 1 路；不要并发合成。
- 音色丢：容器 `restart` 保留；`rm` 重建丢，用 `deploy/agent/deploy.sh seed-voices` 或 `/root/prod/seed_voices.sh` 重灌（默认 `zh_meet_m01`；m02 需 `--include-retired`）。
- 音色与缓存必须一致：`REF_FILE` 改 m02/f03 后，固定话术缓存不会自动命中，必须 `prebuild-cache`。

### 5.5 ASR/LLM 不可达

- `curl http://127.0.0.1:18800/healthz`；`curl http://127.0.0.1:18010/v1/models`。
- 应用会报 `asr_error`/`error`；LLM 失败时主持会走兜底/固定话术。
- 重启对应服务；不要重启整个 150。

### 5.6 页面被覆盖/代码被冲掉

- 症状：新功能（仅播放按钮、单会话保护）消失；`VERSION` 仍是 `620b943...-audiohotfix-ttshotfix`。
- 原因：其他 Agent/`sync-150.sh` 覆盖 `/root/kunyu-app`。
- 处理：从快照恢复 `web/host.html`、`host/*`、`server/rtc_manager.py`、`config.yaml`；或从 `host.html.demo-final` 拷回。**演示前冻结，不许 sync。**

### 5.7 收尾慢

`/api/host/stop` 常需 13–21s（收尾话术+纪要）。页面按钮超时 60s；不要连续点两次。

### 5.8 收音准确率/长稳（已知边界）

- 2026-12-05 实测：256s 合成 WAV 长稳无报错、无内存单调增长；Qwen3 可选后端也跑过 256s（CER 26.05%），但真实麦克风/系统音频尚未验收。
- 干净真实会议片段直接 ASR CER 约 24%（SenseVoice）/19%（Qwen3），经主持链路约 32%（SenseVoice）/26%（Qwen3+重叠）。
- 18s 硬切已加 `HOST_ASR_SPLIT_OVERLAP_SEC=0.5` 尾部重叠+去重；**已于 2026-12-05 00:58 重启 8010 部署，30s 生产烟测 CER 30.25%/出现“我们社区”**。
- `HOST_ASR_BACKEND=qwen3` 可切 Qwen3 8001（`host/qwen_asr.py`），但没有自动 fallback；当前生产仍是 `kuntai`，演示前不要切。
- 主持人播报期间 `_gated_frame` 会置零上行音频（防自回声），同时说话的人不会被转写；演示时避免抢话。
- 证据与复现见 `ASR-ACCURACY-LONGRUN.md`。

## 6. 演示当天清单

**前一晚**
- [ ] 冻结代码：不 commit/sync/重启；其他 Agent 停掉。
- [ ] 跑一次 10–15 分钟彩排：仅播放 + （如需）麦克风/电脑声音。
- [ ] 快照：`/root/kunyu-backups/kunyu-demo-snapshot-20261204-1612.tar.gz`。
- [ ] 录屏/录音留档。

**开场前 15 分钟**
- [ ] `systemctl is-active kunyu-app musetalk-render` 都 active，NRestarts 不增长。
- [ ] 5 个 health 全 200；`running=false`；`/api/admin/sessions` 为空。
- [ ] 只开一个浏览器标签；硬刷新。
- [ ] 打开画面 → 仅播放 → 等开场白完整播完 → 手动一句 → 结束出纪要。
- [ ] 若需听会：在演示电脑上实测麦克风/共享音频；失败则改用仅播放。
- [ ] 不要再跑 `sync-150.sh`、不要再开第二个页面/测试。

## 7. 回滚

```bash
# 代码/配置快照
tar tzf /root/kunyu-backups/kunyu-demo-snapshot-20261204-1612.tar.gz | head
# 恢复 app 代码（注意会覆盖热修；先确认）
tar xzf /root/kunyu-backups/kunyu-demo-snapshot-20261204-1612.tar.gz -C /root/kunyu-app
systemctl restart kunyu-app

# 渲染批大小回退（若 batch32 有问题）
rm /etc/systemd/system/musetalk-render.service.d/batch.conf
systemctl daemon-reload && systemctl restart musetalk-render

# 单文件恢复
cp /root/kunyu-backups/host.html.demo-final /root/kunyu-app/web/host.html

# 回退音色（m02 缓存已保留）
# 1) config.yaml REF_FILE: zh_meet_m02
# 2) deploy/agent/deploy.sh seed-voices --include-retired
# 3) 固定缓存已含 m02 9 条；无则 deploy.sh prebuild-cache --voice zh_meet_m02

# 回退形象（a36）
# 恢复 /root/kunyu-backups/avatar-wave-neutral21-20261206-023801/；
# render drop-in MUSETALK_AVATAR_ID=a36、config.yaml avatar_id=a36、kunyu-app --avatar_id a36。

# 回退 f03 旧缓存
# cp -a /root/kunyu-backups/playback-20261206/wave-cache-f03-v1-restored/* \
#   /root/kunyu-app/meeting_host/cache/clips/wave_stage_man/
```

数据（纪要/KB/admin.db/音色）不在快照里，单独备份：
```bash
tar czf /root/kunyu-backups/state-$(date +%F).tar.gz -C /root/kunyu-app \
  data meeting_host config.yaml .env certs
```

## 8. 不要做的事

- 不要在会议中 `restart`/`sync`/`docker rm`。
- 不要开两个 8010 页面；不要跑回归测试抢唯一会话。
- 不要停卡 0–3 上他人的 ASR/TTS/LLM 服务；只动本项目卡 6/卡 4-5/容器。
- 不要把 `.env`、证书、SENSETIME key 提交到仓库。
- 不要把“Dockerfile 存在”写成“Docker 部署已验证”；当前 150 没有 compose，`up` 尚未实跑。
