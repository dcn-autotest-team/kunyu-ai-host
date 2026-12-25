> 历史文档：本方案的 iframe 只读镜像已在 2026-12-25 被状态驱动投影取代，见 `deploy/docs/CONSOLE-MIRROR-BASELINE-20261225.md`。

# 编导台直播实况预览 · 功能与性能基线（2026-12-24）

> 范围：编导台 `#guideSurface` 直播预览从本地示意图升级为真实大屏画面（只读 viewer iframe）。
> 本文记录功能回归基线、浏览器性能基线、门禁入口与回滚方式；只接受直接实测值，禁止估算/推算。

## 1. 变更摘要

- 直播中（`mode=live` 且舞台在线、可见、非自嵌套）`director-guide.js` 挂载单例
  `#guideLive` iframe：`./index.html?role=viewer&director_monitor=1`。
- 舞台页 `role=viewer` 本来就是只读多屏通道：只订阅 ShowState、不占/不抢舞台位、
  不执行命令、不建新媒体会话、display 静音；本变更只增加 `director_monitor=1` 监视器行为：
  - 跟随舞台实际大屏布局（`state.stage.bigscreen`，缺省回退 `display.bigscreen`）；
  - 跳过 `requestFullscreen()`，不写 `window.name`；
  - 把 `state.captions.recent` 最新一条投影到现有大屏/画面字幕样式，约 3.5s 清除；
  - 同源 `postMessage` 通知父页 `ready`，父页 8s 未就绪或出错则回退示意图。
- 舞台在线但页面在后台/最小化（`stage.viewport.visible=false`）：仍挂只读 iframe
  继续显示实况，标签为 `后台大屏 · 实况`；舞台离线/stale/同 tab 已有 `#localStage`
  或 `live_mirror=0` 时不挂 iframe，预览回退示意图并标 `大屏离线 · 示意`（连接失败为
  `实况未就绪 · 示意`），不出现 `已上屏`。
- 离开 live / ended / 全屏详情 / 页面隐藏：销毁 iframe 与计时器（含 viewer-leave）。
- 紧急回滚开关：控制台 URL 加 `live_mirror=0` 即退回旧示意图，无需改代码。

## 2. 性能基线（直接实测）

- 文件：`tests/baseline/20261224_console_mirror/perf.json`
- 环境：隔离 Chromium fixture，路由拦截位于 `/kunyu/` 前缀下，真实 `web/index.html`
  作为 monitor iframe、真实 `console-next.html` 相关脚本；mock ShowState（会议进行中、
  bigscreen=true、字幕 recent），`/offer` 返回测试失败以验证只走 display 角色。
- 场景 A：无 monitor iframe；场景 B：monitor iframe + 大屏布局 + 字幕投影；
  每轮 3s 采样、2 轮取中位数；另做 3 次 iframe 移除/重建生命周期后测堆。
- 实测中心值（2026-12-24）：
  - `ready_ms`：**169.55**
  - `heap_delta_mb`：**2.717**（A 1.235 → B 3.952 MB）
  - `nodes_delta`：**481**（A 6 → B 487）
  - `task_delta_ms_per_s`：**8.228**（A 0.536 → B 8.764 ms/s）
  - `long_tasks_delta`：**0**
  - `requests_delta`：**43**
  - `cycle_heap_mb`：**6.628**（3 次移除/重建后）
- 上限规则：`max = center + max(floor, |center| × fraction)`，`fraction=0.5`；
  `ready_ms floor=800`、`heap_delta_mb floor=20`、`nodes_delta floor=1200`、
  `task_delta_ms_per_s floor=120`、`long_tasks_delta floor=5`、`requests_delta floor=12`、
  `cycle_heap_mb floor=20`。具体 `max` 已写入 `perf.json`。
- 协议硬约束（任一违反 FAIL）：WS 只能 `role=viewer`、无 stage WS；`/offer` 只能
  `role=display` 且不带 `new_session/resume/refaudio`；除 `/offer`、`/api/rtc/viewer-leave`
  外不能有 POST；所有请求必须在 `/kunyu/` 前缀下；生命周期结束后 iframe 数回到 1 且无页面错误。
- 说明：本基线约束的是新增预览 iframe 的浏览器开销与协议边界；会议主链路（ASR/TTS/LLM/
  渲染/E2E）不改变，仍需通过既有五道门（`20261208_t16_30fps` 基线，阈值不得放松）。

## 3. 功能回归基线

- 文件：`tests/baseline/20261224_console_mirror/functional.json`
- 13 个契约场景：live 真画面、deck 隐藏私有翻页、stage 离线降级标签、stage 离线销毁 iframe、
  同 tab `#localStage` 禁第二 viewer、`live_mirror=0` 回滚、monitor 跟随 `stage.bigscreen`、
  字幕投影、`postMessage ready`、无 fullscreen/不占舞台位、普通 viewer 不变、`/kunyu/`
  相对路径矩阵、真实 `/kunyu/` 路径代理冒烟（iframe/资源/WS 全部在 `/kunyu/` 下、viewer 接受、ready 上报）。
- 自动用例：
  - `tests/test_console_live_mirror.py`（Playwright，`/kunyu/` 路径重写 harness + ShowState mock）
  - `tests/test_stage_monitor_mode.py`（真实 index.html monitor 模式 + 父页 postMessage）
  - `tests/test_console_mirror_proxy.py`（真实 `deploy/relay/kunyu_path_proxy.py` + 真实 Show Control WS；无生产端点）
  - `tests/test_console_mirror_static.py`（静态契约，进入 `ci_static_modules.txt`）
  - 原有 `tests.test_director_guide*`、`test_stage_viewer_mode`、`test_display_client`、
    `test_bigscreen_immersive`、`test_show_state` 等保持 0 FAIL；新浏览器模块已登记
    `scripts/ci_browser_modules.txt`。

## 4. 门禁与证据

- `venv/bin/python scripts/console_mirror_gate.py --functional-only`：免服务功能矩阵
  （`/kunyu/` 路径）。
- `venv/bin/python scripts/console_mirror_gate.py --perf`：实测 A/B/C 并对 `perf.json` 判定；
  `--record-baseline` 只在首次直接实测时使用。
- `bash scripts/ci.sh fast`：追加 functional-only 门；`bash scripts/ci.sh full`：追加
  functional + perf 门；`bash scripts/ci.sh mirror`：单独运行；`gates` 保持 §8 五道门原样。
- 产物：`tests/baseline/gates/CONSOLE-MIRROR-<id>.json` 与 `.GATE.md`（PASS/FAIL、原始指标、
  失败原因）。缺失证据视为未验证。
- 同时必须通过：`scripts/rules_gate.py`、`optimization_gate.py --dry-run/--unit-only
  --baseline tests/baseline/20261208_t16_30fps`、`bash scripts/ci.sh gates`（五道门；阈值不放松）。
  如果会议进行/他人 NPU 占用导致门禁无法运行，报告 blocker，不使用推算值。

## 5. `/kunyu/` 反代验证

- 所有新增 URL 保持相对路径（`./index.html?...`）；CSS/JS 版本 query 已更新。
- 现有测试 harness 以 `https://<host>/kunyu/` 前缀重写页面/脚本/API/WS；新增用例断言
  iframe `src` 解析到 `/kunyu/index.html?role=viewer&director_monitor=1`，无根路径泄漏、
  无 `/kunyu/kunyu/` 双前缀。
- 部署后（无会议/无 HOLD）需在 `https://kunyu.yanwh.ggff.net/kunyu/index.html` 与
  `/kunyu/console-next.html` 做一次页面点击复验并留截图；异常立即回滚。

## 5.1 2026-12-24 修正：默认静音 + 预览延迟

- **默认静音**：编导台预览 iframe 仍走只读 viewer/display，但改为硬静音——`viewerAudioSilent()` 在 `KUNYU_DIRECTOR_MONITOR` 下只认 `monitorAudioOverride`，默认 false；iframe 内自带「开启声音」按钮隐藏且 `enableAudio()` 直接返回，只有编导台预览上的 `#guideLiveAudio` 按钮通过同源 `postMessage({source:'kunyu-director',type:'monitor-audio',on})` 才能临时打开/关闭。离开直播/重建 iframe 自动回到静音。
- **预览延迟**：`MediaRelay.subscribe(..., buffered=True)` 会给每个订阅者建无界队列；第二路浏览器预览编码稍慢就会越积越慢。`server/rtc_manager.py` 的 `_add_tracks()` 对 `role=viewer`（display/监视器/副屏）改为 `buffered=False` 最新帧语义，舞台/主机角色保持原行为。需重启 `kunyu-app` 生效（先 `restart_gate --busy` 确认空闲）。
- 回归：`tests/test_console_live_mirror.py::test_preview_audio_button_defaults_off_and_toggles_iframe`、`tests/test_stage_monitor_mode.py::test_monitor_audio_defaults_muted_and_parent_can_toggle`、`tests/test_console_mirror_static.py::test_viewer_peers_use_latest_frame_video_to_avoid_queue_lag`；functional matrix 增补 3 条。

## 6. 回滚

1. 临时开关：编导台入口加 `live_mirror=0`，预览立即回退旧示意图。
2. 代码回滚：`git revert <commit>` 后提交并 `git push backup main`，由 `kunyu-git-sync.timer`
   自动拉取部署。
