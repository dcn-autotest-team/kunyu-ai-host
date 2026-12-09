# 隔离 E2E 启动器：就绪探测与报告归属（2026-12-09）

**PASS 仅指启动器；不代表真实组件、E2E-A 或 E2E-B 通过。** 基点 `d3a8ef0`，不修改应用、模型、已批准的性能基线或播放策略。

- 原版反例：用测试子进程执行 A/B 启动路径，`wait_status(base, 90)` 将整数当作子进程，报 `AttributeError: 'int' object has no attribute 'poll'`。独立排除这一异常后，下游退出 0 搭配 SKIP、错误的 run、跳过的 E2E 或旧的 PASS 报告都可能误放行。原始反例在父版本 `d467629`；两个基点的启动器相同。
- 修复：将新建实例的进程句柄和 90 秒超时分别传给就绪检查。使用新报告 ID，不覆盖旧 JSON 或 GATE.md。子门退出 0 后必须同时有两份文件，JSON 明确属于本轮、总体与 E2E 均为 PASS 且无失败。默认参数与已批准的 T16/30fps、A 0.5s / B 3.2s、开场 0.5s 一致。生成的 JSON、表达指标的代码和基线文件未改。
- 隔离 HTTPS 行为对照：在仅有 lo 的网络命名空间使用真实子进程、临时自签证书、合成素材目录及明确标记的测试报告。正常 hit / miss 均走到下游（退出 0）；缺报告 / SKIP 分别退出 1；重复 ID / 子进程提前退出分别退出 2，均未触发下游。源素材保留；miss 只移除运行副本中的指定条目。
- 集成回归：`tests.test_e2e_b_runner`、`tests.test_stage_evidence_boundaries`、`tests.optimization.test_optimization_gate` 和首帧工具相关四个模块，在最终基点运行 **60 项，0 失败，0 跳过**。初次相邻测试缺未随 Git 分发的历史 TTS / 质量样本；补入已有夹具原件后复跑，未调整断言或阈值。
- 核验记录：150 私有目录 `/root/kunyu-candidates/accept-20261209.1G6cJEFf/e2e-runner/evidence/` 内的 `before.log`、`tls-smoke.log`、`integrated.log`。没有调用共享推理、连接生产节目或测量实际首声；正式发布候选仍须独占窗口并核对真实播放、命中数及性能证据。
- 回退：撤销本工具提交并按原流程同步；对已连接的舞台及媒体进程无影响。
