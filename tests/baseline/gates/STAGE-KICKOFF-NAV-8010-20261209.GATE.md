# 8010 静态导航验收：主页与编导台 → 启动会彩排

- 发布目标：150 的 HTTPS 8010。现场代码起点 `798f572`；原有字幕和彩排改动分别保存在 `13cce73`、`ccc1072`，5 个文件与上线前工作文件逐一比对 SHA-256 一致。
- 导航候选 `1b63640` 与实测提交 `d5def88` 的整棵 Git tree 相同。基线主页含监看栏里的重复编导台链接，主页与编导台的下拉均没有彩排入口。
- 在独立工作副本和仅开放回环的网络命名空间内，用真实 Chromium 点击两个入口。主页「管理工作台」、编导台「其他现场工具」都打开新的 `kickoff.html` 标签，原窗口保留，彩排页未收到控制令牌，也没有下发演出指令。「直播中」旁重复入口已移除。
- 回归：以下 12 个测试目标共 **69 项，0 失败、0 跳过**（34.589s）。同批覆盖手机/桌面菜单、键盘操作、彩排节目单、路径前缀、字幕、全屏和应急静音。

```sh
python -m unittest -v tests.test_stage_modal_keyboard tests.test_control_routes.ConsoleStaticTest \
  tests.test_stage_homepage_toolbar tests.test_kunyu_path_proxy tests.test_kickoff_entry_browser \
  tests.test_kickoff_rehearsal_browser tests.test_kickoff_two_hour_browser \
  tests.test_stage_caption_playout tests.test_stage_caption_incremental tests.test_stage_edges \
  tests.test_stage_open_deadline tests.test_stage_panic_audio_order
```

- 范围：新增运行时差异仅为两页的导航标记和主页对应样式，不变更主持、字幕算法、推理/媒体服务、配置或性能基线输入。五道媒体性能门禁不适用于这次静态更新；没有用彩排测试代替现场声画验收。
