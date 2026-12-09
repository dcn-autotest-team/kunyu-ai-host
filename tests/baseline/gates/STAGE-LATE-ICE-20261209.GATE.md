# 舞台页单次 offer 的晚到中继候选 · 2026-12-09 UTC

**隔离回归通过，公网验收待做。** 基线 `b9fc1ac5c2002c1381f043abb51f9fa742c260cf`。基线和候选的舞台页 Git blob 分别为 `6f5fbc25e40faeacb39015ac4a512b381f112cc2`、`fd39bfb4c8ef3cfd0316031a13a7c49d6ba339ee`。

舞台只提交一次 SDP。基线在 ICE 采集等待结束时保存 `localDescription`，随后等候节目设置。此间浏览器可以更新自己的 SDP。候选把读取移到两项异步查询结束并确认仍是当前连接之后，紧接着构造请求。采集时限、接口、续接条件和服务端均沿用原行为。POST 以后的候选不在这次修复覆盖范围内。

## 可重复的信令回归

在候选检出目录运行 `node --test tests/stage_open_deadline.cjs`。要复现旧行为，将同一版本的 `tests/stage_open_deadline.cjs` 放入基线的独立工作树，再执行同一命令。用例从实际舞台页加载 `start()` 和 `negotiate()`，通过可控时钟、模拟 peer 和节目查询固定事件顺序。

| 验证 | 基线 | 候选 |
| --- | --- | --- |
| 5000 ms 采集等待届满，节目查询挂起，5200 ms 浏览器在 host 后新增 relay 然后查询完成 | 仅提交一次，SDP 漏 relay，断言失败 | 同一时刻仅提交一次，SDP 含 host 与 relay |
| 同一时序，无新增候选 | 5200 ms 仅提交一次 host SDP | 同左 |
| Node 24.22.3 舞台启动套件 | 13/14，唯一失败为晚到 relay | 14/14 |
| `tests/test_index_webrtc_client.py` 的五项既有 Chromium 测试（模拟 peer） | 本轮未跑 | 5/5，覆盖取消、迟到应答、失败重连、录像控件复位和应答错误 |

Python 入口 `python -m unittest discover -s tests -p test_stage_open_deadline.py` 也通过，调用的是上表同一组 Node 用例。

## 真实浏览器与 TURN/TCP 对照

Chromium 158.0.8127.0、Playwright 1.62.0、coturn 4.6.1。隔离 HTTP 服务在回环地址使用仓库的 `rewrite_text` 和 `build_ice_script` 返回 `/kunyu/index.html`。点击舞台的开始按钮，通过实际 `/kunyu/offer` POST 与另一条原生浏览器 PeerConnection 交换 SDP。发送端以 canvas 产生 160×96 合成视频。中继和两个 peer 都在同一台测试机。此组仅运行舞台内联业务脚本，外链界面脚本用空响应隔离。

两端均使用本机 TURN/TCP 和 relay-only。接收端到 TURN 的 TCP 连接延迟 5.4 秒，页面采集上限设为公网默认的 5000 ms，节目查询延迟 1.6 秒，发送端直接连接同一本机 TURN。每项时间从本次点击开始计算。每个版本都只发出一次 `/kunyu/offer`。观察窗为点击后 12 秒，结束后再等 0.9 秒取统计。选中对取自 transport 的 `selectedCandidatePairId`，首帧取自当前可见 `#video` 的 `requestVideoFrameCallback`。

| 实测 | 基线 | 候选 |
| --- | --- | --- |
| 首批 relay 出现 | 5482 ms | 5485 ms |
| 接到 POST 的时刻及当时浏览器 SDP 的 relay 数 → 请求体中的 relay 数 | 6649 ms，3 → 0 | 6640 ms，3 → 3 |
| 页面应用 answer | 6807 ms | 6787 ms |
| 选中候选对 / ICE / DTLS | 无选中对，ICE checking | relay ↔ relay，TCP 中继，ICE 和 DTLS connected |
| 入站视频 RTP | 无视频统计项 | 收到 24 包、24 帧，已解码 23 帧 |
| 可见元素呈现 | 窗内无回调，宽度 0 | 6908 ms 呈现 160×96，舞台进入 live |

使用仓库的舞台外链 JS 重跑相同时序，目标帧观察窗加至 26 秒，结束后再等 0.9 秒取样。基线在 6646 ms 提交 0 条 relay，6783 ms 应用 answer，观察窗内没有目标远端画面，舞台进入 error，测试退出 1。候选在 6669 ms 提交 3 条 relay，6849 ms 应用 answer，6905 ms 呈现 160×96，随后有 24 个视频包和 24 个解码帧，测试退出 0。只认实际远端的 160×96 帧，启动占位不计入。另一次无注入延迟的候选回环对照在 389 ms 呈现。四次延迟运行的逐项输出见[原始测量](STAGE-LATE-ICE-20261209.json)。仅保存类型、计数和耗时。

## 公网验收

此次从指定电脑对公网入口做了严格 TLS 校验的 HEAD。证书名称与 IP 不匹配，客户端在取得 HTTP 状态前停止。此前约 1.1 秒获应答、109 秒仍无画面的记录缺少同次候选对、视频 RTP 与目标元素呈现数据，现场原因仍待确认。12 月 7 日的公网映射记录和 #28 的并发取消回归均为其他样本。

由部署方在获准的空闲测试窗口，用外网浏览器从原 IP 的 `/kunyu/index.html` 正常认证进入舞台，使用该入口获准的可信证书环境。只点一次开始连接，并将同一次连接的 `/kunyu/offer` HTTP 状态及应答时间、选中对类型、入站视频包与解码帧增长、当前可见视频元素首次 rVFC 的时间和尺寸合并记录。随后确认画面继续更新。使用测试节目，保留正常认证和 TLS 校验。证书校验或 HTTP 路径失败就记录该层，成功再核对媒体。无需导出完整 SDP、候选地址或凭据。
