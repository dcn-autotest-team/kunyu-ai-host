# 播控修复与深入测试报告（2026-12-07）

> 工作树：`/tmp/kunyu-playback-fix-20261206`，分支 `fix/playback-monitor-backend-20261206`（基于 `ccc49b4`）。
> 现网 150 只读核对；破坏性测试全在隔离实例（8019/8020/18052/18057/18058/18059/18060），已停止的实例见各节。
> 未重启现网 8010/8002/18800/18830/18010，未在现网执行有效播控写命令。

## 1. 已修复问题

### D1 监看同步（真实 UI 缺陷）

- 根因：首/末监听者变化只推 state、不 bump 节目 revision；`show-agent.applyState()` 对同 revision 直接丢弃整份 state，导致 `stage.monitor_active` 不生效；最后监看连接发送失败也没有立刻关 tap。
- 修复：
  - `server/show_state.py`：新增独立 `monitor_seq`，只在监听 active 变化时 +1；`snapshot.stage` 暴露 `monitor_active` + `monitor_seq`，不改变节目 revision。
  - `server/show_routes.py`：`add_monitor/remove_monitor/broadcast_audio` 统一走 `_reconcile_monitors()`；关闭/发送失败的最后一个订阅立即将 active 置 false；monitor 路由注册放进 try/finally。
  - `web/assets/js/show-agent.js`：按 `monitor_seq` 独立应用监听开关；同 revision/旧 revision 的新 seq 仍生效；服务端重启后的新 hello 重新基线 seq；关闭/开启不会依赖节目 revision。
  - `deploy/docs/SHOW-CONTROL-CONTRACT-20261206.md`：补充 `monitor_seq` 契约；show-agent 版本 1.0.1。
- 验证：`PLAYBACK-DEEP-MONITOR-RESTART-20261207` **18/18 PASS**；真实 `index.html` + 两个 `console.html`、真实 tone WebAudio tap、真实 PCM；含“关闭一人另一人继续、舞台重连、最后一人停止上行、快速开关、服务端重启重新基线、重启后监听自动恢复”。

### D2 SenseVoice 18800 输入校验（源码）

- `deploy/docker/asr/server.py` 新增 `_load_audio`，`/asr` 与 `/asr/chunked` 对空文件/不可解码/空样本统一 400；chunk_sec 非正/非有限 400。
- 隔离真实模型实例 18060 实测：空文件 400、坏音频 400、合法 WAV 200、错误后再次合法 200；`/asr/chunked` 同样 400/200。运行中的 18800 仍是旧副本，源码修复需按部署步骤替换 `/root/asr-service/server.py` 后重启。

### D3 MuseTalk 18830 输入校验（源码）

- `deploy/docker/render/musetalk_api.py`：`InputError` 分类空/坏/过短/offset 过短；`TemporaryDirectory` 清理；补 API 2 `start_frame`/`audio_offset_ms` 连续性参数。
- `deploy/docker/render/musetalk_server.py`：先读 body 再校验参数；非法 header 400；`InputError` → 400；API 2 `/health`/响应头；内部错误仍 500。
- `render_api_validation.py` 7/7 PASS（真实 ffmpeg/WAV/临时目录；模型 render 用桩），包括 offset 25/40、过短和错误后正常。运行中的 18830 是 `/root/musetalk-poc` 旧副本，源码修复尚未替换。

### D4 备用 TTS 18802（源码）

- 新增 tracked `deploy/tts/melo/tts_srv.py`（运行时副本纳入仓库）+ `start.sh`/README。
- `validate_request`: 空白/仅标点文本 400；非有限/非正 speed 400；合法文本保持 44.1k audio/wav。
- 单测 7/7 PASS。运行中的 18802 仍从 `/root/longrun/tts_srv.py` 启动，需按 README 替换后重启。

## 2. 回归与深入测试结果

| 套件/命令 | 结果 | 证据 |
|---|---|---|
| 相关单测（show state/routes/control/gate/backend） | **110 PASS / 0 FAIL** | `/tmp/kunyu-fix-units4.log` |
| Show Control 门禁（修复后完整浏览器） | 26 PASS / 3 SKIP / 0 FAIL | `PLAYBACK-GATE-FINAL-20261207.GATE.md` |
| 状态机极限（隔离 18052） | **205 PASS / 0 FAIL** | `PLAYBACK-STATE-FIX-20261206.GATE.md` |
| 真实舞台双编导监看（含服务端重启） | **18 PASS / 0 FAIL** | `PLAYBACK-DEEP-MONITOR-RESTART-20261207.GATE.md` |
| 修复后全量 UI 回归 | **95 PASS / 1 SKIP / 0 FAIL** | `PLAYBACK-UI-FIX-20261207.GATE.md` |
| 90 分钟合成媒体长稳 | **10 PASS / 0 FAIL** | `PLAYBACK-DEEP-SOAK-90-20261207.GATE.md` |
| 后端源码输入校验（ASR 真模型 / render API / 18802） | ASR 400+200；render 7/7；TTS 7/7 | 本报告 + `render_api_validation.py` |
| m01 固定文案 5 次 | 5 PASS / 2 WARN；最差 10.14% | `PLAYBACK-DEEP-TTS-20261207.GATE.md` |
| E2E-A（隔离 8019） | **PASS**：1665 帧、opening 0.249s、缓存 p50 0.148s | `PLAYBACK-FIX-E2E-A-20261207.GATE.md` |
| E2E-B（隔离 8020，私有 miss 缓存） | **PASS**：8 hit/1 miss、opening 0.242s、live miss 2.104s | `PLAYBACK-FIX-E2E-B-20261207.GATE.md` |
| 组件门禁（ASR/TTS/LLM/render） | PASS（TTS duration 11.59% WARN） | `PLAYBACK-FIX-COMPONENTS-20261207.GATE.md` |
| dry-run + unit-only | PASS（unit-only 含新增后端校验） | `PLAYBACK-FIX-UNIT3-20261207.GATE.md` / dry-run 日志 |

### m01 时长复测

- 固定 m01 / Base / IC12 / 1.92s，5 次/句：
  - opening 10.480s vs baseline 9.760s：+7.38%，CV 5.36%
  - answer 5.440s vs 5.760s：−5.56%，CV 2.35%
  - advance 4.960s vs 5.520s：−10.14%，CV 4.41%
  - time_check 2.640s vs 2.880s：−8.33%，CV 6.82%
  - closing 5.680s vs 5.760s：−1.39%，CV 3.38%
- 最差 10.14%（WARN），未超 15%；尾部静音中位 0.02–0.06s，CER 3.57%–11.43%。
- 与历史失败轮（advance 17.4%、opening 14.8%）对照，本轮未复现 FAIL，但 advance 仍在 −10% 附近，属音色时长抖动/接近阈值；15% 门限未改。未找到固定代码路径导致偏差。
- 额外测试 TTS `seed`（None/42/1234，各 5 次 advance）：CV 5.7%/7.7%/5.4%，未稳定时长；因此没有用 seed 掩盖抖动，生产播报行为未改。建议后续增加重复次数或单独评估基线，而不是改松门限。

## 3. 90 分钟长稳（PASS）

- 实际 **90.0 分钟**，90 个分钟采样；真实 `index.html` tone + 真实 `console.html` 监看，无 NPU。
- 监听有效率 **2677/2677（100%）**；舞台在线率 **100%**；每分钟均有 PCM 上行（0/89 零分钟）。
- 应用 RSS **42.5 → 56.4MB**（+13.9MB，远低于 200MB 界）；无页面 JS 异常。
- 周期动作：每 10 分钟播控命令（revision 0→24）、每 15 分钟监看关/开（seq 1→12）、每 20 分钟舞台页重连；均保持 PCM/在线。
- 最后监看关闭：server active=false / 舞台 tap=false / seq 12；PCM 计数 **264045 → 264045**（不再上行）。
- 证据：`PLAYBACK-DEEP-SOAK-90-20261207.{GATE.md,json}`（JSON 含 90 条采样）。

## 4. 未闭环 / 部署边界

- 源码修复与运行中服务是两件事：ASR 18800、render 18830、备用 TTS 18802 仍运行旧副本。替换/重启属于后端部署变更，本轮未执行；需按各 README/runbook 逐个窗口操作并复测健康。
  - ASR：把 `deploy/docker/asr/server.py` 覆盖 `/root/asr-service/server.py`；按 RUNBOOK §“ASR 18800（host 进程）”重启并验证 `/healthz` + 非法/合法样例。
  - render：把 `deploy/docker/render/{musetalk_server.py,musetalk_api.py}` 覆盖 `/root/musetalk-poc/` 对应文件；`systemctl restart musetalk-render`，验证 `/health` 的 api=2 与 400/200。
  - 18802：把 `deploy/tts/melo/tts_srv.py` 覆盖 `/root/longrun/tts_srv.py`；按 `start_cpu_fallback.sh`/README 重启 18802，验证空文本 400、合法 200。
- 现网 8010/show-agent 未重启，修复已复制到主工作区但尚未提交/同步/重启；且主工作区还有另一位 agent 未提交的 `host/runner.py`、hybrid ASR 等改动，**不能直接重启 8010**，否则会把这些改动一起上线。需要先确认/提交/走门禁，再单独安排窗口。
- 90 分钟为合成 tone + 真实舞台/编导监看，不含真实 TTS/render/NPU 连续负载；真实媒体长稳需独立后端。
- 仍未覆盖：真实摄像头/麦克风/系统音频、真实 90 分钟会议（使用真人议程/TTS/render）。
- TTS duration 门禁仍有间歇超限风险；建议增加重复次数或单独评估基线，不得改松阈值。
