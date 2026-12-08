# 编导台快捷键与主页退屏回归 · PASS（2026-12-08）

基线 `4fe9146d`，本地 Chromium / Playwright 1.65.2，节目状态在内存中。未请求 8010，未开会、切换现网节目或调用模型。只改编导台提示和 UI 用例；未改 TAKE 权限、按键处理、舞台退屏实现或性能基线。

| 反例及正常对照 | 未修基线 | 修后 |
|---|---|---|
| 普通台 → 专家台 → 普通台，打开设置，对照按钮提示与实际按键 | 设置只写 `Shift + Enter`；普通台不能用它直接上屏 | 设置及按钮提示随模式切换。普通台组合键只聚焦，Enter 确认；专家台组合键直接切。换模式、打开设置均不切节目 |
| 打开预检，在抽屉「审计」按组合键；或切到审计后按 Esc | 原用例同时匹配抽屉外「命令记录」与抽屉内「审计」，两条严格定位错误 | 在有直接切播能力的专家台，抽屉内不切、关闭后组合键只切一次；切换分区再 Esc，焦点回到外部入口 |
| 390px 大屏 → Esc → 1280px；另测点大屏后立即 Esc | 原多尺寸用例 3/3 轮在改变窗口大小时报 `Browser.setWindowBounds`；专门核对原生窗口的对照 3/3 轮通过 | 观察覆盖层收起、文档退出全屏、Chromium 窗口回到 normal，再实际改尺寸。两条用例连续 10/10 轮通过；未通过增加超时或无条件等待来放行 |

定向复现/验收（仓库根目录）：

```sh
python -m unittest -v tests.test_stage_modal_keyboard tests.test_stage_homepage_toolbar tests.test_console_practice
node --test tests/console_director.test.cjs tests/console_practice.test.cjs tests/stage_edge_replay.cjs tests/stage_open_deadline.cjs
```

- 定向 Python 17/17。最终用第二份隔离源码副本应用补丁，同时保留首次测试时工作区已有改动以核对兼容，不将它们打入补丁。
- 该副本复跑编导/舞台/字幕 44、连接/控制 16、播放 9、侧栏/历史 7：合计 **76/76**（75 个 Chromium 用例、1 个静态用例），0 FAIL / 0 SKIP。上述大屏重复对照另计。Node 离线时序 **32/32**。
- 不含 ASR/TTS/LLM/render 等受管改动，不适用五道性能门禁。此验收不代表已同步上线或已验证物理投影、音响。
