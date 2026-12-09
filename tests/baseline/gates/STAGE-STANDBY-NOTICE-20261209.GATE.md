# 舞台待命重复通知 · 2026-12-09

基线 f9b6bba。隔离 Chromium 对同一页面模拟两次 4008 拒绝：预期只提示一次，修前实际 4 次；修后 1 次。服务器 hello 接纳后再次 4009，会重新提示。其他错误照常显示，待命页继续重试。

仅回环网络运行 tests.test_index_bigscreen_showstate、tests.test_stage_homepage_toolbar、tests.test_index_audio_mute、tests.test_stage_panic_audio_order、tests.test_stage_edges：28 项通过，0 失败、0 跳过。JS 语法通过。不修改媒体播放、控制权规则、后端或生产配置。
