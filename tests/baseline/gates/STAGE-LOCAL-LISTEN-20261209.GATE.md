# 副屏本地监听与暂停提示 · 2026-12-09

基线 `feca71f`。现场对照：同一个 index 页面在暂停时有字幕、无声、嘴型不动；操作人恢复播放后，同一测试语有声音、有嘴型。此次改动只解释和恢复本机播放，不自动播放或取消节目静音。

- 红测：在基线 Chromium 中接入合成音视频轨，设置本页为非声音主屏，音轨已静音却没有可见的「开启声音」操作（`test_secondary_screen_can_choose_local_monitoring`）。
- 绿测：副屏手动监听不接管主屏；第一次播放被浏览器拒绝后可重试；暂停画面时提示原因且不自启；恢复播放后提示消失。两种播控协议下，节目静音时按钮不可用，调用页面方法也不能解除节目静音。
- 在只有 loopback 的独立网络命名空间运行以下 8 个模块：**64 项通过，0 失败、0 跳过，114.018 秒**。JS 语法和 `git diff --check` 通过。

```bash
python -m unittest -v tests.test_index_audio_mute tests.test_stage_homepage_toolbar tests.test_stage_panic_audio_order tests.test_stage_edges tests.test_multiview_client tests.test_index_bigscreen_showstate tests.test_index_client_experience tests.test_stage_caption_playout
node --check web/assets/js/stage-control.js
```

范围：仅舞台前端；未改模型、缓存、后端或播放协议，未在现网试播。静态发布无需重启；回退用 `git revert <本项提交>` 后按相同静态发布流程上线，并检验 8010 返回的 HTML/JS 与回退版本一致。
