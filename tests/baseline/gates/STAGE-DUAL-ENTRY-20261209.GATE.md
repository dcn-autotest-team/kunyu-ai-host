# 编导「连接画面」：内网直连与外网同源回退（2026-12-09）

候选基点 `a22bb8f`，150 同仓隔离工作树。**功能验证，不是生产发布签核。**

## 反例与放行判据

控制 WS 已收到命令、`/offer` 已应答，都不能证明浏览器收到了节目。用真实 Chromium 建立仅 relay 的连接，指定无可用候选的回环 TURN 地址；服务端照常返回 SDP。断言此时舞台没有本代可显示的首帧，编导不能显示「已出画」。旧路径可一直等待，单纯重启进程或等待 ICE 采集完成不能提供一条可用的媒体通路。

只有以下证据一起算出画：当前舞台的目标视频是测试节目 160×96、至少 14 次 rVFC 并读到两种不同的节目颜色、舞台音频元素上的真实轨道有非零样本，以及编导 **PGM 可见图片像素**跟随节目从红色变为绿色。控制回执、占位视频、缩略图 URL 变化与播放头时间都不能单独放行。

## 验证方法

- `venv/bin/python -m unittest -v tests.test_stage_dual_entry tests.test_stage_media tests.test_stage_media_access`。原编导/舞台 HTML、真实 Show Control / RTCManager / HumanPlayer / MediaRelay，临时 TLS 证书仅在测试 Chromium 固定公钥；代理为仓库原有带认证的 `/kunyu/` 代理。节目源为合成图案和音调；无生产 API、NPU、真实会议或公网 TURN 流量。
- 内网正常连接走原生 WebRTC；代理有 ICE 配置且直接候选可用时仍走 WebRTC（**不**把本机直连说成公网 TURN 成功）。代理没有 TURN 时直接走同源 WSS；有 SDP 但无可用 ICE 路由时，保留原有首帧观察窗，到期只切一次。编导发出的命令不是“出画”回执。
- 核查另外一名真实 WebRTC 观众不中断、原节目/player 不重建、两路共享一台渲染器；连接中取消后迟到的授权不能重启播放；新一轮连接、字幕、停止清理和已连通后的显式重连单独验证。
- 权限测试：只给已接管的主舞台发密钥；ticket 同源、限时、一次性、绑定这一路控制 WS。错误令牌、来源、主舞台更换、重放、过期和禁用开关都不能建立新节目流。
- Node：`node --test tests/stage_open_deadline.cjs tests/stage_edge_replay.cjs tests/console_director.test.cjs tests/console_practice.test.cjs`。Python 回归：RTC 生命周期/多观众续接/节目音色、路径代理、ShowState/路由、启动超时、舞台安全、后台编导监看、字幕、换形象重连及编导设置。

## 本轮结果

| 隔离 Chromium 从编导操作 | 实际媒体路径 | 舞台 rVFC / 音频峰值（归一化） | 编导 PGM |
|---|---|---:|---|
| 内网直连 | WebRTC | 14 / 0.443 | 红 → 绿 |
| 带认证前缀，原生 ICE 路径可用 | WebRTC | 14 / 0.444 | 红 → 绿 |
| 带认证前缀，无 TURN | 同源 WSS | 14 / 0.427 | 红 → 绿；字幕、专家台重连、停止均通过 |
| 带认证前缀，SDP 成功但 ICE 不通；另有内网观众 | WebRTC → 同源 WSS | 14 / 0.446 | 红 → 绿；另一观众仍在原节目 |
| 授权响应延迟，先取消再显式连接 | 同源 WSS | 14 / 0.467 | 红 → 绿；旧响应未恢复已取消的播放 |

- 双入口浏览器 5 项、实际封装/解码 1 项、权限与时限 5 项：**11/11 PASS**，51.572s。最初重连测试试图直接点普通台隐藏的按钮；改为像操作者一样先进入专家台、展开「维护与录像」，成功重连且仍是同一个播放器。没有改页面来绕过该用例。
- 既有编导/舞台 Node **38/38 PASS**；Python 相关回归 **139/139 PASS**，65.270s（后台舞台 → 可见 PGM 的绿色、蓝色分别在 1.803s、0.811s 观测到）。
- 正式 dry-run 自检 **34 PASS / 0 FAIL**；官方 unit-only **31 个模块 PASS**。这些计数不相加，也不代表组件和实机 E2E 已执行。
- 可复查本轮原始输出（150）：`/tmp/kunyu-dualentry-release.XAAKA327`（浏览器执行日志），`/tmp/kunyu-stage-final-gates.sMULjLl8/`（dry、unit、Node 和相关 Python 回归）。不要把媒体播放头时间当作点击至首帧延迟。

## 发布边界

- 性能基线始终为 `tests/baseline/20261208_t16_30fps`；隔离工作树补齐 150 原有 config 与只读评测依赖。第一次缺少本机配置、quality/llm 和旧版单测 fixture 导致预检/单测失败；补齐原文件后重跑，未改变阈值或测试名单。
- 真实组件（ASR/TTS/LLM/render）、隔离 E2E-A 全缓存/E2E-B 指定 miss：等待可独占共享渲染资源时段。线上舞台已连接，未拿正在使用的节目跑负载或重启。公网最终放行还需在原入口的受信任浏览器实点同一按钮，看 PGM 持续更新并听音；回环测试不代替现场证据。
- 兼容边界：同源回退要求入口允许已认证的 WebSocket 升级，以及浏览器支持 H.264/AAC MSE 和媒体元素 `captureStream()`（本次实测 Chromium）。仅当前主舞台、单条受限转码、复用现有节目；不开放新端口。不支持的浏览器保留 WebRTC 路径。必要时在维护窗口设 `KUNYU_STAGE_HTTPS_MEDIA=0` 并重启应用即可停用回退，无需改代理。
