# 编导台节目预览 · 状态驱动只读投影（2026-12-25 重构）

> 取代 2026-12-24 的「嵌入第二份 index.html 只读 iframe」方案（旧文档
> `deploy/docs/CONSOLE-MIRROR-BASELINE-20261224.md` 仅作历史记录）。
> 结论：预览改为由权威 ShowState 直接投影的 `director-mirror.js`，不再打开
> 第二份舞台页、不建 RTC/display peer、不注册观众位、不发送 viewer-leave。

## 1. 为什么重构（实测根因）

2026-12-25 生产截图：编导台「后台大屏 · 实况」黑屏且字幕停在旧句，与主页不同步。
核对代码与 2026-12-24 至 12-25 的连续 8 个修复提交后确认：

1. 旧预览是嵌在编导台里的第二份完整 `index.html`：自己连 `role=viewer` WS、
   自己走 `/offer` display RTC、自己处理音频/全屏/大屏布局，与主舞台争用媒体、
   观众位、音频归属；`viewer_id` 继承、后台让位、看护器误踢等修复都由此而来。
2. 字幕不同步：舞台 `caption` 上报只写 `captions.recent`，**不广播、不递增
   revision**；viewer 收到同 revision 推送还会被 revision 闸门丢弃。镜像每次
   加载/任何 revision 变化都会把 `recent` 最后一条旧句重新投影并只留 3.5s，
   无法跟随真实字幕的开始/结束/清除。
3. 舞台状态（`stage.bigscreen`、前后台、`applied_revision`）同样不推送给只读页；
   镜像大屏布局只能停在旧状态。
4. 预览 `ready` 只代表 viewer WS 握手，不代表有画面；rehearsal/无 live 场次下
   display 媒体加入失败会长期黑屏，且失败不回报。
5. 后台/最小化时反复拆装 iframe，8s 超时和 display 媒体隐藏逻辑进一步制造
   闪黑与重连抖动。

## 2. 新设计

- **舞台页上报当前字幕生命周期**（`web/index.html` → `ShowAgent` 发
  `caption_live`）：`showSubtitleCue` / `appendSubtitleCue` 发 `active:true`
  （text/speaker/from_user/seq + 会议归属），`clearSubtitles` 发 `active:false`。
  `ShowState` 存 `captions.current`（不落盘、跨场清空），随状态快照提供给
  预览与多屏。仅现役舞台 WS 可写；旧场迟到事件按会议归属拒绝。
- **同 revision 状态推送**：`server/show_routes.py` 在
  `caption` / `caption_live` / 舞台关键状态变化（大屏布局、前后台、已应用
  revision、说话态等，排除高频帧计数）时向只读观众广播最新快照；
  `update_stage_status` 返回投影字段是否变化。
- **编导台只读投影**（`web/assets/js/director-mirror.js`，由 `director-guide.js`
  按需加载）：
  - 每 250ms `GET ./api/show/state` 只读轮询（仅直播预览可见时运行）；
    无 WS、无 `/offer`、无 RTCPeerConnection、无 `viewer-leave`、无观众位注册；
  - 小泰继续用同一套 `KunyuRehearsalWings` / `a924-stage-presenter` 画布；
    native 形象用 `/api/show/frame` 真实帧（服务端在舞台后台或帧超过 6s 时
    跳过可能为黑的舞台帧，改用渲染旁路帧），拿不到帧回落形象缩略图；
  - 文稿用 `/api/show/decks/<id>/<page>.jpg`；资料/侧栏、名牌/标题卡、
    黑场、待机/应急、问答卡按 `program` / `graphic.program` 状态直接投影；
  - 字幕只读 `captions.current`（不存在时不回放 `recent` 旧句）；支持
    `visible/mode/off/host_only`、大屏字号与 `kunyu_caption_theme_v1` /
    `kunyu_caption_size_v1` 本地主题；`current=null` 立即清除；
  - 大屏布局跟随 `stage.bigscreen`（同 revision 更新即时生效）；
  - 标签：`当前环节 · 已上屏` 只在舞台在线且 `stage.applied_revision === revision`
    时出现；后台显示 `后台大屏 · 实况`；离线显示 `大屏离线 · 示意`；
  - 预览声音按钮改走 `/api/show/audio` 只读 PCM 旁路，默认关闭，连接成功
    才显示开启；断开自动回退为关闭，不再依赖 display RTC。
- **清理旧代码**：移除 `index.html` 的 `KUNYU_DIRECTOR_MONITOR` 投影与
  `kunyuDirectorMonitor`、`show-agent.js` 的 monitor 投影分支；旧 URL 的
  `director_monitor=1` 仅保留 `monitor=1` 声明，防止被看护器当成可接班舞台。

## 3. 回归与门禁

- 功能矩阵：`tests/baseline/20261224_console_mirror/functional.json`（12 条）。
- 浏览器/静态用例：
  - `tests/test_console_live_mirror.py`（无第二舞台/字幕 current 同步与清除/
    scope/bigscreen/离线标签/只读音频通道）
  - `tests/test_stage_live_caption.py`（舞台字幕起止上报、viewer 不上报）
  - `tests/test_console_mirror_static.py`（代码契约）
  - `tests/test_console_mirror_proxy.py`（真实 `/kunyu/` 代理下模块加载与状态轮询）
  - `tests/test_show_state.py`（`captions.current`、状态投影变更判定）
  - `tests/test_show_routes.py`（同 revision 字幕/大屏推送 viewer）
  - `tests/test_show_frame_ws.py`（过期/后台舞台帧回落渲染旁路）
- 门禁：
  - `venv/bin/python scripts/console_mirror_gate.py --functional-only`
  - `venv/bin/python scripts/console_mirror_gate.py --perf`
  - `bash scripts/ci.sh fast` / `bash scripts/ci.sh full` 保持接入。

## 4. 性能基线（直接实测，fixture）

文件：`tests/baseline/20261224_console_mirror/perf.json`（2026-12-25 直接实测，
A=模块加载但未激活，B=激活投影轮询+字幕+大屏，3s×2 轮中位数）：

| 指标 | 实测中心 | 上限 |
|---|---:|---:|
| ready_ms | 23.65 | 823.65 |
| heap_delta_mb | 0.708 | 20.708 |
| nodes_delta | 19 | 1219 |
| task_delta_ms_per_s | 3.218 | 123.218 |
| long_tasks_delta | 0 | 5 |
| requests_delta | 12 | 24 |
| cycle_heap_mb | 1.887 | 20.942 |

协议硬约束：激活 fixture 只允许 `GET api/show/state`（每次轮询），不得
出现 `offer` / `viewer-leave` / `show/ws` / `show/audio`；未激活 fixture 不轮询。

## 5. 回滚

`git revert <commit>` 后提交并 `git push backup main`，由
`kunyu-git-sync.timer` 自动拉取部署。不再保留旧 iframe 的 URL 开关。
