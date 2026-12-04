# 鲲语 AI 会议主持 — Agent 交接说明

> 本文件面向接手本项目的任意 agent。只写可执行事实与命令；当前状态以文中日期 + 实际核查为准。
> 最后核对：2026-12-04。

## 1. 部署拓扑（当前）

- **源码唯一真身**：本仓库 `D:\agent\kunyu-ai-host`（git，main）；改动先在这里提交。
- **GitHub**：`https://github.com/dcn-autotest-team/kunyu-ai-host`（main），已登录 `gh` 账号 `dcn-autotest-team`。
- **主部署：150 服务器**（`ssh kuntai` = root@192.168.41.150）
  - 应用：`/root/kunyu-app`，systemd `kunyu-app.service`（Restart=always），HTTPS **8010**
  - 渲染：`/root/musetalk-poc`，systemd `musetalk-render.service`，卡 6，`0.0.0.0:18830`
  - TTS：`127.0.0.1:8002`（Qwen3-TTS，音色 `zh_female_ref1`）
  - ASR：`127.0.0.1:18800`（SenseVoice CPU；主持链路 `HOST_ASR_BACKEND=kuntai`）
  - LLM：`127.0.0.1:18010/v1`（qwen35b，卡 4/5，**LLM_DISABLE_THINKING=1**；上下文 8192）
  - 访问：`https://192.168.41.150:8010/host.html`（自签证书，浏览器首次需信任）
- **本机 8010**：仍保留为回退（本机 4090 + 本地 musetalk），在用户确认 150 稳定前不要停。

## 2. 代码同步（必须按此流程）

150 不能认证 GitHub（私有仓库），因此用“本地提交 → SSH archive 覆盖”的单向同步：

```bash
# 1) 本地先 commit（同步只取 git HEAD，未提交改动会被拒绝）
git add <files> && git commit -m "..." && git push origin main

# 2) 同步到 150：自动写 VERSION、重启、健康检查（已一致则跳过）
bash scripts/sync-150.sh

# 只检查是否一致（不一致退出码 1）
bash scripts/sync-150.sh --check

# 版本号一致也强制覆盖 / 只同步不重启
bash scripts/sync-150.sh --force
bash scripts/sync-150.sh --no-restart
```

脚本行为与边界：
- 覆盖 `/root/kunyu-app` 的代码文件，**排除** `config.yaml`、`.env`、`certs/`、`data/`、`meeting_host/`、`venv/`、`logs/`（这些是 150 部署专属，不能被仓库版本冲掉）。
- 覆盖后写 `/root/kunyu-app/VERSION` = 提交号；重启 `kunyu-app.service`；轮询 HTTPS `/api/host/status` 直到 200，并确认 `systemctl is-active`。
- **不要直接在 150 上改代码**：下一次同步会覆盖。要改就改本地仓库，提交后同步。
- 若改了 `config.yaml` 的**结构**（新增配置项），需要手工在 150 的 `/root/kunyu-app/config.yaml` 补对应键（同步不会覆盖它）。

核对三处一致：

```bash
git -C D:/agent/kunyu-ai-host rev-parse HEAD
ssh kuntai 'cat /root/kunyu-app/VERSION'
# 期望三者相同（GitHub main 用 git ls-remote 或网页核对）
```

## 3. 150 运行时要点（踩过的坑）

- **HTTPS 自签证书**：`/root/kunyu-app/certs/{cert,key}.pem`；浏览器采集（麦克风/系统音频）要求安全上下文，必须用 `https://` 或 localhost 隧道访问，`http://IP` 下 `navigator.mediaDevices` 不可用。
- **浏览器收音**：150 没有声卡，页面用 `getDisplayMedia`（电脑声音，共享时必须勾选“分享系统音频”）或 `getUserMedia`（麦克风）采集，经 WebSocket `/api/host/audio` 推 16k PCM；刷新后需要重新共享。服务端 `soundcard` 不可用属正常。
- **单会话闸门**：同一时间只允许一个页面连 8010。会议中开第二个页面会被拒绝（提示“同一时间只允许一个页面”）；空闲旧页面会在下一次连接时被自动回收。不要开两个标签页。
- **TTS 防卡顿配置**（150 config）：`omni_tts_prebuffer_sec: 1.5`、`omni_tts_initial_codec_chunk_frames: 8`；`tts: omnitts`。不要改回纯流式，会造成句内断音。
- **渲染延迟已知限制**：remote_m150 走整句 mp4（TTS 整句 ~9s + 渲染 ~4.4s，首声约 14s）。短句流水线优化未做；不要把它当成已达标。
- **aiortc 依赖必须锁版本**（150 venv）：`aiortc==1.15.0`、`av==17.1.0`、`pylibsrtp==1.0.0`、`aioice==0.10.2`、`cryptography==44.0.3`、`pyOpenSSL==25.0.0`。cryptography 51 会让 DTLS 卡在 connecting、0 帧。
- **卡 6 首启超时**：`musetalk-render` 首次加载偶发 `Vector core execution timed out (507034)`，systemd 会自动重启兜住；若 `NRestarts` 快速增长再换卡 7/报修。
- **LLM**：`MAGPIE_BASE_URL=http://127.0.0.1:18010/v1`、`HOST_LLM_MODEL=qwen35b`、`LLM_DISABLE_THINKING=1`。Magpie（141）从 150 不可达。qwen35b 上下文 8192，长会议需截断（代码已对主持问答截断 4000 字符）。
- **数据位置**：`/root/kunyu-app/data/admin.db`；`data/avatars/a36` 软链到 `/root/musetalk-poc/code/data/avatars/a36`；纪要 `meeting_host/minutes`；KB `meeting_host/kb`。
- **本机 8010 启动**：`powershell -ExecutionPolicy Bypass -File scripts/start_windows.ps1 -AvatarId a36 -Port 8010`；若系统代理开启，确保 `NO_PROXY` 含 `192.168.41.150` 与内网网段（脚本已补）。

## 4. 验收命令

```bash
# 150 应用与版本
ssh kuntai 'systemctl is-active kunyu-app musetalk-render; cat /root/kunyu-app/VERSION'
# 150 状态（HTTPS）
curl -k -sS https://192.168.41.150:8010/api/host/status
# 渲染服务
curl -sS http://192.168.41.150:18830/health
# 本机回退
curl -sS http://127.0.0.1:8010/api/host/status
```

真实会议验收：浏览器打开 150 的 `host.html` → 打开画面 → 收音设置选电脑声音 → 开始听会（共享屏幕并勾选音频）→ 说话看转写/主持回应 → 结束出纪要。录屏/录音文件在 150 的 `data/record/`。

## 5. 回滚

- 回退到本机演示：浏览器改开 `http://127.0.0.1:8010/host.html`（本机 8010 仍在跑）。
- 停 150 应用：`ssh kuntai 'systemctl stop kunyu-app'`；恢复：`systemctl start kunyu-app`。
- 代码回滚：本地 `git revert <commit>` → 提交 → `bash scripts/sync-150.sh`（会重新覆盖并重启）。
- 注意：同步不会恢复数据（纪要/KB/admin.db），数据回滚需单独备份。

## 6. 协作纪律

- 同一时间只允许一个写入者对 `D:\agent\kunyu-ai-host` 的代码文件负责；发现他人未提交改动先保留、不覆盖。
- 不动 150 上他人的服务/容器/卡（卡 0–5 有 ASR/TTS/llm35b；卡 6 是本项目渲染；卡 7 空闲但归属需确认）。
- 改动先提交再同步；生产变更一次一个执行者，不在会议进行中重启。
