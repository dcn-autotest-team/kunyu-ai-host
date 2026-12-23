# 会议主线 · 五步流程

从准备到收尾只有一条线，kickoff / meeting-agenda / minutes 三个页面顶部共用同一条流程条（编导台 `console-next` 自 2026-12-11 起不再挂，本页保留自己的工具轨与「打开/聚焦舞台页」入口；大屏 `index.html` 自 2026-12-11 起不再挂流程条，仍占窗口名 `kunyu-flow-stage`）。流程条只读状态，不接管播控、不上屏、不改会议。

| 步骤 | 页面 | 做什么 | 下一步 |
|---|---|---|---|
| ① 编排节目单 | `kickoff.html` | 模板、时长、串词、受控问答、播控演练 | 「带去议程彩排 →」写入运行单并跳到第②步 |
| ② 议程彩排 | `meeting-agenda.html` | 按议程逐项走台，确认串词、音色与节奏；可接管正式播控直接真实播报，或只彩排后交接 | 「交给正式编导台 →」载入运行单，不自动开播；该页只有流程条这一个交接入口（2026-12-11 去重，页头不再放同名按钮） |
| ③ 接管播控 | `console.html` → `console-next.html?rehearsal=1&remote=1` | 接管 Show Control、上屏、播报、推进/结束 | 本页右侧「打开/聚焦舞台页」新标签打开 `index.html`（流程条已摘除），编导台保持接管 |
| ④ 开会（大屏） | `index.html` | 观众大屏：数字人画面、字幕、投屏；点品牌进入大屏模式 | 页头菜单「会议纪要」新标签打开纪要页（本页不挂流程条） |
| ⑤ 纪要 | `minutes.html` | 阅读、复制、导出本次纪要 | — |

辅助入口：`host.html` 是会议主持控制页（听会、答疑、结束会议），可通过编导台工具页「打开会议主持」或大屏页菜单进入，不计入五步主线。

## 页面上的流程条

- 布局为单行紧凑版（桌面约 36px 高）：左侧当前步骤、中间五步轨、右侧上一步/下一步；底部说明收进 `title` 悬停提示，窄屏（≤860px）自动变两行。
- 当前步骤高亮（`aria-current="step"`），右侧有「← 上一步」和「下一步」两个执行入口：
  - 「下一步」优先走页面注册的交接动作（①→②、②→③）；没有注册时按步骤链接打开（③ 起新标签，编导台保持接管）。
  - 「上一步」回到第 N-1 步：回退只换页面、不写交接单；①② 页会带 `?from=<当前步骤>` 恢复上次交接的运行单，不会退回默认模板。
  - 已走过的步骤可以点回看；下一步的步骤点一下等同右侧「下一步」；更后面的步骤只显示状态，避免误跳丢运行单。
- ③ 播控、④ 大屏同时只能有一页，回退到这两步时按窗口名（`kunyu-flow-console` / `kunyu-flow-stage`）找回已经开着的标签页并聚焦，不再重开一页把正在播的画面顶掉。
- 状态 chip 来自只读接口，刷新间隔 10 秒，页面切到后台暂停：
  - ① 已编排：本地存在交接单或存档。
  - ② 已彩排 / 已交接 / 待彩排：独立议程页完成一轮彩排，或已从议程页交接。
  - ③ 接管中 / 在线 / 未连接：`/api/show/state` 的租约与舞台连接。
  - ④ 进行中 / 上场已结束 / 未开会：`/api/show/state` 的 `meeting.running` 或 `/api/host/status` 的 `running`。
  - ⑤ 有纪要 / 待生成：`last_minutes_path`。
- 接口不可达时 chip 静默隐藏，流程条仍显示；不影响隔离彩排。
- 编导台 `console-next.html` 自 2026-12-11 起不挂流程条；顶部会议进度 `#directorPhaseClock` 改由本页每 10 秒自取 `api/host/status`，切后台暂停。
- 大屏 `index.html` 自 2026-12-11 起不挂流程条（用户要求去掉）；页面只在 `<head>` 用一行脚本占窗口名 `kunyu-flow-stage`，编导台「打开/聚焦舞台页」与纪要页「上一步」仍能找回已开的标签页，不再重开一页。
- 内嵌模式不重复显示：`meeting-agenda.html?embedded=1`、`kickoff.html?desk=1` 不挂流程条。
- 同一事实只出现一次：议程页的「交给正式编导台」只由流程条「下一步」承载（`#agendaHandoff` 页头按钮已于 2026-12-11 删除）；播控模式只由播控条一行说明，`#agendaScope` 说明横幅已删除；节目来源只在形象卡 `#agendaProgrammeSource` 出现一次。

## ② 页的正式播控（可选）

默认仍是隔离彩排；只有显式带 `?rehearsal=1&remote=1`（或本机 localhost）才启用真实写入。启用后页头出现「正式播控」状态条：

- 「接正式播控」= 接管 Show Control 租约，编导台自动变只读；租约单持有，不会两个页面同时写。
- 「开始正式主持」只有在**已接管 + 大屏在线**时出现；按环节真实播报，播完自动进入下一项，非 `fixed` 环节停在「本环节结束，继续」。
- 播报通道：会议在开（brain `discussing/closing`）走 `/api/host/speak`（台词进纪要）；否则数字人可见时走 `say_text`（保口型）；数字人被整屏资料/待机/黑场盖住时拒绝自动播报，避免无法确认播完。
- 完成判据只看服务端「同一句」`speaking` 从 true 到 false；不按字数或时长估算。
- 接入播控后节目形象位显示舞台实时帧（`/api/show/frame`），没有新帧时保留上一帧。
- 未带参数时状态条只给「启用正式播控」入口，点击会带参数重载本页（运行单从 `last-handoff` 恢复）。

## 交接键

| 键 | 写入方 | 读取方 | 用途 |
|---|---|---|---|
| `kunyu.meeting-agenda.incoming` | kickoff「带去议程彩排」 | `meeting-agenda.html#handoff` | 一次性运行单 |
| `kunyu.meeting-agenda.last-handoff` | 议程页 | 本标签页刷新恢复 | 运行单副本 |
| `kunyu.console.agenda` | 议程页 / kickoff 直达 | `console.html` 启动 | 载入运行单 |
| `kunyu.meeting-flow.plan.v1` | 两个交接按钮 | 流程条 | `{source, at}`，显示“已编排/待彩排” |
| `kunyu.meeting-flow.rehearsed.v1` | 议程页完成一轮彩排 | 流程条 | 显示“已彩排” |

## 直达捷径

`kickoff.html` 仍保留「交给正式编导台 →」直接载入编导台，供现场赶时间使用。流程条会如实显示第②步“待彩排”，不会假装已经彩排。

## 边界

- ①② 默认是隔离彩排：不接正式舞台、不外发声音；只读取节目设置与只读状态。② 仅在显式启用正式播控并接管租约后才写真实节目，接管时编导台自动只读。
- 流程条不持有租约、不发送 `/api/show/command`，不写会议状态。
- `index.html` 不挂流程条：观众大屏只有数字人画面、字幕与投屏；主线导航在页头菜单。
- `host.html` 只作为主持控制页，不挂流程条；`minutes.html` 只增加流程条，不改纪要逻辑。

## 验证

```bash
python3 -m unittest tests.test_meeting_flow -v   # 含上一步/回退恢复运行单
python3 -m unittest tests.test_agenda_file_handoff tests.test_agenda_programme_sync tests.test_agenda_live_control tests.test_theme_static -v
node --test tests/test_meeting_agenda_runner.js tests/test_meeting_agenda_live.js
```

浏览器按 390×844 检查各页无横向溢出；内嵌 iframe 不出现第二条流程条。

## 主页发起新会议（2026-12-23）

- 主页 `index.html` 待机条提供「开始会议」（≤640px 在待机页下方入口）；主页结束卡提供「开始新会议」。
- 点击后生成新的 `rundown_id`，旧标签页键清空，会前工作区按 `kunyu.session.workspace.v1.<rundown_id>` 分场保存，再进入 `console.html?session=<id>&new=1` 的「开会准备」。
- 本机回环地址进入编导台时带 `output=local` 使用本机画面；其它部署仍由编导台打开独立大屏。`meeting_key` / `instance_id` 仍由服务端在正式开会时生成。
- 编导台按 `session` 恢复当前场：刷新保留同一场与已选环节；两个标签页同一场同步节目单，不同场互不读取草稿、租约或开场回执。结束页「返回主页」回到主页后可再发起新会议。
