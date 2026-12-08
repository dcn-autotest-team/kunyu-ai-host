# 字幕交互验收 · 2026-12-08

**状态：离线候选已验证，未放行生产。** 观众看当前发言；发言记录供本页回看；屏幕资料只展示资料。关闭字幕不静音、不停止记录、不删除纪要。

## 对照与范围

- 源基线：`4fe9146d2b8b349638b8d294a17db0ac1bcd15cd`。隔离副本保留接手时已经存在的长句按短语推进改动及对应测试（`web/index.html`、`tests/test_stage_caption_playout.py`）。完整候选补丁含这两项，不含现场 kickoff 改动。不应直接套用到有未提交修改的部署树。
- 只改前端展示、控制与回归；复用现有媒体事件和 Show Control 命令。未改服务端协议、主持话术、模型、声音、录像、媒体传输、固定缓存或性能基线。
- 真实 Chromium + 断网夹具 / 随机环回静态端口；编导测试使用内存 ShowState。合成发言，不接会议和 GPU。由同一执行者在干净源码副本上应用补丁复验，非独立现场验收。

| 修前同条件反例 | 最终候选 |
|---|---|
| 编导隐藏「仅主持人」后状态为 `(False, off)` 而非 `(False, host_only)`，重新打开可能扩大范围 | 关闭、刷新、再打开仍是仅主持人；主动选择全部才改变范围。送达与舞台确认分别显示。 |
| 独立舞台找不到名为「字幕」的开关；「完整字幕」实际是记录抽屉 | 键盘一键关闭，画面不出字，已确认发言仍可回看。受控舞台只读，投影不带记录与设置。 |
| 会议页 host_only 隐藏 partial，却显示会场 final | 定稿及草稿均受来源限制，不按人的显示名判断。正常主持词仍显示，取消/迟到的结束事件不抢回画面。 |

## 通过项

从干净基线实际应用代码补丁后：下面两组 Python 测试 **77 + 18 PASS**，另有 **10 项 Node 事件回放 PASS**，均无跳过。覆盖 320/390/1280/1920 像素舞台、投屏收起私有界面、同一句的播放/取消/断线、资料两栏与全屏、记录过滤/跟随和键盘焦点。

```bash
python3 -m unittest -v tests.test_stage_caption_playout tests.test_stage_caption_incremental tests.test_host_stage_overlay tests.test_console_stage_safety tests.test_stage_homepage_toolbar tests.test_caption_text_js tests.test_caption_static tests.test_caption_meaning.StageMeaningTest tests.test_stage_modal_keyboard.StageKeyboardTest.test_open_transcript_cycles_focus_and_escape_returns_to_trigger tests.test_stage_modal_keyboard.StageKeyboardTest.test_stage_management_menu_and_caption_options_fit_viewport
python3 -m unittest -v tests.test_index_client_experience.IndexCaptionToolsTest tests.test_index_client_experience.IndexRecordingToastTest tests.test_index_bigscreen_showstate tests.test_index_stage_sidebar.StageSidebarBrowserTest.test_program_graphic_two_box_and_pagination tests.test_index_stage_sidebar.StageSidebarBrowserTest.test_escape_priority_between_caption_drawer_and_material tests.test_stage_sidebar_static
node --test tests/stage_edge_replay.cjs
```

独立试用 HTML 附加验证：320/1280 两种宽度，开关、范围保留、会场仅进记录、主持人上屏、键盘与无横向溢出通过，页面错误 0、外部网络请求 0。此项不证明真实媒体同步。

## 未通过与边界

- 较大范围初检：153 项，149 通过、1 FAIL、3 ERROR。对四项单独在未改版基线复验，同样 1 FAIL、3 ERROR：`test_stage_modal_keyboard` 的两个编导抽屉用例（audit 选择器匹配两项）；`test_index_client_experience` 的大屏帧时钟等待及可见大屏停滞重连次数用例。未修改这些断言，也不视为通过。
- 定向复验一度遇到 Chromium 原生全屏仍在退出时调整窗口大小失败。工具栏测试改为先确认真实进入，再核实 DOM **及浏览器窗口** 都退出；未改媒体行为、未放宽阈值。离线样稿初版在 320px 横向溢出，修正样稿画布尺寸后以同一宽度复验。
- 未做全库回归；未跑五道媒体性能门禁（无该节受管改动，且未占用现网）；未做真实会议投影/外放验收。短语推进是基于片段起止的阅读辅助，不是逐词声学对齐。

## 面向 8010 主线的复验（北京时间 2026-12-09）

- 发布基线已更新为 `168e6dea3556ad7a777974fba0af22c1c7715a56`。相对该提交的补丁不重新引入原有标点播放或彩排工作文件，保留切播快捷键、原生全屏验收与新的彩排导航。
- 修前：舞台音轨播放位置固定、只让页面时钟走 3 秒，已显示字符从 17 增至 22；会议页在没有播放进度时也把“下一项是预算”放上屏。两个浏览器测试均 FAIL。
- 修后：两页只用同一媒体源实际推进的 `currentTime` 估计段内位置；停住时仍显示当前短语。真实 Chromium 合成音轨暂停 1.6 秒不翻句，恢复后翻句，打断后清空且不入发言记录。匹配的正常 end 仍取自服务器，本项不证明逐词声学对齐或物理音响延迟。
- 在上述发布基线的独立源码副本，字幕、会议页、控制台、全屏、资料、记录、导航和键盘 **109 项 Python 通过，20 项 Node 通过，0 失败、0 跳过**。新增反例见 `test_stage_caption_playout` 与 `test_host_stage_overlay`；此结果不是整库回归或 8010 已发布的证明。
