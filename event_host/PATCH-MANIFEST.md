# 大会事件包脚手架 — 150 热修清单（2026-12-04）

> 150 不是 git 仓库。本清单用于把 150 上已验证的改动回迁到源码仓库
> `D:\agent\kunyu-ai-host`（main），然后走正常 commit + `scripts/sync-150.sh`。
> 在回迁前，**不要**用旧版本的 `host.html` / `host/runner.py` 覆盖 150 上的文件。

## 1. 新增文件

```text
event_host/
  __init__.py
  schema.py
  store.py
  routes.py
  control.py
  INTEGRATION.md
  README.md
  PATCH-MANIFEST.md
  packs/sample_conference.json
  web/editor.html
  web/console.html
  web/rundown.html
  web/stage-preview.html
tests/
  test_event_pack.py
  test_event_routes.py
  test_event_brain_extensions.py
  test_event_start_wiring.py
  test_host_event_pack_static.py
```

## 2. 修改文件（相对 150 热修前）

| 文件 | 改动 | 默认行为是否变化 |
| --- | --- | --- |
| `host/brain.py` | 可选 `event/start_at`；agenda 新字段保留；`jump_to/skip_current/mute/unmute/set_standby/set_event`；`status()` 新增字段；strict QA/FAQ/敏感词；唤醒词/语音推进开关；自定义台词回声过滤；长收尾词超时自适应 | **否**：`event=None, start_at=0` 时默认开场/收尾/推进文案与旧版逐字一致 |
| `host/runner.py` | `start(..., event=None, start_at=0)` 透传给 `MeetingHost` | 否 |
| `server/host_routes.py` | `/api/host/start` 接收 `event`（dict）与 `start_at`（int），400 校验 | 否 |
| `server/routes.py` | `import os`；在 `add_static('/')` 前注册 `/api/event/*` 与 `/event/` 静态目录；try/except 包裹 | 否：event_host 缺失时只 warning |
| `web/host.html` | 可选 `?event_pack=<id>` 加载事件包；启动时传 `event/start_at/meeting_id`；KB 使用 pack.meeting_id；stage 标题显示大会名 | **否**：不带 `event_pack` 参数时行为不变；原有的 abnormalBanner 保留 |
| `tests/test_host_resilience.py` | 测试 stub 改为 `*args, **kwargs`（修复既有基线红） | 测试 only |

`host/runner.py` 的 150 线上版本在 16:52 还增加了 `tts_error/llm_error/render_audio_only/render_error`
状态字段；本次热修**保留**了这些字段，回迁时不要用旧副本覆盖。

## 3. 接入方式

`server/routes.py` 的 `setup_routes(app)` 中，必须放在现有
`app.router.add_static('/', path='web')` **之前**：

```python
    try:
        from event_host.routes import setup_event_routes
        setup_event_routes(app)
        if os.path.isdir("event_host/web"):
            app.router.add_static('/event/', path='event_host/web')
        logger.info("[EVENT] event pack routes enabled at /api/event/*")
    except Exception as e:
        logger.warning("[EVENT] failed to register event routes: %s", e)
```

并确保 `server/routes.py` 顶部有 `import os`。

## 4. 已验证

在 150 隔离副本 `/tmp/kunyu-event-test`（端口 8012）完成：

- 事件包 CRUD：保存/读取/复制/删除；空目录自动 seed sample。
- `/host.html?event_pack=sample-conference-20261205`：8 项/150 分钟加载；自定义开场白播出；
  `speaker/script` 保留；`start_at_index` 生效；`next`/剩余时间正确。
- 控制台：`advance/back/jump/skip/mute/unmute/standby/resume/time_check/speak_script/apply_pack/close`
  全部返回 200 且状态正确；控制台不创建 WebRTC，投影页会话不受影响。
- 编辑器：页面加载/保存/导出/导入；导演台本/舞台预览可打开。
- 回归：166 个 unittest（event + brain/runner/host/minutes）全绿；
  15 个 Playwright/WebRTC 测试全绿；所有页面 `node --check` 通过。
- 生产 8010 重启后：`/api/event/*`、`/event/*`、`/host.html`（无参数和带参数）均 200/无 JS 错误；
  `/api/event/health` 五项全绿。

## 5. 回滚

150 上热修前的备份（已复制到持久目录，`/tmp` 副本可能被系统清理）：

```text
/root/kunyu-backups-20261204/prod-brain-before-eventpack.py
/root/kunyu-backups-20261204/prod-host_routes-before-eventpack.py
/root/kunyu-backups-20261204/prod-routes-before-eventpack.py
/root/kunyu-backups-20261204/prod-host-before-eventpack.html
/root/kunyu-backups-20261204/prod-eventpack-before-v2.json
/root/kunyu-backups-20261204/kunyu-eventpack-20261204.tar.gz
/root/kunyu-backups-20261204/kunyu-eventpack-v2-20261204.tar.gz
```

`host/runner.py` 的旧副本缺少 16:52 的 status 字段，不要直接覆盖 runner.py；
只撤销 `event/start_at` 两个改动。

回滚步骤：

1. 停 `kunyu-app`；
2. 恢复 `host/brain.py`、`server/host_routes.py`、`server/routes.py`、`web/host.html`；
3. 保留 `host/runner.py` 的 16:52 状态字段，只撤销 `event/start_at` 两个改动；
4. 启动并跑 `/api/host/status` 与 `/api/event/packs`。

`event_host/` 与 `event_host/packs` 数据可保留；不注册路由即不生效。

## 6. 回迁到源码仓库

```powershell
# 在 D:\agent\kunyu-ai-host
# 1) 从 150 拷回 event_host/ 与 tests/test_event_*.py、tests/test_host_event_pack_static.py
# 2) 按本清单合并 host/brain.py、host/runner.py、server/host_routes.py、server/routes.py、web/host.html
# 3) git add ... && git commit -m "feat: conference event pack + control console"
# 4) bash scripts/sync-150.sh
```

注意：`scripts/sync-150.sh` 不覆盖 `meeting_host/`，所以 150 上的
`meeting_host/events/*.json` 会保留；这正是现场编辑的事件包。

---

# v2 扩展（2026-12-04 晚）— Q&A / 预检 / 计时 / 复盘 / 直播叠加

## 7. 新增文件（v2）

```text
event_host/qa.py                 # 观众问答 JSON 存储（EVENT_QA_DIR，原子写）
event_host/qa_routes.py          # /api/event/qa/*（submit/list/moderate/draft/speak/status/export）
event_host/recap.py              # 复盘简报/备份台词/日程分析（纯函数）
event_host/recap_routes.py       # /api/event/recap|backup|preflight
event_host/web/qa.html           # 观众提问页
event_host/web/qa-console.html   # 问答审核/草稿/人工播报
event_host/web/preflight.html    # 会前预检（健康/日程/KB/浏览器）
event_host/web/speaker-timer.html# 演讲者信心监视器
event_host/web/recap.html        # 大会复盘简报
event_host/web/backup.html       # 备份台词
event_host/web/soundcheck.html   # 会场音频自检（麦克风电平/录音回放/测试音）
tests/test_event_qa.py
tests/test_event_recap.py
tests/test_host_stage_overlay.py
tests/test_soundcheck_static.py
```

## 8. 修改文件（v2）

| 文件 | 改动 |
| --- | --- |
| `event_host/schema.py` | 可选字段校验：`qa.collect/max_questions`、`timing.buffer_min/timezone`、`agenda[].av_cue/speaker_cue`；不改变必需字段 |
| `event_host/packs/sample_conference.json` | 加 qa.collect/submit_note/max_questions、timing、8 项 av_cue/speaker_cue |
| `event_host/web/editor.html` | 问答/时间设置、议程 av_cue/speaker_cue、快捷入口（Q&A/预检/计时/简报/备份/音频自检）、可选控制令牌 |
| `event_host/web/rundown.html` | 显示 timing、av_cue、speaker_cue |
| `event_host/web/console.html` | 顶部“问答台”入口（随 pack id 更新）；请求自动带 `X-Event-Token`（读取 localStorage） |
| `event_host/web/preflight.html` | 顶部加“会场音频自检”入口 |
| `web/host.html` | 直播大屏叠加：stageCountdown/stageSpeaker/stageNext；`stage.captions` host_only/off；大会模式下字幕限 3 行、字号/不透明度收敛；无事件包时旧 stage 不变 |
| `host/brain.py` | 新增 `draft_answer(question)`：只生成 Q&A 草稿，不播报、不改状态 |
| `server/routes.py` | 在 event 路由之后新增 Q&A/recap 两组 try/except 注册；仍在 `add_static('/')` 之前 |

## 9. 接入方式（v2）

`server/routes.py` 现有 hook 已包含：

```python
    try:
        from event_host.qa_routes import setup_qa_routes
        setup_qa_routes(app)
    except Exception as e:
        logger.warning("[EVENT] failed to register Q&A routes: %s", e)

    try:
        from event_host.recap_routes import setup_recap_routes
        setup_recap_routes(app)
    except Exception as e:
        logger.warning("[EVENT] failed to register recap routes: %s", e)
```

生产 8010 已在 2026-12-04 18:01（150 本地日志时间 02:01）空闲时重启加载，验证：
`/api/event/qa/status`、`/api/event/recap`、`/api/event/backup`、`/api/event/preflight` 均 200；
11 个 `/event/*` 页面 + `host.html` 均 200；`/host.html` 无参数/带 `event_pack` 均无 JS 错误。

## 10. 测试（v2）

- 248 项 unittest 全绿（event pack/routes/QA/recap/stage overlay + 既有 brain/runner/host/minutes）。
- 15 项 Playwright/WebRTC 回归全绿。
- 隔离实例 8012 端到端：观众提交 → 审核 → draft → 编辑 → speak → answered；
  静音状态下 `/qa/speak` 返回 400；recap 含“问答回顾”；preflight 11 checks；
  speaker-timer 实时倒计时；stage 全屏叠加（倒计时/名牌/下一项）在真实 WebRTC 视频上可见。

## 11. 新增数据/环境变量

- `EVENT_QA_DIR` 默认 `EVENT_PACK_DIR/qa`；问答 JSON 与事件包分开，不参与 packs 列表。
- `EVENT_KB_STATUS_URL` 默认 `https://127.0.0.1:8010/api/kb/status`（8012 测试时需覆盖）。
- `EVENT_CONTROL_TOKEN`：写接口/问答操作者接口鉴权；观众提交不受影响。
- `localStorage["kunyu_event_token_v1"]`：编辑器/控制台/问答台共用令牌。

## 12. 备份与回滚（v2）

```text
/root/kunyu-backups-20261204/prod-eventpack-before-v2.json   # v2 覆盖前的事件包
```

v2 新增模块均为独立文件；回滚只需撤掉 `server/routes.py` 的两组 hook、恢复
`web/host.html` 与 `host/brain.py` 的 v1 版本，`event_host/qa*.py`、`recap*.py`
和对应页面可保留（未挂载即不生效）。问答数据在 `meeting_host/events/qa/`，
回滚不会删除。

v1 完整包（可用于恢复 v1 的 `web/host.html`/`host/brain.py` 等）：

```text
/root/kunyu-eventpack-20261204.tar.gz
```

v2 完整包（本次扩展，含 Q&A/预检/计时/复盘/备份/音频自检/直播叠加）：

```text
/root/kunyu-eventpack-v2-20261204.tar.gz
```

（该包会随文档更新重新打包；校验和以最终交付说明中的 `sha256sum` 为准。）
