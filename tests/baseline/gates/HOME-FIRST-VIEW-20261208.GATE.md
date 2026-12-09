# index.html 默认首屏与现场操作 · 2026-12-08

基线 `7d9156d1c3a52c72cc95f9a0f22a395e57ab83c8`。改前和改后均在仅有 loopback 的独立网络命名空间启动应用，使用独立 ShowState、数据目录和 Chromium 浏览器上下文。直接打开 `/index.html`，不带查询参数，不预设主题、会议、连接或控制权。没有打开生产舞台，也没有发起媒体连接。

| 默认首屏实测（CSS px） | 改前 | 改后 |
| --- | ---: | ---: |
| 1366×768：「开始连接」距视口顶部 | 606 | 154 |
| 390×844：「开始连接」距视口顶部 | 407 | 148 |
| 390×844：待机控制栏行数 | 3 | 1 |

- 两种尺寸均实看截图：主操作在画面之前，默认只显示连接、发言记录、设置、大屏。四个按钮高 44 px；无横向溢出。没有会话时不显示录制、下载或“声音已开启”。
- 桌面通过可见按钮进入浏览器原生全屏，用 Escape 返回，再打开发言记录。手机打开/关闭显示设置、展开管理工作台；在真实应用默认控制状态下显示设置中的字幕控制归属正确。两组实操均无未捕获异常、无控制台 error、无 /offer。
- 另用离线测试覆盖 320/390/1280/1920 宽度的布局与焦点顺序、会话建立后的录制和下载、节目静音与浏览器自动播放提示的隔离、字幕、投屏进退和断流重连。两种控制协议都不能覆盖“开启声音”的恢复提示。
- 负对照：改前、改后最初的两项大屏看门狗用例同样失败，原因是测试还在等待旧全局帧时钟并使用无法播放的空流。测试改为 Chromium 播放合成 canvas 视频，并停止供帧来验证真正的断流；断流仅重连一次，后台冻结不误重连，隐藏画面的迟到回调不冒充当前画面。没有更改生产看门狗或门限。

复跑（独立环境，仓库根目录）：

```sh
python -m unittest -v tests.test_index_client_experience tests.test_stage_homepage_toolbar tests.test_stage_modal_keyboard tests.test_index_webrtc_client tests.test_index_net_error tests.test_index_audio_mute tests.test_index_bigscreen_showstate tests.test_stage_caption_playout tests.test_stage_edges tests.test_multiview_client tests.test_kickoff_entry_browser
node --check web/assets/js/show-agent.js
node --check web/assets/js/stage-control.js
```

测试运行：原 11 个模块 71 项 OK；新增静音恢复断言后整组主页工具栏 8 项 OK。去重合计 **72 项通过，0 失败，0 跳过**。静态 JS 语法和 `git diff --check` 通过。截图 `before-desktop.png`、`before-phone.png`、`final-desktop.png`、`final-phone.png` 随交付提供。没有修改主持、模型、服务端或性能基线；未在生产进行录制、口型、性能门禁或真人易用性测试。
