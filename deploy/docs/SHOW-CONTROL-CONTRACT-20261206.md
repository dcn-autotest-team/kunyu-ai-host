# Show Control Plane v1 — 实现契约（2026-12-06）

> 多 agent 并行实现的唯一接口契约。所有 agent 只改自己拥有的文件；集成由主 agent 完成。
> 目标：ShowState 单一真源 + revision/幂等/租约/审计；Program/Preview/Take/Panic/Rollback；
> 舞台代理三通道与本地兜底；低延迟预览与节目音频；Go/No-Go 预检；可故障注入验收。

## 1. 文件所有权

| 所有者 | 文件 |
| --- | --- |
| 后端核心 agent | 新建 `server/show_state.py`、`tests/test_show_state.py` |
| 后端路由 agent | 新建 `server/show_routes.py`、`tests/test_show_routes.py` |
| 舞台 agent | 新建 `web/assets/js/show-agent.js` |
| 编导台 agent | 修改 `web/console.html` |
| 验收 agent | 新建 `tests/tools/show_control_gate.py`、`tests/test_show_control_gate.py` |
| 集成（主 agent） | `server/routes.py`、`web/index.html` 的 include/覆盖层、`web/host.html` 链接、文档 |

禁止：改 `server/control_routes.py`、`web/assets/js/stage-control.js`、其他 agent 拥有的文件、`config.yaml`、`.env`、`app.py`。

## 2. ShowState 数据模型

```json
{
  "revision": 12,
  "updated_at": 1796550000000,
  "mode": "live",
  "program": {"scene": "avatar_live", "data": {}, "since": 1796550000000, "prev": []},
  "preview": {"scene": "qa_card", "data": {"question": "…", "asker": "…"}},
  "captions": {"visible": true, "mode": "all"},
  "audio": {"muted": false},
  "display": {"bigscreen": false},
  "avatar": {
    "desired": "connected",
    "sessionid": "…",
    "conn": "connected",
    "speaking": false,
    "recording": false,
    "stalled": false,
    "video": {"width": 1920, "height": 1080, "frames": 0, "dropped": 0, "last_frame_age_ms": 0}
  },
  "meeting": {"running": false, "state": null, "item_title": null, "remaining_sec": null},
  "stage": {
    "online": true,
    "page": "index.html",
    "last_seen_age_sec": 0.4,
    "frame": {"available": true, "ts": 1796550000000, "age_sec": 0.3, "width": 480, "height": 270},
    "monitor_active": false,
    "monitor_seq": 0
  },
  "lease": {"id": "…", "actor": "director-01", "expires_at": 1796550015000, "heartbeat_at": 1796550000000},
  "preflight": {"status": "GO", "checks": [{"id": "stage", "label": "舞台页在线", "ok": true, "critical": true, "detail": "…"}]}
}
```

`stage.monitor_active` 的开关由 `stage.monitor_seq` 独立排序，不依赖节目 `revision`：
第一个监看者接入、最后一个离开（或最后一条监看连接发送失败）时 seq +1，并向舞台推送与
当前 revision 相同的 state；舞台比较 seq 应用开关，避免同 revision 的节目状态去重把
监听开关吞掉。服务端重启后 seq 从 0 重新开始，舞台在收到新的 hello 时重置本地基线。

场景（program/preview）：
- `avatar_live`：正常工作画面
- `holding`：品牌待机，`data.title/data.text`
- `emergency_line`：应急台词画面，`data.title/data.text`
- `blackout`：黑场，`data.note` 仅内部
- `qa_card`：观众问题卡，`data.question/data.asker`
- `lower_third`：嘉宾名牌，`data.name/data.title/data.note`

## 3. 命令 API

`POST /api/show/command`

```json
{
  "command_id": "uuid",
  "expected_revision": 12,
  "actor": "director-01",
  "lease_id": "…",
  "action": "preview_set",
  "args": {}
}
```

- `command_id` 必填，≤64 chars；同 id 第二次请求返回首次结果，`duplicate=true`，不重新执行。
- `expected_revision` 必填（lease 动作除外）；不等于当前 revision 返回 HTTP 409 `code=conflict`，附当前 state。
- 除 `lease_acquire` 和 `lease_takeover` 外，命令必须带有效 `lease_id`，否则 HTTP 403 `code=lease_required`。
- `lease_takeover` 要求 `args.expected_lease_id` 为非空字符串，缺失返回 HTTP 400 `code=invalid`。租约已变更或过期时返回 HTTP 409 `code=lease_changed`，附 `data.state`。
- 成功返回：

```json
{"code":0,"data":{
  "revision":13,
  "state":{…},
  "duplicate":false,
  "degraded":false,
  "ack":{"stage_online":true,"delivered":true,"acked":true,"effect_ms":120,"error":null}
}}
```

- 舞台离线时，program 类动作仍接受并推进 revision，`degraded=true`、`ack.stage_online=false`；舞台重连后收到全量 state 自行对账。
- 若等待 stage ack 超过 2000ms：`degraded=true, acked=false`，命令已生效于控制面，不自动回滚。

动作白名单：

| action | args | 说明 |
| --- | --- | --- |
| `lease_acquire` | `ttl_sec?` | 获取/续租；无租约或过期时成功；返回 `lease_id` |
| `lease_takeover` | `expected_lease_id,ttl_sec?` | ID 匹配当前有效租约时签发新租约，返回 `lease_id` 与原持有人 `previous_actor`，沿用当前 program 和 revision |
| `lease_renew` | — | 续租；租约失效 403 |
| `lease_release` | — | 主动释放 |
| `preview_set` | `scene,data` | 只改 preview |
| `take` | — | program=preview，push prev，revision+1 |
| `program_set` | `scene,data` | 直接改 program；要求 `confirm=true` 若非安全场景 |
| `rollback` | — | 回到 prev 栈上一个 program |
| `panic` | `title?,text?` | 原子：program=holding+安全文案，audio.muted=true，captions.visible=false |
| `recover` | — | program=avatar_live，audio.muted=false，captions.visible=true，字幕模式 `off` 恢复为 `all`，保留 `host_only` |
| `captions_set` | `visible,mode` | mode: `all/host_only/off` |
| `audio_set` | `muted` | — |
| `display_set` | `bigscreen` | 大屏覆盖层 |
| `avatar_start` | — | 舞台执行 start() |
| `avatar_stop` | — | 舞台执行 stop() |
| `avatar_reconnect` | — | 舞台执行 stop→start |
| `record_start` | — | 舞台执行 setRecording(true) |
| `record_stop` | — | 舞台执行 setRecording(false) |
| `captions_clear` | — | 清空舞台字幕 |
| `say_text` | `text,type=echo|chat,interrupt` | 服务端向舞台会话发播报；不改变 program |
| `interrupt` | — | 打断当前播报 |

## 4. HTTP 接口

- `GET /api/show/state` → `{code:0,data:state}`，`Cache-Control: no-store`
- `GET /api/show/preflight` → `{code:0,data:{status,checks}}`
- `GET /api/show/audit?limit=100` → `{code:0,data:{items:[…]}}`
- `GET /api/show/frame` → 最新 JPEG（404 = 无画面；`X-Frame-Ts/Width/Height`）
- `POST /api/show/audio` → multipart 音频上送；头部 `X-Show-Actor/X-Show-Lease/X-Show-Revision/X-Control-Token`；返回同 command 结果
- `GET /api/show/ws?role=stage&page=index&owner=<tab-id>&token=…` → 舞台 WS
  （`owner` 是舞台标签页 `sessionStorage` 里的稳定 id；同一标签刷新保持不变）
- `GET /api/show/monitor?token=…` → 编导台音频监看 WS

鉴权：设置了 `KUNYU_CONTROL_TOKEN` 或 `EVENT_CONTROL_TOKEN` 时，POST 要求 `X-Control-Token`；WS 要求 `token` query。

## 5. 舞台 WS 协议

服务端 → 舞台：
```json
{"type":"hello","data":{"state":{…}}}
{"type":"state","data":{…}}                       // 每次 revision 变化，全量 state
{"type":"command","id":"…","action":"avatar_start","args":{},"revision":13}
```
舞台 → 服务端：
```json
{"type":"hello","data":{"page":"index.html","sessionid":"…","conn":"idle","viewport":{…}}}
{"type":"status","data":{"sessionid":"…","conn":"connected","recording":false,"speaking":false,
 "video":{…},"applied_revision":13,"program_scene":"avatar_live","monitor_active":false}}
{"type":"caption","data":{"speaker":"鲲语","text":"…","t":…,"final":true}}
{"type":"frame","data":{"jpeg":"base64…","w":480,"h":270,"ts":…,"seq":1}}
{"type":"audio","data":{"pcm":"base64 int16 16k mono","seq":1,"ts":…}}   // 仅在有监视客户端时需要
{"type":"ack","id":"…","ok":true,"effect_ms":80,"result":{…},"error":null}
```

舞台对 `state` 的要求：
- `program` 变化 → `applyProgram(scene,data)`；重连后按全量 state 对账，不重放旧命令。
- `audio.muted`、`captions.visible/mode`、`display.bigscreen` 由 state 声明，舞台本地应用。
- `avatar.desired` 与实际 conn 不一致时，舞台执行 start/stop；`avatar_start/stop/reconnect` 命令也直接执行。
- `record_start/stop` 执行 `setRecording`。
- 舞台每 2s 上报 status；frame 目标 5fps（质量 0.5，最大高 480）；音频 PCM 20ms/块。

主舞台与待命（同一时间只有一个可执行舞台）：
- 没有现役舞台：任何舞台页连上即成为主舞台。
- 同一 `owner`（标签页刷新）：接管自己，旧连接收到 `4009` 关闭。
- 不同 `owner`，且现役舞台 WS 仍连着：新页面收到 `4008`，**只读待命**（继续
  HTTP 轮询 state + 定时重连），不会把会场大屏踢下线；现役舞台关闭/断线后
  待命页自动接管。
- 不带 `owner` 的旧客户端保留“后到先得”兼容行为（收到 `4009`）。
- `stage.online` 表示 **WS 连接在**；`stage.stale=true` 只表示心跳超过
  `STAGE_STALE_SEC (12s)`（页面被遮挡/冻结），编导台显示“画面暂停”而不是离线。
  预检 `stage` 仍按心跳新鲜度判定。

## 6. 舞台 DOM 与节目设置契约

必须存在的 id：
- `video`、`audio`、`bigscreen`、`videoCaption`、`bigscreenCaption`
- `guestStandby`、`guestStandbyTitle`、`guestStandbyText`
- `showBlackout`、`showBlackoutNote`
- `showQaCard`、`showQaQuestion`、`showQaAsker`
- `showLowerThird`、`showLowerName`、`showLowerTitle`
- 原函数：`start()`、`stop()`、`setRecording(on)`、`clearSubtitles()`、`enterBigScreen()`、`exitBigScreen()`

形象和音色只在编导台 `console.html` 的「节目设置」中选择（`programmeAvatar`、`programmeVoice`）。舞台页不再有 `offerAvatar` 或 `offerRefAudio`；门禁从编导台验证读取、保存和会议中拒绝切换的路径。

舞台 agent 暴露 `window.ShowAgent`：
```js
ShowAgent.status()        // 当前上报对象
ShowAgent.syncNow()
ShowAgent.close()         // 热回滚：断开控制面
ShowAgent.start()         // 恢复控制面
```

热回滚：Ctrl+Alt+K → `ShowAgent.close()`；媒体会话不受影响。

## 7. 编导台 `/console.html` 要求

- 读 `/api/show/state`，2s 轮询；WS/SSE 可选但轮询必须有
- 租约：actor 输入、获取/续约/释放；无租约时只读
- Program/Preview：场景选择 + 文本/名牌/问题输入；`preview_set` → `TAKE` → `rollback`
- 一键 `PANIC`（二次确认）与 `RECOVER`
- 预检卡：GO/NO-GO、逐项 checks
- 审计列表：最近 20 条
- 保留现有播报/音频/录制/大屏/字幕/静音角色；全部走 `/api/show/command`
- 显示 command ack/effect_ms、舞台在线、frame 年龄、程序场景
- 不包含 `/offer`、`RTCPeerConnection`

## 8. 验收契约（GATE）

`tests/tools/show_control_gate.py` 必须输出：
- `tests/baseline/gates/show-control-<id>.json`
- `tests/baseline/gates/show-control-<id>.GATE.md`

必须覆盖：
1. unittest：`tests.test_show_state`、`tests.test_show_routes`、`tests.test_show_control_gate`、`tests.test_control_routes`、核心 index/host 回归
2. ShowState：10,000 随机命令序列，0 不变量违反；幂等/过期 revision/租约/panic/rollback
3. 故障注入：stage WS 断开、stage 重连、app 侧状态保留、重复命令、过期 revision、第二 actor、token、standby 后控制面断开
4. 浏览器 E2E：隔离 app，`index.html` 注册 → `console.html` 显示舞台在线 → preview/take/panic/rollback DOM 一致 → 无 pageerror → 关闭后 stage 离线
5. 时延：100 次命令 p95 ack ≤250ms、效果 ≤1s（本地回环）
6. 预览：fake stage 5fps frame，console 图像更新；音频转发：fake PCM 到 monitor WS
7. 不可测项（真实媒体 A/V、真实 90 分钟彩排、TTS/render 硬件）必须在 GATE.md 标记 **SKIP** 并写原因，不得伪造 PASS。

完成定义：Gate `FAIL=0`；SKIP 有明确原因；产物含原始 JSON 和命令输出。
