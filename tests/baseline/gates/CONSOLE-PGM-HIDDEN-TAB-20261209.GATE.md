# 舞台标签在后台时的导播监看（2026-12-09）

基线 `ca7b4ef65691dbc611cca0b2deb801bd56bb0083`。结论：**专项通过，完整播控门禁仍有基线失败，未现场验收、未发布**。候选只取消 Show Control v1 舞台 JPEG 回传的可见性短路，并更新舞台页引用的脚本版本。原有 200ms 定时器、视频元素选择、WS 连接/背压检查均不变；未改变导播台后台取图策略。

## 发布前复验（GitHub main 基底 `d77e2e3`）

上面的 1 FAIL 属于 `ca7b4ef` 的历史对照。`d77e2e3` 已将形象、音色的检查移到实际负责它们的编导台，并纳入节目设置回归。本修复没有改门禁或阈值。

- 同一补丁、同一双标签用例，带桌面 Chromium：绿色 **0.418s**、蓝色 **0.992s**，无切回舞台、无第二次媒体连接。
- 完整播控门禁：**26 PASS / 0 FAIL / 3 SKIP**；[门禁原始报告](CONSOLE-PGM-HIDDEN-RELEASE-D77E2E3-20261209.GATE.md)。实机音视频、90 分钟彩排和模型硬件延迟未测。
- 同一候选的舞台播放、多观众、导播安全、资料与图形回归：**24/24 通过**（81.378s）。所有测试均在独立 loopback 网络运行；不是现网试播。
- 回滚：在源码库 `git revert <本修复提交>`（保留其它导播改动），按相同静态发布流程 `bash scripts/sync-150.sh --no-restart`，再核对服务状态及 HTML/JS。上述数据仅是发布前证据。

## 复现与判据

在只有 loopback 的独立网络命名空间内运行两个 Chromium 标签：真正的 `index.html` 和 `console.html`、独立 ShowState/审计、正常 WS 和 HTTP 取帧；只有媒体信令和输入视频轨为测试替身。关闭自动化的强制聚焦，保留浏览器本身的后台定时器节流。先在舞台前台送红色，进入导播台后确认舞台 `document.hidden === true` 且 PGM 显示红色；向同一轨依次送绿色、蓝色，保持导播台在前台，检查可见 PGM 图片的实际解码像素。旧帧重发、新时间戳或状态“在线”均不能通过。5s 是该回归的超时（现有 ShowState 预检也以 5s 为新鲜度上限），不是现场延迟指标。全程只允许建一次舞台媒体连接。

| 条件 | 绿、蓝出现耗时（从改变合成输入到 PGM 检出；非生产性能分位数） | 结果 |
|---|---|---|
| 原版，带桌面 | 红色正常，绿色等待 5s 未出现 | FAIL（原反例） |
| 候选，带桌面 / Xvfb | 0.412s、1.026s | PASS |
| 候选，全功能 Chromium 无头模式 | 1.413s、1.016s | PASS |

夹具开发中，默认 Playwright 启动参数使非活动页仍报告可见，另一次单帧输入未产生可解码首帧；这些都不是故障红测。表格为冻结后的同一用例；同一执行者的隔离复验，不是独立现场验收。

## 复核命令与边界

```bash
# 在独立源码副本、已启用 lo 的隔离网络中运行
xvfb-run -a python -m unittest -v tests.test_console_background_preview
python -m unittest -v tests.test_console_background_preview  # 无 DISPLAY
PYTHONPATH="$PWD/tests" python -m unittest -q tests.test_index_client_experience tests.test_stage_playback_sync tests.test_multiview_client tests.test_console_stage_safety
python tests/tools/show_control_gate.py --id CONSOLE-HIDDEN-STAGE-20261209
node --check web/assets/js/show-agent.js
git diff --check
```

- 相邻舞台播放、多观众和导播安全：29 项通过、0 跳过（114.098s）；JS 语法和 diff 检查通过。
- 完整 Show Control 门禁：原版、候选均 **25 PASS / 1 FAIL / 3 SKIP**。同一失败为旧舞台 DOM 契约仍要求 `offerAvatar`、`offerRefAudio`；未添加假控件或放宽检查。三项跳过是物理音视频、90 分钟真实彩排和 TTS/渲染硬件。没有跑全仓测试；纯静态监看改动不涉及 §8 受管路径、模型、主持文本或缓存。
- 未提交、同步、重启或在现网切节目。浏览器完全冻结/休眠不在本次覆盖内。回滚候选时同时还原舞台页的资源版本与 `show-agent.js`。放行前需处理既有契约门禁，并在非会议窗口用实际浏览器验看。
