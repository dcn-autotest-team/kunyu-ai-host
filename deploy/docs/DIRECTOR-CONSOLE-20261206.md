# 远程编导台（/console.html）— 2026-12-06

> 面向 12/28 启动会现场：投屏电脑只放舞台页，工作人员用手机/平板远程控场。
> 本页不建立第二路 WebRTC，不违反“同一时间一路渲染会话”；舞台页仍是唯一媒体会话。

## 1. 入口与角色

| 角色 | 页面 | 说明 |
| --- | --- | --- |
| 舞台/投屏 | `/index.html`（可再加 `?avatar=…` 预选形象） | 打开画面、开始连接、放大屏；保持页面在前台、不要最小化 |
| 编导台 | `/console.html` | 手机/平板/另一台电脑打开；远程监看、播报、播控、客屏 |
| 大会流程 | `/console.html?pack=<事件包id>` | 绑定事件包后出现“上一项/下一项/跳过/静音/待命/结束” |
| 会议听会 | `/host.html?event_pack=<事件包id>` | 收音、ASR、主持与纪要仍由 host.html 持有；页头「远程控场」进入编导台，编导台只显示会议状态并给控制按钮 |
| 观众问答 | `/event/qa-console.html?pack=<id>` | 审核/草稿/人工播报；编导台提供入口链接 |

现场最短流程：

1. 投屏电脑打开 `https://<服务器>:8010/index.html`，选形象/音色，点「开始连接」。
2. 工作人员手机/平板打开 `https://<服务器>:8010/console.html`，确认左上「舞台在线」。
3. 用编导台发文本/上传音频；需要时切大屏、隐藏字幕、静音、显示客屏待机。
4. 正式大会若用 host.html 听会：在 host.html 上点「开始听会/仅播放」；编导台会自动显示会议状态与流程控制。
5. 结束：编导台「结束并出纪要」或在 host.html 收尾。

## 2. 页面能做什么

- **监看**：舞台连接/录制/大屏/声音/字幕/客屏/会议状态；每 2~3 秒一张舞台 JPEG 缩略图；最近 40 条舞台字幕。
- **播报**：Echo 复读 / Chat LLM；先打断；预设台词；本机麦克风识别后发送；上传音频对口型播放。
- **播控**：连接/断开/重连画面；开始/停止录制、下载录像；进/出大屏；隐藏/显示字幕、清空字幕；静音/恢复现场声音。
- **客控**：显示/隐藏全屏客屏待机画面（文案可自定义，格式 `标题|副标题`），盖在大屏和数字人画面之上。
- **会议/流程**：会议状态、当前议程、剩余时间、静音/恢复、打断、结束；绑定事件包后可推进/回退/跳过/待命；提供大会控制台、问答审核、预检、导演台本入口。
- **健康检查**：主持页/渲染/TTS/ASR/LLM 五项，每 15 秒探活。

## 3. 实现与约束

- 2026-12-06 改版：主页 `index.html` 已改为纯舞台页，移除内置的文本/音频驱动面板；
  文本播报、语音输入、上传音频统一走本页。主页保留形象/音色、连接、录制、字幕、
  大屏与声音控制，并在页头和右栏提供编导台入口（带 `data-console-link`）。
- 舞台页 `web/index.html` 末尾加载 `web/assets/js/stage-control.js`，通过
  `GET /api/control/ws?role=stage` 注册；每 2 秒上报状态，每 4 秒推一张缩略图。
  - 舞台缩略图是本地 `canvas.drawImage(video)` + JPEG，不新增 WebRTC 会话。
  - 舞台字幕由 `displaySubtitle()` 在整句/累积文本时同步；TTS 分段做 900ms 合并，避免重复。
- 服务端 `server/control_routes.py`：
  - `GET /api/control/state`：舞台状态、缩略图信息、字幕、目标会话、会议摘要、活跃会话。
  - `GET /api/control/frame`：最近一张 JPEG（`Cache-Control: no-store`）。
  - `GET /api/control/ws`：舞台 WebSocket；后连的舞台页接管，旧页收到 4009。
  - `POST /api/control/send`：文本播报（Echo/Chat），只投“舞台页声明的会话”。
  - `POST /api/control/audio`、`/api/control/interrupt`、`/api/control/command`。
  - 白名单动作：`start_media/stop_media/reconnect_media/record_start/record_stop/`
    `bigscreen_enter/bigscreen_exit/captions_set/captions_clear/audio_mute_set/`
    `standby_show/standby_hide/ping`。`enable_audio`（远程点“开启声音”）已留接口，
    下一次 `kunyu-app.service` 重启后可用。
- **单会话**：编导台不 `/offer`；`tests/test_control_routes.py` 静态断言
  `console.html` 不含 `/offer` 与 `RTCPeerConnection`。
- **多舞台页**：旧舞台页在线且已绑定画面时，空闲页不会顶掉它；旧页离线后自动接管。
- **鉴权（可选）**：设置 `KUNYU_CONTROL_TOKEN`（或复用 `EVENT_CONTROL_TOKEN`）后，
  写接口要求 `X-Control-Token`，舞台 WS 要 `?token=…`；本页地址加 `?token=…` 即可。
  未设置时沿用内网无鉴权，和现有页面一致。

## 4. 已知边界

- **远程启动的浏览器限制**：编导台可以远程连接画面/大屏/静音，但浏览器的
  自动播放与全屏策略仍要一次本机手势。若现场没有声音，在舞台页点「开启声音」
  （`enable_audio` 远程动作已留接口，重启后可在编导台点）；大屏覆盖层不需要手势，
  原生全屏请投屏电脑按 F11/浏览器全屏。
- **听会启动必须在 host.html**：浏览器麦克风/系统音频采集的权限和手势在舞台电脑上，
  编导台无法远程点“共享音频”。会议已启动后，静音/推进/结束可远程。
- **只服务 index 舞台**：当前 `host.html` 没有接入舞台控制通道；host.html 的会议控制
  继续走 `/api/event/*` 与 `/api/host/*`（编导台提供入口和会议状态）。
- **缩略图/字幕只在内网**：缩略图是舞台画面的降采样 JPEG，会落在 8010 内存；不要
  把编导台暴露到公网而不加 token/反代鉴权。
- **同一时刻只允许一个舞台 WS**：切换舞台页时旧页会显示“已由另一个页面接管”。

## 5. 验证证据（2026-12-06）

- `PYTHONPATH=. venv/bin/python -m unittest tests.test_control_routes -v`：10/10 OK。
- 既有回归：`test_index_client_experience`、`test_index_webrtc_client`、
  `test_index_voice_select`、`test_caption_static`、`test_theme_static`、
  `test_host_webrtc_client` 全绿。主页改版后删除了仅适用于旧内置面板的
  `test_index_voice_input.py` 与 `IndexResumeAfterReconnectTest`；语音/文本发送
  的入口已统一由本页（console.html）承担。
- 150 现网 8010 无头浏览器：
  - `console.html` 打开无 JS pageerror；状态条、健康五项、会议状态正常。
  - `index.html` 打开后 `/api/control/state` 的 `stage.online=true`，关闭后回落 `false`。
  - 现网下发 `captions_set / standby_show / standby_hide / bigscreen_enter / bigscreen_exit / audio_mute_set` 均返回 `code=0`，DOM 状态与命令一致。
  - 舞台页在线但未连画面时，播报按钮禁用；编导台提示“点连接画面”，不会误投到别的会议会话。
- 说明：8010 在 2026-12-06 09:34 UTC 被另一次 avatar/perf 工作重启；`_stage_session` 收紧已在该次重启前落盘。之后又补了两处防御性修补（坏时间戳、`is_speaking()` 异常兜底），不影响当前已验证功能，下一次重启生效。

## 6. 回滚

### 6.1 演出中热回滚（不重启 8010、不断媒体）

在舞台页按 **Ctrl+Alt+K**，或浏览器控制台执行 `StageControl.close()`：
- 只断开编导台控制通道，WebRTC/音频/录制不受影响；
- 舞台页只保留画面与舞台控制（连接/录制/大屏/字幕/声音），文本与语音播报随编导台一起断开；
- 恢复：执行 `StageControl.start()` 或刷新舞台页，重新打开 `/console.html`。

### 6.2 完整代码回滚

```bash
cd /root/kunyu-app

# 1) 只回滚本功能新增文件与注册；server/routes.py、AGENTS.md 在本次改动前无其他未提交修改
git checkout HEAD -- server/routes.py AGENTS.md
rm -f web/console.html web/assets/js/stage-control.js server/control_routes.py

# 2) 从 index/host 移除控制桥与远程入口（保留其它 agent 的未提交改动）
sed -i '/assets\/js\/stage-control.js/d' web/index.html
sed -i '/href="\/console.html"/d' web/index.html web/host.html

# 3) 重启并核对控制接口已消失
systemctl restart kunyu-app
curl -k -sS -o /dev/null -w '%{http_code}\n' https://127.0.0.1:8010/api/control/state   # 期望 404
curl -k -sS -o /dev/null -w '%{http_code}\n' https://127.0.0.1:8010/console.html       # 期望 404
systemctl is-active kunyu-app                                                          # 期望 active
```

说明：
- 编导台不写数据库、不做配置迁移；回滚不需要恢复 `admin.db`、纪要或 KB。
- `web/index.html` 中若还有 `guestStandby` 隐藏层和 `StageControl` 保护钩子，脚本被移除后不会生效，可保留。
- 若后续已提交到 git，则改用项目标准：`git revert <commit>` → `git push backup main`（由 `kunyu-git-sync.timer` 自动拉取部署；`sync-150.sh` 已于 2026-12-11 删除）。
- 回滚后不影响 `/human`、`/api/host/*`、`/api/event/*` 和原 WebRTC 链路。
