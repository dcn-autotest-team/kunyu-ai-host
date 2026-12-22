# 编导台后台继续会议 · 2026-12-22

范围为 console-next、主舞台与 Show Control 的会议回执。未改主持文本、模型、音色、渲染服务、性能阈值或基线。仅供 PR 评审，未放行部署。150 有 HOLD，未在生产启动会议、跑性能回归或重启。

## 点击复现及对照

入口为 `/console-next.html?rehearsal=1&remote=1`。本机时间，目录以工作区 `.cowork-temp/` 为根。使用隔离服务、Chromium、回环 WebRTC，模拟 document.hidden 和暂停动画帧。期望在媒体持续可用时正常开场和推进，每次只播一次，音频暂停时不推进。

- 12-21 15:42–15:44，ee39515。在本地隔离服务点击接管本场会议 → 在大屏开始会议。3 次出现“没有主持人画面，待机图不能开会。请恢复大屏连接。 本次未开会。”。重试后切回编导台，3 次出现“大屏在后台，请切回前台。”，无推进请求。见 `bg-probe/orig{1..3}.log`、`flow{1..3}.log`。只放开按钮后，15:46 点击进入项目进展仍返回 409 “大屏未确认画面，主持未推进；请核对大屏后重试。”，见 `bg-probe/beforeack1.log`。
- 12-21 15:47，同路径复验。开场 200，切到后台后两个环节分别收到版本 2、3 的 rundown_applied，推进均为 200。见 `bg-probe/post1.log`。只有会议命令可使用该回执，普通上屏仍需可见画面。
- 12-21 15:44–15:46，低带宽双页夹具 `https://novice.test/kunyu/console-next.html?rehearsal=1&remote=1`。点击开场原报“低带宽大屏不在前台，未开会。请把大屏切回前台。”。复验新帧、音频包和音频上下文正常时只发 1 次开场 POST，帧或音频过期、音频上下文挂起时 0 次。见 `bg-director/test-artifacts/e2e/bg-low/{precheck,verified}.log`。后台编导台在授权接管后推进虚拟时间 60 秒，原先不续约，修后只续自己的租约，退出后停止，见同级 `bg-lease/{pre,post}.log`。
- 12-22 09:30:59–09:31:41，适配 8586c42 自动接管入口。访问 `http://127.0.0.1:22171/console-next.html?rehearsal=1&remote=1` → 开始会议 → 后台大屏 → 下一步（项目进展，嘉宾）→ 下一步（总结）→ 结束会议 → 确认 → 查看本场纪要。4 次 POST 均为 200，两个独立版本已确认，brain closed，四段本地音轨累计能量递增。见 `bg-probe/accepted-guest2.log` 与 `accepted-guest2/07-minutes.png`。完整编导台从更多操作进入，嘉宾、总结均推进成功。暂停大屏音频后点击推进返回 409，点击核对状态未重播。见 `bg-probe/accepted-unit1.log` 和可复跑的 `tests.test_director_background_meeting`。
- 回环与夹具无法验证物理扬声器、真实投影或系统冻结、丢弃标签页。后台回执只证明当前环节和媒体状态，不证明观众可见。冻结超过租约期限仍需重新接管。

## 验证

下列本地日志在 `bg-final/test-artifacts/e2e/`，未将临时数据、配置或录制内容提交。

- 通过 153 项，覆盖 tests.test_show_routes、test_show_state、test_rundown_start、test_rundown_advance（targeted.log）。另通过后台回环 2 项、开场 20 项、引导和简版入口选测 14 项、续租 1 项、主舞台回执 6 项（bg-low/final-receipt.log）。原版未连接数字人时普通名牌不能确认，测试拆为无画面名牌拒绝、独立标题卡和解码后的幻灯片确认两条路径。
- 4 个 JS 脚本 node --check、git diff --check 通过。Linux 在 401a6af 的隔离归档应用补丁，scripts/rules_gate.py 全过（rules-linux.log）。Windows 原版检出有 CRLF 文档计数和可执行位差异。
- Windows 快速集 `python -X utf8 scripts/optimization_gate.py --unit-only --baseline tests/baseline/20261208_t16_30fps` 未全绿。候选 quick.log 与未改的 8586c42（bg-control2/quick.log）均为 31 通过、6 失败、6 跳过，逐模块相同。失败为 test_backend_validation、test_theme_static、optimization.test_optimization_gate、test_stage_sidebar_static、test_record_endpoint、test_agent_text_refs。跳过为 test_tts_first_piece、test_tts_gap、test_omnitts_buffer、test_voice_failover、test_release_agent、test_tts_edge_loop（环境缺少依赖或服务）。未修改门禁。
