# Show Control Plane v1 — 远程编导台（2026-12-06）

> 目标：把编导台从“远程按钮面板”升级为**权威演出控制面**：
> revision、Program/Preview、租约、幂等命令、审计、预检、故障恢复。
> 舞台页仍是唯一 WebRTC 渲染会话；编导台不建立第二路媒体。

## 1. 入口

| 页面 | 地址 | 说明 |
| --- | --- | --- |
| 编导台 | `/console.html` | 手机/平板/另一台电脑控场：租约、Preview/TAKE/PANIC/RECOVER、播报、录制、字幕、大屏、音频监看 |
| 舞台 | `/index.html` | 投屏电脑只放画面；自动探测 `/api/show/state`，有 v1 控制面就加载 `show-agent.js`，否则回退旧 `stage-control.js` |
| 强制 v1 | `/index.html?show_control=1` | 跳过探测，直接加载 ShowAgent |
| 强制 v0 | `/index.html?show_control=0` | 回退到旧编导台/`/api/control`，用于快速回滚 |
| 会议页 | `/host.html` | 听会/ASR/纪要仍在这里；页头有「远程控场」入口 |

## 1.1 主题与视觉

编导台加载 `/assets/theme.css` 与页面专属 `/assets/console.css`，和 `index.html` / `host.html` 共用 `kunyu_theme`（默认深色，可切浅色）。
2026-12-07 起主题切换收进顶栏「设置」对话框，顶栏只保留舞台状态/预检/时钟/设置等日常入口；深/浅色均使用编导台自有 `--desk-*`/token。
详细布局与交互见 `CONSOLE-REDESIGN-20261207.md`。

## 2. 控制面

- `GET /api/show/state`：权威 ShowState（revision/program/preview/lease/stage/meeting/preflight）
- `POST /api/show/command`：带 `command_id/expected_revision/actor/lease_id` 的幂等命令
- `GET /api/show/preflight`：GO/NO-GO 及逐项检查
- `GET /api/show/audit?limit=`：审计（JSONL 落盘 `meeting_host/show/audit.jsonl`）
- `GET /api/show/frame`：舞台最新 JPEG 缩略图
- `POST /api/show/audio`：multipart 音频上送
- `GET /api/show/ws?role=stage&token=`：舞台控制通道
- `GET /api/show/monitor?token=`：节目 PCM 监看通道

场景：`avatar_live`、`holding`、`emergency_line`、`blackout`、`qa_card`、`lower_third`。
动作：`lease_acquire/takeover/renew/release`、`preview_set`、`take`、`program_set`、`rollback`、`panic`、`recover`、`captions_set`、`audio_set`、`display_set`、`avatar_start/stop/reconnect`、`record_start/stop`、`captions_clear`、`say_text`、`interrupt`。
`lease_takeover` 需要 `args.expected_lease_id`，只在该租约仍是当前有效租约时换发新租约；`recover` 会把 `captions.mode=off` 恢复为 `all`，保留 `host_only`。

状态持久化：`meeting_host/show/state.json`（`SHOW_STATE_PATH` 可覆盖）；重启恢复 revision/program/prev/preview/audio/captions/display/avatar.desired；租约重启后清空，需重新获取。

## 3. 验收命令

```bash
cd /root/kunyu-app
PYTHONPATH=. venv/bin/python tests/tools/show_control_gate.py --id show-control-final-20261206T1040
```

实际结果（2026-12-06 10:40 UTC，最终代码）：

```text
GATE show-control-final-20261206T1040: PASS_WITH_SKIPS FAIL=0 SKIP=3 PASS=26
JSON: /root/kunyu-app/tests/baseline/gates/show-control-final-20261206T1040.json
GATE.md: /root/kunyu-app/tests/baseline/gates/show-control-final-20261206T1040.GATE.md
```

覆盖：单元 6 模块、ShowState 10,000 随机序列、舞台 DOM、Pageerror、Preview/TAKE/ROLLBACK/PANIC/RECOVER、重复命令、过期 revision、租约冲突、舞台 WS 断开重连、离线降级、应用重启状态恢复、token、5fps 预览、PCM 监看转发、命令 p95。

明确 SKIP（未伪造 PASS）：
- 真实媒体 A/V：headless Chromium 无摄像头/麦克风/系统音频，隔离实例未起 WebRTC/render
- 真实 90 分钟彩排：本 gate 预算 <5 分钟，未执行
- TTS/render 硬件时延：隔离 gate 不挂 TTS/render/ASR/NPU

## 4. 回滚

### 4.1 演出中热回滚

- 舞台页 `Ctrl+Alt+K` 或 `ShowAgent.close()`：断开控制面，媒体/录制/音频不受影响；舞台页仍可用开始/停止/录制/字幕/大屏等本机按钮。
- 恢复 v1：`ShowAgent.start()` 或刷新舞台页。
- 紧急回旧通道：舞台页加载 `/index.html?show_control=0`（会重建媒体会话），并恢复旧 console 页面；这是应急回退，不是无损切换。

### 4.2 完整回滚

```bash
cd /root/kunyu-app
# 1) 移除 show 注册（server/routes.py 中 setup_show_routes 块）
# 2) 恢复旧 console 页面（快照 /root/kunyu-backups/show-control-pre-20261206-1012/web/console.html）
#    或恢复整个 v1 最终快照：/root/kunyu-backups/show-control-v1-final-20261206-1042
# 3) 可保留 show 文件，但不再注册；重启后旧 /api/control + stage-control 仍可用
systemctl restart kunyu-app
curl -k -sS -o /dev/null -w '%{http_code}\n' https://127.0.0.1:8010/api/show/state  # 期望 404
```

完整回滚不影响 `/human`、`/api/host/*`、`/api/event/*`、旧 `/api/control/*` 和 WebRTC。
