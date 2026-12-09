# 首帧验收工具独立门禁 · 2026-12-09 UTC

**PASS，仅限验收工具。** 在相同的回环 WebRTC 输入下，原版两种“没有呈现”的场景均错误退出 0；候选正确退出 1，正常呈现仍退出 0。候选 5 组浏览器对照、8 次连接，0 个非预期结果。未给生产播出或延迟性能放行。

- 基线：150 本地 Git HEAD `d467629e62bf67f94a2c04c66747d5a358a75320`。独立克隆 `/tmp/kunyu-first-frame-audit.Nqp3Z4IP/repo`，分支 `candidate/first-frame-audit`；无远端、无借用对象库。未查询正在运行的服务版本。
- 输入：`/tmp/kunyu-first-frame.8FuifC/first-frame-bench.patch`，SHA-256 `d8dd943d406529fc5a023d3bdc8a9dfaaa2bcaa6a241879fbbdfdf87121789a6`。干净基线完整 `git apply --index`；两个测试文件的 Git diff 与输入逐字节相同。基准脚本 blob：`03d426b3e320b61017cddf270c4fc45e306e70f6` → `43dc9f6a39d338edf4b76f6d8fbf535cb79afac4`。
- 判据：每次点击后，**目标 `#video` 的真实 `requestVideoFrameCallback`** 才是呈现证据。必须全部呈现且样本非空才应退出 0。独立核验按原始运行行、帧元数据、双端统计和进程退出码判断，不调用补丁的汇总函数。6 秒是本实验的等待窗口，不是产品延迟指标。

## 实测

“呈现/尝试”不是仅对成功样本计算的 `firstFrameMs.n`。负例退出 1 是正确拒绝，不是本门禁失败。逐次数据见[机读结果](FIRST-FRAME-BENCH-20261209.json)。

| 输入 | 原版：呈现/尝试；退出码 | 候选：呈现/尝试；退出码 | 独立证据 |
|---|---|---|---|
| 正常合成音视频 | 2/2；0 | 2/2；0 | 原版首帧 219.8、253.7 ms；候选 260.4、255.5 ms。候选两次 rVFC 均为 160×96，后续帧继续增长；两端均有视频 RTP。 |
| 保留视频轨、只发静音音频 RTP | 0/1；**0，误放行** | 0/1；**1** | 候选应答/视频轨约 144.8/147.5 ms；ICE、DTLS 已连接；发送端视频 0 包，浏览器采样音频 196 包，超时视频 RTP 列表为空。 |
| 发真实视频、解码但不交给目标元素 | 0/1；**0，误放行** | 0/1；**1** | 仅此故障对照将页面接轨处只读替换为 `MediaStreamTrackProcessor` 消费真实帧；不改基准或 rVFC。候选超时快照：视频 176 包、收到/解码各 176 帧，但元素 readyState=0、0×0、无呈现回调。 |
| 正常 → 不发视频 → 正常，同一页面 | — | 2/3；**1** | `missing_runs=[2]`；第 1、3 次分别 260.0、212.1 ms，后一次恢复不能掩盖中间缺帧。 |
| 信令通、无可用媒体路由 | — | 0/1；**1** | 不启用回环 ICE 启动开关；仍有 answer、track，但超时时连接/ICE/DTLS 均为 new、无选中候选对、无 RTP，未被误算成只缺视频。 |

- 新增单测 3/3；旧版仅加测试时缺少 `first_frame_outcome`（导入红）。**行为红灯**另由上表两个真实负例复现，不靠导入失败定性。`--runs 0` 退出 2，在创建输出目录前拒绝。
- 相邻回归：`tests.test_host_first_frame`、`tests.test_host_fast_connect`、`tests.test_host_webrtc_client` 共 8/8 通过；其中 Node 首帧回放的 8 个子例全过，不重复计数。正式各组基准 `errors=[]`，没有夹具看门狗超时或越界写请求。
- 超时快照在断开前取得。核对了字段白名单、候选对仅类型、RTP 仅数值；无 SDP、候选地址/端口或 ICE 凭据。空 RTP 列表不是“缺失统计折算为零”；发包数另由合成端测得。接收端周期采样与超时快照不在同一时刻。

## 隔离、原始证据与复核

每组使用新网络/PID/IPC 命名空间，只有 `lo`，无宿主网卡、veth、STUN/TURN 或外部网关。HTTP 只绑定私有 `127.0.0.1` 随机端口；正常媒体用 `127.0.0.2/32`，实验 default 路由也仅指向 lo。Chromium 通过仓库原有基准启动；外层启动器仅允许回环 ICE、关闭本实验的本地 IP mDNS 隐藏，保留其他 Playwright 参数。Python 3.10.12、Playwright 1.65.2、Chromium headless-shell 1255（159.0.8154.6）、aiortc 1.15.0。

主持页来自克隆。状态接口是本地替身；应答端为独立 aiortc，新生成 160×96 移动色块和静音音频，经实际 ICE/DTLS/SRTP 收发；不是模拟 SDP 成功或改写浏览器统计。除上表明示的“只解码”夹具外，不改主持页。宿主文件系统只读，独立 /tmp、/run、/dev 与可写实验目录。未启动应用、会议、录制、模型或渲染服务。

- 原始目录：`/tmp/kunyu-first-frame-audit.Nqp3Z4IP/evidence`。正式组以 `A-`（基线）、`B-`（候选）开头。每组有 `browser_runs.json`、`browser_summary.json`、`console.jsonl`、PNG、`bench.log`、双端 `fixture.json`；同名 `.exit`、`.namespace.log` 在上一级。`exit-contract.log` 为独立红绿判定。
- 证据包（含测试夹具、原始对照与逐文件 SHA-256）：`/tmp/kunyu-first-frame-audit.Nqp3Z4IP/first-frame-evidence.tar.gz`，SHA-256 `ec871a293e319385f1986c8eed17981d1d257c543fb8ddb4d86916b8cb4472d1`。
- 保留但不计分：最初在 `feca71f` 的 `base-*` 环境探测，含无法取得浏览器 ICE 候选的尝试，以及一次基准已得到首帧、夹具回收卡住被终止的尝试（143）。正式 A/B 已全部在新 HEAD 重做，先等基准退出并取证；发送夹具的回收另设 2 秒上限，未完成数保存在 `fixture.json.cleanup`，随一次性命名空间结束，不改基准退出码。

无需启动任何服务即可复核：

```sh
LAB=/tmp/kunyu-first-frame-audit.Nqp3Z4IP
(cd "$LAB" && sha256sum --quiet -c SHA256SUMS)
python3 -I "$LAB/harness/verify.py" "$LAB/evidence" --summary | \
  cmp - "$LAB/repo/tests/baseline/gates/FIRST-FRAME-BENCH-20261209.json"
```

在该实验目录用**新**标签复跑，例如 `bash "$LAB/harness/run-case.sh" localroute loopflags repeat-good av,av`（预期 0），同命令将标签、序列改为 `repeat-missing no-video`（预期 1）。不将基准指向宿主端口。

**边界：** 这是首帧测量/退出语义检验，不是首声、口型、画质、实际显示器可见性或生产可靠性检验。小样本时延不作性能比较。未跑全仓、共享组件、产品五道性能门或现场试播：本次只改独立测试工具，不改受管主持链路、正式基线或阈值。未推送、合并、同步、重启或部署；放弃此候选不需要生产回滚。
