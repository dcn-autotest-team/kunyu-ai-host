# 启动会彩排视觉 · 发布前隔离验收

2026-12-09 UTC，基点 `7d9156d`。范围仅为彩排页 HTML/CSS/JS 和两张本地 WebP 图片；不修改正式播控、模型服务或媒体实现。

在只开放 loopback 的 Linux 网络命名空间，用 Chromium 执行：

```sh
python -m unittest -v tests.test_kickoff_rehearsal_browser tests.test_kickoff_two_hour_browser tests.test_kickoff_entry_browser
```

10 项通过 / 0 失败 / 0 跳过，7.732s。覆盖待机图在本地节目及人工接管时让位、退出后的待机恢复、节目单编辑和导入、移动端布局与管理入口。CSS/JS 版本参数已随页面更新，`git diff --check` 通过。此记录是发布前验证，不是 8010 上线证明；未运行不适用于本次彩排静态资产的模型和媒体门禁。
