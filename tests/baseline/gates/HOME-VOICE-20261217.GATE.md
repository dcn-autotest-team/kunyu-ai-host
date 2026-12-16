# 首页私有语音对话 · 2026-12-17

范围仅为首页私聊和专用识别连接。未更改会议主持、模型、节目音色、渲染、线上配置或性能阈值。当前为评审版本，尚未放行部署。

## 真实页面与本地合成输入

Chromium，390 × 804 CSS 像素，DPR 1.5，北京时间。使用完整首页、真实 WebSocket、AudioWorklet 和 Web Audio。本地服务替身返回固定转写、三句 SSE 和每句 1.25 秒的测试音。点击「和 AI 对话」，允许模拟麦克风输入，识别为「请讲一个不少于一千字的苏轼故事。」第一句开始时点「本次对话」，服务端以 1001 关闭识别连接，等待 5.2 秒。期望三句都能播放、恢复监听且不重复发问。对照组仅不关闭连接。

| 入口与起始时间 | 正常对照 | 三次断线 |
| --- | --- | --- |
| 未改版 0614f05，http://127.0.0.1:53674/index.html ，12-16 23:48:48 | 1/1 播完 | 3/3 显示「语音识别连接已断开。」并停在第一句 |
| 候选版，http://127.0.0.1:37506/index.html ，12-17 00:16:53 | 1/1 播完 | 3/3 每次连接两次、提交一轮、播完三句并恢复监听 |

[修前断线](HOME-VOICE-20261217/before.png) · [播放字幕](HOME-VOICE-20261217/speaking.png) · [修后断线恢复](HOME-VOICE-20261217/recovered.png)

## 定向验证

- 116 项 Python 接口、识别与流式回归通过。阻塞第一句 WAV 尾部时，旧版只发出一次合成请求，候选版在尾部释放前发出第二次，音频事件按句有序。另以 1280 字合成故事验证完整拼接和追问历史。两项新增用例均先在原版本复现失败。
- 87 项 Chromium 测试通过，覆盖打断、权限、预取取消、投放隔离、断线恢复和小屏旋转。Windows 回环关闭时出现 socket 清理警告。13 项 Node 入口测试通过。
- 150 独立工作树基于 ed4a166，相关文件与 0614f05 相同，Linux `scripts/rules_gate.py` 通过。Windows 检出会改变可执行位和换行，静态门以 Linux 结果为准。
- Windows 快速集 `scripts/optimization_gate.py --unit-only --baseline tests/baseline/20261208_t16_30fps` 使用仓库示例配置。原版 20261217_001607 与候选 20261217_001130 均为 43 模块、6 失败、6 跳过。失败相同，涉及 fastapi、resampy 缺失，旧基线 20261204_full_clean 缺失，纪要眉题字号、第三方文件字节校验、Windows 路径分隔符。未调整这些断言。
- 演示冻结期间未跑线上模型、会议链路或真实麦克风回归。尚需在非演示窗口验证公网和内网的首声、句间间隔、千字内容质量和实际插话效果。模拟音频结果仅验证顺序和恢复行为。

复验可运行 `python -m unittest tests.test_home_voice_stream tests.test_home_voice_opening tests.test_home_voice_self_interrupt tests.verify_home_voice_bargein tests.verify_home_voice_wings tests.verify_home_voice_opening`。回退可撤销本次 PR 的提交。
