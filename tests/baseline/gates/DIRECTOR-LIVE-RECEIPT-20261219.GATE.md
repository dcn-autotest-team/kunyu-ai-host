# 编导台切换主持环节与播出监视器

2026-12-19 北京时间，基线 `4fe34f1d85e5064ac0fb6e244700d5ba42bbe393`。Chromium 实点，1366×768。生产处于 HOLD。本次未在会场开会、发布或重启生产服务。

## 复现及判定

入口 `http://127.0.0.1:<端口>/console.html?rehearsal=1&remote=1`。使用已保存的三项节目单和隔离令牌。点「接管本场会议」→「在大屏开始会议」→ 等待观众页连接、开场 → 返回控制页点「进入：项目进展」→「进入：总结」→「结束会议」→ 确认 →「查看本场纪要」。也从开场后的「进入编导台」执行同样的切换与结束操作。

预期每次先收到主舞台当前版本的画面回执，主持人再前进一项、播报一次。暂停、断流、旧流、隐藏、超龄画面均不得充当回执。原版每次第一次推进都报 HTTP 409，原文为「大屏未确认画面，主持未推进；请核对大屏后重试。」控制页停在「核对当前环节」，主持仍为第 1 项。已选 a924-glide-b，观众页 video 已呈现，台标画布按设计被移除，但 ready() 仍要求画布存在。copyFrame() 同样无法给监视器供帧。

| 版本与本地日志名 | 开始时间 | 端口 | 观察结果 |
| --- | --- | ---: | --- |
| 原版 trial2 | 22:10:57 | 25658 | advance 409 |
| 原版 trial3 | 22:12:10 | 24737 | advance 409，收到 confirm_output 没有发回 output_applied |
| 原版 trial4 | 22:12:37 | 38037 | advance 409，当前音频时钟 5.449 秒，画面已呈现 |
| 修改后 candidate1 | 22:13:44 | 61330 | 两次 advance 200，结束并打开纪要 |
| 修改后 candidate2 | 22:14:21 | 26162 | 两次 advance 200，结束并打开纪要 |
| 修改后 voice2 | 22:16:23 | 40269 | 同上，4 段中文语音，3 项议程已完成 |
| 修改后 guest | 22:17:37 | 36899 | 中间切到嘉宾标题卡，再回主持画面，4 段中文语音，打开纪要 |
| 修改后 pro | 22:23:11 | 61914 | 完整编导台操作两次推进及结束，4 段中文语音，打开纪要 |

## 完整编导台实测日志摘录

```text
22:23:20.029 POST /api/show/rundown/start 200
22:23:28.093 DIRECTOR CLICK 进入：项目进展
22:23:28.736 WS send output_applied 2
22:23:28.747 SPEAK 下面介绍本周项目进展。
22:23:28.765 POST /api/show/rundown/advance 200
22:23:36.347 DIRECTOR CLICK 进入：总结
22:23:36.886 WS send output_applied 3
22:23:36.897 SPEAK 感谢各位，今天的汇报到此结束。
22:23:36.915 POST /api/show/rundown/advance 200
22:23:44.094 DIRECTOR CLICK 结束会议…
22:23:45.032 SPEAK 今天的会议到这里，我是小泰，这一场没有发言记录，纪要里没有识别到结论或待办。散会。
22:23:56.360 POST /api/host/end-with-stage 200
22:23:58.864 GET /api/host/minutes 200
22:24:00.656 RECORD /minutes.html?file=20261219-222319-969690.md
22:24:01.464 brain closed 2
```

观众页 WebRTC inbound-rtp 的 totalAudioEnergy 依次为 0.1240、0.2843、0.4206、0.8607，audio 播放时钟为 5.773、13.907、23.059、37.456 秒。结束后舞台连接 idle，主持状态 closed。工作树本地证据位于 `test-artifacts/e2e/meeting/`，含对应日志、`pro/levels.json`、`pro/07-minutes.png`、`pro/minutes.md` 与 `guest/04-live-screen.png`。

使用真实前端、HTTP、WS、ShowState、会议注册表、HostRunner 和临时 SQLite。独立回环 WebRTC 使用 aiortc 测试视频。前两场替代 speak，后三场由实际主持队列驱动本地预制中文语音，使用 Windows Huihui 合成。未接真实数字人推理、生产音色、麦克风、ASR、物理扩音器或公网。模板、音色目录等辅助服务为隔离夹具或未挂载，不计入验收。

## 回归

- 67 项定向测试通过。覆盖 test_rundown_start、test_director_end_with_stage、test_director_audience_opening、test_director_same_screen、verify_director_mobile_disclosures，以及以下四项。专业台标题卡预览、确认上屏、PPT 第 2 页及播报、手机展开全部环节后口播内容和布局均验证。
- `tests.test_a924_presenter_browser.LiveSurface.test_direct_programme_frame_confirms_and_feeds_the_director_monitor` 修前失败，修后通过。检查真实像素、暂停、连接状态、旧流、隐藏、超龄、禁用轨。
- `tests.test_a924_presenter_flow.PresenterFlow` 中的 test_fixed_cue_ack_uses_current_programme_video_without_logo_overlay、test_primary_orphaned_audition_expires_without_any_authoritative_write、test_reconnect_after_lost_receipt_rejects_old_command_and_never_replays_candidate 通过。实际主舞台在视频暂停时不发成功回执。
- Linux 隔离树 rules_gate 通过。node --check 和 git diff --check 通过。
- Windows 快速集 `scripts/optimization_gate.py --unit-only --baseline tests/baseline/20261208_t16_30fps` 原版 20261219_221511 与候选 20261219_221730 相同。43 模块里 6 个因缺依赖或服务跳过，6 个失败，分别为 test_backend_validation、test_theme_static、optimization.test_optimization_gate、test_stage_sidebar_static、test_record_endpoint、test_agent_text_refs。未改基线或门禁。仅草稿评审，回退可撤销本提交。
