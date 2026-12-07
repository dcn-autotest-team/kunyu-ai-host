# 编导台播控重设计（2026-12-07）

## 1. 问题

旧 `/console.html` 把编辑权、预览、播报和播控混在一个长侧栏里：

- 接管要先填编导名、再点获取；控制权被别人占用时没有“换班”路径，只能等租约释放。
- 设置入口分散，主题、令牌、身份混在页面顶部和租约区。
- PGM（观众看到的节目）和 PVW（待播预览）没有明确分工；“应用到预览”和“TAKE”易被误操作，草稿可能直接被当成节目切换。
- 画面、录制、大屏、字幕、声音、安全操作都是一墙同级按钮，没有按现场操作频率和风险分级。
- 控制权丢失后旧草稿仍留在页面，容易误以为还能操作。

## 2. 设计目标

1. **接管成本最低**：空闲时一次点击接管；有人控制时才弹出“交接”确认。
2. **切播语义不可混淆**：PGM 只显示舞台已应用的节目；PVW 只显示已确认的待播场景；草稿不能被 TAKE 直接带上屏。
3. **现场操作分层**：高频的 TAKE、回切、静音、字幕、大屏放在主控区；维护动作收进“维护与录像”；PANIC/RECOVER 独立且必须确认。
4. **身份、令牌、主题归入一个设置入口**，默认编导名自动生成并持久化，不再要求首次填写。
5. **控制权可交接且防误切**：接管确认绑定当时的租约 ID；确认期间控制人变化，接管会被拒绝并提示重新确认。

## 3. 信息架构

```
顶栏：品牌 | 舞台在线 | 预检 GO/NO-GO | 时钟 | 打开舞台 | 设置
控制权条：只读监看/本机控制中/其他编导控制中 | 编导名 | 接管播控/交还控制
主控区：
  PGM 节目输出（舞台已应用）  PVW 待播预览（已确认/草稿）
  场景选择（6 个预置场景 + 按场景显示字段 + 编辑文案）
  节目切换（回切画面 / TAKE，Shift+Enter）
  现场信息（字幕 / 预检 / 命令记录 / 会议）
右侧：
  现场控制（画面、声音、字幕、大屏、录制；维护与录像折叠）
  安全控制（紧急遮断 / 恢复直播，均二次确认）
  数字人播报（文本、语音输入、快捷话术、驱动音频）
设置对话框：编导名称、控制令牌、工作台主题、快捷键、相关页面
```

### 3.1 控制权

- 页面首次打开自动生成 `编导-XXXX` 并写入 `localStorage`；无需先填名字。
- 无有效租约时按钮为「接管播控」，**一次点击直接 `lease_acquire`**，不弹确认。
- 其他编导持有时按钮为「接管…」，弹出确认，确认文本包含当前控制人：
  - 点击确认后使用 `lease_takeover`，携带确认时看到的 `expected_lease_id`。
  - 后端只在该 ID 仍是当前有效租约时签发新租约；否则返回 `409 lease_changed`，页面提示“控制权刚刚变化，请重新确认”。
  - 接管不影响 program/revision，只更换租约。
- 控制中每 8 秒自动 `lease_renew`（TTL 45 秒）；页面卸载时尽力 `lease_release`。
- 交还控制需确认；有待播草稿时先提示应用或还原，避免把未确认内容丢给下一位编导。
- 控制权失效/被接管后：
  - 页面立即变为只读，所有写按钮禁用；
  - 收起编辑区并丢弃本机草稿，重新同步服务器 preview，避免只读页展示过期草稿。
- 控制令牌仍可通过 URL `?token=` 传入，页面读取后立即从 URL 移除并写入 `localStorage`；无令牌或令牌失效时接管按钮变为「填写令牌」并打开设置。

### 3.2 PGM / PVW / TAKE

- **PGM** 取 `state.stage.applied_revision >= state.revision` 的节目；舞台尚未应用时显示「等待舞台确认」，不提前把新节目显示成已上屏。
- **PVW** 显示本机当前草稿（有未应用修改时标「草稿 · 待确认」）或服务器已确认 preview（标「已确认」）。
- 场景按钮有 6 个固定场景：数字人直播、品牌待机、观众问题卡、嘉宾名牌、应急提示、黑场。当前节目场景带红点，当前预览场景高亮。
- 选中场景后只有该场景需要的字段出现（标题/正文/问题/提问人/姓名/头衔/备注）；「编辑文案」可重新展开已确认场景，并保留原文案。
- **草稿与节目严格分离**：
  - 未应用草稿时 TAKE 禁用，状态提示「草稿未应用」；
  - 点击「应用到预览」后才可 TAKE；
  - TAKE 发送 `take` 命令，后端取已确认 preview；不自动提交草稿；
  - TAKE 也支持 `Shift+Enter`（焦点在输入框/对话框时不触发）。
- TAKE/PANIC/RECOVER 是状态推送，命令返回后先显示「已下发，等待舞台应用」；收到 `stage.applied_revision` 后才显示「舞台已应用 · 确认完成」。
- 回切使用服务端 `program.prev` 栈；没有历史时禁用。
- 预览与节目相同或预览草稿未应用时 TAKE 禁用，避免空切。

### 3.3 现场控制与安全

- 右侧按信号链排列：数字人画面、现场声音、现场字幕、舞台大屏、录制。每项一个状态灯 + 一个动作按钮。
- 「维护与录像」折叠重连画面、清空字幕、下载录像，降低误触。
- 安全控制独立面板：
  - 「紧急遮断」二次确认，执行 `panic`（安全待机、静音、隐藏字幕）；
  - 已处于安全画面时 PANIC 禁用，只保留「恢复直播」；
  - 「恢复直播」二次确认，执行 `recover`（数字人直播、恢复声音、字幕；`mode=off` 恢复为 `all`，保留 `host_only`）。
- 所有确认对话框都保存打开时的 `{lease_id, actor}`；确认期间控制权变化则取消执行并提示。

### 3.4 设置

- 顶栏唯一「设置」按钮打开对话框：
  - 编导名称（持有租约时锁定，交还后修改）；
  - 控制令牌（留空继续使用本机保存值，可勾选清除）；
  - 工作台主题（深/浅色，复用 `theme.js`/`theme.css`）；
  - 切播快捷键、运行监控、使用文档。
- 主题切换不再占用顶栏日常操作区域，且选择跨页面持久化。

## 4. 实现位置

| 文件 | 内容 |
| --- | --- |
| `web/console.html` | 新页面结构：控制权条、PGM/PVW、场景选择、切播条、现场信息、右侧操作、设置/确认对话框 |
| `web/assets/console.css` | 页面专属深/浅色 token、广播台密度、16:9 监看、响应式断点 |
| `web/assets/console.js` | 状态轮询、预览草稿、接管/续约/交接、命令串行、舞台确认、音频监听、语音输入、设置 |
| `server/show_state.py` | `lease_takeover`、`recover` 字幕模式修复 |
| `tests/test_show_state.py` | 交接、过期确认、旧租约失效、recover 字幕模式 |
| `tests/test_control_routes.py` | 控制台静态契约（含独立 JS/CSS） |
| `tests/tools/show_control_gate.py` | 控制台检查同时读取 `console.html` + `console.js` |
| `deploy/docs/SHOW-CONTROL-CONTRACT-20261206.md` | 后端命令契约增补 |

## 5. 验证

隔离环境（不启动生产 8010/18830、不建立 WebRTC、不写生产目录）：

- `tests/tools/show_control_gate.py --id CONSOLE-REDESIGN-20261207`：**26 PASS / 3 SKIP / 0 FAIL**；SKIP 仅真实音视频、90 分钟彩排、TTS/渲染硬件延迟（与原有控制面门禁一致）。
- 隔离浏览器验收（本地 fake stage + 变化 JPEG + PCM fixture）：
  - 空闲一键接管、占用时二次确认、确认期间控制人变化被拒绝；
  - 草稿不会自动上屏；应用后才可 TAKE；PGM 等到舞台应用才确认；
  - 编辑当前场景保留文案；控制权丢失后旧草稿被清掉；
  - PANIC 进入安全画面、RECOVER 恢复直播、交还控制回到只读；
  - 1440×900、1920×1080、1024×768、390×844 无横向溢出；1920×1080 主控区不滚动；
  - 浏览器 `pageerror` 为空。
- 单测：`tests/test_show_state.py`、`tests/test_show_routes.py`、`tests/test_show_control_gate.py`、`tests/test_control_routes.py` 均通过；10k 随机命令不变量通过。

## 6. 运行注意

- 本次只改代码与测试，不自动同步 150；发布仍走 `scripts/sync-150.sh`。
- 150 的 `config.yaml`/`.env`/`data/`/`meeting_host/` 未被覆盖；`lease_takeover` 只改内存内租约，不写 state 文件。
- 真实舞台上线后，PGM 的「等待舞台确认」可能短时出现；这是按 `applied_revision` 设计的真实状态，不应改成收到推送就宣称已切播。
- 真实麦克风/系统音频、90 分钟压力仍按原控制面门禁在演练环境验证。

## 7. 2026-12-07 现网部署记录

- **部署方式**：先在 `/root/kunyu-deploy-staging-20261207` 复制 150 当前工作树，合并 150 已有的 `stage.monitor_seq` 修复与本次 `lease_takeover`，跑完整测试后再按文件覆盖到 `/root/kunyu-app`。没有使用 `sync-150.sh`：150 工作树包含大量未提交的 ASR/播放修复，而脚本只会同步 git HEAD，直接同步会回退这些现网改动。
- **上线前备份**：`/root/kunyu-backups/console-redesign-pre-20261207-113559`（含 `files.tar.gz` 与原始 SHA256）。
- **改动文件**：`web/console.html`、`web/assets/console.{css,js}`、`server/show_state.py`、`tests/test_show_state.py`、`tests/test_control_routes.py`、`tests/tools/show_control_gate.py`、三个 Show Control/设计文档。`config.yaml`、`.env`、`certs/`、`data/`、`meeting_host/` 未动。
- **staging 测试**：合并后 `test_show_state` 27 项、`test_show_routes` 21 项、`test_control_routes` 11 项、gate helper 47 项全通过；隔离 Show Control gate **26 PASS / 0 FAIL / 3 SKIP**；浏览器交互 **36/36 PASS，0 pageerror**。
- **现网文件级门禁**：`tests/baseline/gates/CONSOLE-LIVE-FINAL-20261207.GATE.md`，**26 PASS / 0 FAIL / 3 SKIP**（`console.js`/`css` 的 sha256 已写入 gate JSON）。
- **重启与冒烟**：仅重启 `kunyu-app.service`，TTS/ASR/LLM/`musetalk-render` 未重启。服务 4 秒内恢复 `200`；舞台 WS 1 秒内重连；`host/status`、`show/state`、`admin/metrics`、`console.html`、`console.js`、`console.css` 均 `200`；现网控制台浏览器检查 8/8 PASS、无 pageerror、无有效租约、无会议。
- **待机帧修正**：上线检查发现数字人待机时渲染端不出新帧；已修正为“待机保留最后一帧，只有发言中且 >5 秒无新帧才显示停滞”，并已在现网 idle 场景复核。
- **VERSION** 未改，仍为 `v0.2.0`；本次是 150 现场集成构建。源码主仓合并后应补一次正式提交/发布记录，再走正常 `sync-150.sh` 流程。

### 回滚

```bash
BK=/root/kunyu-backups/console-redesign-pre-20261207-113559
tar -xzf "$BK/files.tar.gz" -C /root/kunyu-app
rm -f /root/kunyu-app/web/assets/console.css /root/kunyu-app/web/assets/console.js
systemctl restart kunyu-app
curl -k -fsS https://127.0.0.1:8010/api/host/status >/dev/null && echo ROLLBACK_OK
```

> 注意：下一次从旧源码执行 `sync-150.sh` 会覆盖本次现网集成改动；先确认主源码已合并 `CONSOLE-REDESIGN-20261207` 对应文件。

### 2026-12-07 部署后补充门禁

- `optimization_gate.py --dry-run --baseline tests/baseline/20261206_m01`：OK，baseline 自检 34 PASS / 0 FAIL。
- `optimization_gate.py --unit-only`：**PASS**，23 个 curated 模块全通过。
- `optimization_gate.py --components asr,tts,llm,render`：**PASS（0 FAIL）**
  - ASR 5/5 PASS，latency p50 0.0769s，CER 3.68%
  - TTS 5 PASS / 1 soft WARN：音频时长偏差 +8.3%，阈值 15%（WARN 不是 FAIL）；first_audio 1.107s、prebuffer 1.981s
  - LLM 11/11 PASS
  - Render 12/12 PASS
  - 证据：`tests/baseline/gates/CONSOLE-OPT-GATE-20261207.GATE.md`、`CONSOLE-OPT-UNIT-20261207.GATE.md`
- E2E-A/B 未在现网执行：门禁本身要求独占并会接管舞台，执行时现场仍有编导在使用（并非空闲维护窗口）；本次改动的编导台/`show_state` 不属于 §8 受管 TTS/render/ASR 链路，v0.2.0 的 E2E 基线保持有效。需要补跑时应在约定维护窗口执行 A/B 两道 E2E，不得在现网演出中使用。
