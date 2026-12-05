# 大会事件包 / 控制台 / 导演台本 / Q&A / 预检（event_host）

这是一层**附加式**的大会主持脚手架：不改 `host/`、`server/`、`web/` 的既有页面逻辑，
只新增 `/api/event/*` 和 `/event/*` 页面。没有事件包时，原 `host.html` 的行为与之前完全一致。

## 1. 页面入口

| 页面 | 地址 | 用途 |
| --- | --- | --- |
| 事件包编辑器 | `/event/editor.html` | 编辑大会名称、议程、嘉宾、开场/收尾词、台本、AV/舞台 cue、QA、舞台开关、时间缓冲 |
| 操作控制台 | `/event/console.html?pack=<id>` | 手机/平板控制：上一项/下一项/跳项/跳过/静音/待命/时间提醒/发台本/结束 |
| 观众问答台 | `/event/qa-console.html?pack=<id>` | 审核观众问题、生成回答草稿、编辑、人工播报 |
| 观众提问页 | `/event/qa.html?pack=<id>` | 观众提交问题（可选姓名，300 字），提交后等待审核 |
| 会前预检 | `/event/preflight.html?pack=<id>` | 五项依赖、事件包/日程、KB、浏览器/麦克风/全屏检查；可打印 |
| 演讲者计时 | `/event/speaker-timer.html?pack=<id>` | 讲者信心监视器：大字倒计时、姓名职务、下一项、超时红色 |
| 导演台本 | `/event/rundown.html?pack=<id>` | 舞台监督/真人 MC 的流程单，含台本/CUE/AV CUE/舞台 CUE，可打印 |
| 舞台预览 | `/event/stage-preview.html?pack=<id>` | 舞台视觉预览/静态 holding slide，不播放数字人视频 |
| 复盘简报 | `/event/recap.html?pack=<id>` | 会后自动生成 Markdown 简报，含议程/主持过程/关键发言/已回答 Q&A |
| 备份台词 | `/event/backup.html?pack=<id>` | 按顺序导出开场/每项台词+CUE/收尾/应急，供 OBS/录音笔/手机朗读 |
| 会场音频自检 | `/event/soundcheck.html` | 浏览器麦克风电平、峰值/削波、录 8 秒回放、1kHz 测试音；不连主持服务 |
| 主持页（带事件包） | `/host.html?event_pack=<id>` | 投影页：加载事件包议程、开场/收尾词、嘉宾与台本后启动会议 |

控制台/问答台/计时/预检/导演台本都**不会**创建 WebRTC、不会抢投影页的会话；它们只读
`/api/event/state` 并调用 `/api/event/control` 或 `/api/event/qa/*`。所以投影页可以全屏放在
大屏上，操作者用另一台手机/平板控制。

## 2. 推荐使用流程

1. 打开 `/event/editor.html`，选择/复制示例包，按会务最终版改议程、嘉宾、台本、AV/舞台 cue。
2. 点编辑器顶部“用此事件包打开主持页”，或手动打开 `/host.html?event_pack=<id>`。
3. 会前 10 分钟打开 `/event/preflight.html?pack=<id>`，把 PASS/WARN 过一遍；
   用 `/event/soundcheck.html` 在真实调音台/无线麦下做电平与回放测试。
4. 打开 `/event/speaker-timer.html?pack=<id>` 放到讲者可见的侧屏/平板。
5. 投影页点“打开画面”，再点“开始听会”（或“仅播放”排练）。
6. 操作者用 `/event/console.html?pack=<id>` 看当前项/倒计时，手动推进、静音、待命；
   有观众提问时用 `/event/qa-console.html?pack=<id>` 审核、生成草稿、编辑、播报。
7. 舞台监督/真人 MC 打印 `/event/rundown.html?pack=<id>`；断网/故障时用
   `/event/backup.html?pack=<id>` 的台词让真人 MC 照读。
8. 结束由控制台“结束并出纪要”二次确认；收尾词来自事件包的 `closing`。
9. 会后 `/event/recap.html?pack=<id>` 生成大会复盘简报，可复制/下载/打印。

## 3. 事件包字段（最小可用）

```json
{
  "schema": "kunyu.event_pack.v1",
  "id": "sample-conference-20261205",
  "title": "2026 神州鲲泰生态大会",
  "subtitle": "AI 联合主持 · 大会议程",
  "date": "2026-12-05",
  "venue": "北京·国家会议中心",
  "meeting_id": "mainconf-20261205",
  "start_at_index": 0,
  "opening": "各位来宾，大家好……",
  "closing": "感谢各位……",
  "emergency": "各位请稍候……",
  "timing": {"buffer_min": 0, "timezone": "Asia/Shanghai"},
  "operator": {
    "wake_word_required": true,
    "allow_voice_advance": false,
    "allow_voice_close": false,
    "confirm_close": true
  },
  "qa": {
    "mode": "strict",
    "collect": true,
    "submit_note": "打开 /event/qa.html?pack=... 提交问题",
    "max_questions": 200,
    "faq": [{"q": "几点开始", "a": "九点开始。"}],
    "sensitive_topics": ["价格", "人事", "竞品"]
  },
  "agenda": [
    {
      "id": "01",
      "title": "开场与大会致辞",
      "minutes": 10,
      "start_at": "09:00",
      "type": "speech",
      "speaker": "张伟",
      "speaker_title": "神州鲲泰 总经理",
      "script": "下面有请张伟总经理致开场辞。",
      "cue": "开场片结束、灯光起、领导上台",
      "av_cue": "主屏切大会主视觉，灯光由暗转亮，音乐渐弱",
      "speaker_cue": "请张伟从左侧上台，确认手持话筒与胸麦",
      "notes": "按会务最终版核对名单",
      "status": "pending"
    }
  ]
}
```

- `opening` / `closing`：非空时替换默认开场/收尾台词；留空则用旧默认。
- `agenda[].script`：非空时，推进到该项时鲲语直接念这段，替代模板串词。
- `agenda[].speaker` / `speaker_title`：仅在没有 `script` 时用于生成“下面有请……”。
- `agenda[].cue` / `av_cue` / `speaker_cue` / `notes` / `type`：保存和展示（导演台本/备份台词/编辑器），不自动播读。
- `start_at_index`：0-based，从第几项开始主持；之前项标“已跳过”。
- `operator.wake_word_required`：为 true 时，语音“下一项/散会”必须先叫“鲲语”。
- `operator.allow_voice_advance` / `allow_voice_close`：false 时忽略对应语音指令；
  大会默认 false，推进/结束只走控制台按钮。
- `qa.mode: "strict"`：知识库没有依据时明确说“记下来会后确认”，**不再用常识补答**。
- `qa.faq`：预审过的问答，命中后直接播，不经过 LLM。
- `qa.collect`：是否开放观众提问页；false 时 `qa.html` 显示“本场未开放”。
- `qa.sensitive_topics`：问题包含这些词时转人工/婉拒。
- `timing.buffer_min/timezone`：日程缓冲与时区展示；不改变主持计时。

## 4. 数据与 KB

- 事件包目录：`meeting_host/events/<id>.json`（环境变量 `EVENT_PACK_DIR` 可覆盖）。
  空目录首次访问会自动复制 `event_host/packs/sample_conference.json`。
- 观众问答：`EVENT_QA_DIR`（默认 `EVENT_PACK_DIR/qa`）下 `<id>.json`，最多 500 条，
  原子写；可用 `/api/event/qa/export?pack=` 导出 Markdown。
- 主持页的 KB（会议资料）使用事件包的 `meeting_id`。在 `host.html` 的“会议资料”
  抽屉上传大会手册/嘉宾介绍/FAQ 后，问答台/预检读同一份。
- 会中改台本：编辑器保存后，重新打开主持页生效；会中可用
  `POST /api/event/control {"action":"apply_pack","pack":{...}}` 热更新（会按标题保留
  当前项/已完成状态；改标题/顺序可能导致当前项顺延，慎用）。

## 5. 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/event/packs` | 事件包列表 |
| GET | `/api/event/pack?name=<id>` | 读取事件包 |
| POST | `/api/event/pack` | 保存（body `{"pack":{...}}`） |
| POST | `/api/event/pack/duplicate` | 复制（body `{"from","to"}`） |
| DELETE | `/api/event/pack?name=<id>` | 删除 |
| GET | `/api/event/state?name=<id>` | 事件包 + 实时状态（当前项/剩余/下一项/静音/待命） |
| POST | `/api/event/control` | `advance/back/jump/skip/mute/unmute/standby/resume_standby/time_check/speak_script/apply_pack/close` |
| GET | `/api/event/health` | 主持/渲染/TTS/ASR/LLM 五项健康检查 |
| POST | `/api/event/qa/submit` | 观众提交（无鉴权，按 IP 限流） |
| GET | `/api/event/qa/list` | 问题列表（操作者 token） |
| POST | `/api/event/qa/moderate` | 通过/拒绝/重置 |
| POST | `/api/event/qa/draft` | 生成回答草稿（调用 brain.draft_answer，不播报） |
| POST | `/api/event/qa/speak` | 人工确认后播报并标记已回答 |
| GET | `/api/event/qa/status` | 四状态计数 |
| GET | `/api/event/qa/export` | 导出 Markdown |
| GET | `/api/event/recap` | 大会复盘简报 Markdown |
| GET | `/api/event/backup` | 备份台词 Markdown |
| GET | `/api/event/preflight` | 会前检查 JSON（健康/日程/KB） |

写接口可选鉴权：设置 `EVENT_CONTROL_TOKEN` 后要求 `X-Event-Token`（问答的观众提交除外）。
编辑器、控制台、问答台都支持从 `localStorage["kunyu_event_token_v1"]` 读取令牌。
详见 `event_host/INTEGRATION.md`。

## 6. 测试

```bash
cd /root/kunyu-app
EVENT_PACK_DIR=/tmp/kunyu-event-packs-test \
EVENT_QA_DIR=/tmp/kunyu-event-qa-test \
HOST_MINUTES_DIR=/tmp/kunyu-event-minutes KB_ENABLED=0 \
PYTHONPATH=. venv/bin/python -m unittest \
  tests.test_event_pack tests.test_event_routes \
  tests.test_event_brain_extensions tests.test_event_start_wiring \
  tests.test_host_event_pack_static tests.test_host_stage_overlay \
  tests.test_event_qa tests.test_event_recap \
  tests.test_brain_rules tests.test_host_agenda tests.test_host_resilience \
  tests.test_close_meeting_order tests.test_brain_floor_integration \
  tests.test_brain_kb_wiring tests.test_caption_static \
  tests.test_host_floor tests.test_minutes_engine
```

## 7. 已知边界

- 控制台只操作**已经在 `host.html` 启动的会议**；它不会自己启动会议。
- 问答播报是“人工确认后播报”：`/draft` 只生成草稿，`/speak` 才入队；静音状态下 `/speak` 会 400，要求先恢复声音。
- 会中 `apply_pack` 更新议程时按标题保留状态；大规模改标题/顺序建议在会前完成。
- `cue/av_cue/speaker_cue/type/start_at` 只用于展示/导演台本/备份台词，不驱动自动 AV 动作。
- 舞台预览是静态设计页，不替代 `host.html` 的实时数字人画面；直播大屏已支持事件包的
  下一项/倒计时/演讲者名牌/字幕模式，但字幕是提词条（最多 3 行），完整台本在导演台本里。
- 观众提问页需要观众设备能访问 150 的 8010（同一内网/Wi-Fi）；若要公网/外网扫码，需要反代与鉴权，当前未做。
- 事件包/核心扩展目前部署在 150；源码仓库需要按 `PATCH-MANIFEST.md` 回迁。
