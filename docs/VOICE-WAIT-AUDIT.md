# 页面侧“等语音合成”清单与预取（Refs #615）

本表只列**可预知**的固定台词；用户临时输入/模型生成的任意文本无法预取，保留
miss 时的“准备中”提示，不用删提示的方式掩盖等待。

| 界面 | 等待文案/触发条件 | 当前位置 | 预取处理 |
|---|---|---|---|
| 编导台 · 临时播报预设 | 点“预设”后显示“正在准备语音，尚未播出”，等待 `/api/show/stage-audio/preset` | `web/console-next.html` 3225、`web/assets/js/console-rehearsal.js` 566 | 打开弹窗即后台 `prepareStageNotice()`；已命中时点击不再先显示准备中，仍 miss 才显示 |
| 编导台 · 固定开场/收尾 | 固定台词 miss 时首声等待 | `web/assets/js/console-rehearsal.js` 657 | `rehearsal` 开启时 `GET /api/show/fixed-cache`，empty/partial 再 `POST /api/show/fixed-cache/prewarm`；失败不阻塞 |
| 编导台 · 动态彩排台词（下 3 条） | 开场后的环节串词 miss 时首声等待 | `web/assets/js/console-rehearsal.js` 586/658 | `POST /api/show/prewarm-agenda {count:3}` 后台排队；API 未部署时 404 被 catch，不阻塞 |
| 本机彩排 tutorial | 页面只播放静态 3.28s 样音/本地文案；CSP `connect-src: none`，没有后端 TTS | `web/console-rehearsal.html` 1–17 | 不预取、无网络等待；不要把静态样音算作合成命中 |
| 主持台 · 固定开场/收尾 + 动态台词 | 开始听会时固定/下一环节台词 miss | `web/host.html` 2939、2958、7636 | 进页后台 GET fixed-cache/prewarm，并 POST `prewarm-agenda {count:3}`；失败不阻塞 |
| 编导台 · 开场前本机试听（#615） | 试听样音是静态 3.28s WAV，不合成 | `web/console-next.html` 1399–1407 | 无合成等待；保留本机播放状态 |
| 首页语音 / 编导台临时播报 / 管理台合成 | “正在准备语音…”/“正在生成语音…”来自用户输入或模型回答的 TTS，文本不可预知 | `web/assets/js/home-voice-chat.js` 1154/1215/1436/1449；`web/console-next.html` 3035、3249 | 不预取；只有 miss 时显示，避免假装已经准备好 |

## 接口与边界

- `GET /api/show/fixed-cache` 读当前 `avatar + voice`；`POST /api/show/fixed-cache/prewarm` 异步预热，重复请求返回同一任务。
- 预取失败、401、404、会议中拒绝全部 catch，不影响页面主流程。
- 同一页面进程只发起一次预取；不新增后端接口、不改缓存格式、不碰 8002。
- 真实首声仍需 150 会话 trace：命中/未命中分别按 `host_line_queued → render_first_video` 打点；本机只验证“不再重复请求/不阻塞”。

## 低带宽帧轮询的依赖（不要误报）

`index.html` 的 ICE 失败降级 `GET /api/show/frame` **依赖另一块舞台页在线并上报帧**（`state.frame()` 只在舞台帧到达后才存在）。因此：

- 舞台页离线时 `/api/show/frame` 返回 404；轮询连续 2 次 404（约 4s）后停止，角标显示「低带宽模式不可用：当前没有舞台帧（请连内网大屏或恢复实时连接）」，不再显示「画面轮询」。
- **手机单设备当大屏时该降级无效**：没有第二块舞台页提供帧，必须走 UDP TURN 或内网/Tailscale 的 WebRTC；不要把它宣传成 5G 可出画。
- 真实验收必须等舞台在线且有帧时采；无源不测、不造 fps/首帧数字。

## 低带宽音频 WS（`/api/show/audio`）

WebRTC 失败后页面同时进入帧轮询与音频 WS：

- `new WebSocket((https? wss/ws)://同源/api/show/audio)`，首包是 JSON `sampleRate/channels/format`，其后为 binary PCM16 20ms 帧；
- `AudioContext({sampleRate})` + `AudioBufferSourceNode` 顺序调度，目标起点为 `currentTime+0.06s`；
- 落后于 `currentTime+0.03s` 时重锚，超前 `currentTime+0.30s` 时停止已排队节点并丢积压，避免延迟越滚越大；
- 断线 1s 起指数退避（上限 8s），页面 `pagehide` 关闭；
- WebRTC 恢复或帧源 404 停止轮询时，同时关闭 WS 音频并切回实时；
- 角标明确写「低带宽模式 · 画面轮询（音频 WS/仅画面） · 来源：render/stage/still」，不冒充直播。
