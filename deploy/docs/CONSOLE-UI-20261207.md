# 编导台 UI 重设计 v2（2026-12-07）

> 后续方向（2026-12-07 用户选定）：**S1 深空控制台** 是下一版真实 `/console.html` 的视觉/动效基线，见 `CONSOLE-VISUAL-DIRECTION-20261207.md`。本文件仍记录现网 v2；S1 尚未合并真实 API。

> 本版替代同日 v1。v1 证据保留在 `tests/baseline/gates/CONSOLE-UI-20261207/`，用于对照。
> 范围：`web/console.html`、`web/assets/console.css`、`web/assets/console.js`。API/命令契约不变。

## 1. 为什么 v1 不是“最好”

从产品经理和前端两个角度复盘，v1 有六个真问题：

1. **语义色冲突**：预览选中、普通按钮 hover、PGM、TAKE、PANIC、品牌全部用红。红同时表示“节目/可点/危险”，现场无法一眼判断。
2. **监视器仍是“两张网页卡片”**：浅色下白卡片包黑画面，缺一块真正的播出监视墙；深色下两张卡与页面背景又混在一起。
3. **装饰性英文和 9px 小字过多**：CONTROL AUTHORITY / TRANSITION / PROGRAM / PREVIEW / 01–04 编号对中文编导没有操作价值，却抢走了标题的层级。
4. **会议状态藏进 tab**：导演最需要常驻看到的“会议是否在跑、当前议程、剩余时间”，被埋在“现场信息”的第四个标签里。
5. **危险操作与主操作同权重**：PANIC 和 TAKE 一样亮，紧急遮断没有“被隔离的硬件急停”感。
6. **状态架构靠 CSS `:has()`**：`ON AIR`、`REC`、PGM 发光都靠跨节点选择器推导，兼容性和可维护性差；面板毛玻璃过多，低配编导机有绘制开销。

v2 不是继续加装饰，而是重做信息层级和状态语义。

## 2. v2 设计

### 2.1 红/中性/绿/琥珀的职责

| 颜色 | 含义 | 使用位置 |
| --- | --- | --- |
| 品牌红 `#E11D2E` | 节目、主操作、危险 | PGM tally、ON AIR、TAKE、接管/发送、PANIC、品牌线 |
| 中性 `--kt-text-2` | 预览与普通交互 | PVW tally、PVW 选中框/徽标、普通按钮 hover、cut bar armed |
| 绿 `--kt-success` | 健康/在线/已应用 | 舞台在线、预检 GO、已确认、本机控制、录制外的正常状态 |
| 琥珀 `--kt-warning` | 待确认/警告 | 舞台离线、草稿未应用、收尾中、切播等待 |

- **PVW 不再用红**：选中场景是中性色描边 + `PVW` 中性徽标；只有 `PGM` 徽标和节目边框是红。
- **普通按钮 hover 不再变红**：只有主操作、TAKE、PANIC 使用红色。
- **PANIC 隔离**：安全面板恢复中性底，仅顶部 2px 红线和按钮本身保留危险语义，不再整块红。

### 2.2 常暗 multiviewer

- `.buses` 变成一块 `monitor-wall`：深色机箱、内嵌 PGM/PVW 两个监视框；深/浅色页面下都保持暗色，符合舞台页“视频永远是暗的”原则。
- PGM 红 tally 常亮（总线身份），只有 `body[data-on-air="true"]` 时才出现 `ON AIR` 呼吸点、红框光和 tally 呼吸；PVW 使用中性虚线 `PREVIEW`。
- 去掉 v1 的安全框/四角刻线（与真实舞台安全区叠加后过密），保留暗角、`ON AIR/PREVIEW`、`REC` 三层信息。
- 场景卡片、问题卡、嘉宾名牌仍在 `data-scene` 下切换；它们属于节目内容，不跟页面主题走。

### 2.3 常驻运行条

控制条现在是三段式：

```
播控权限（状态/续约提示） | 节目 · 待播 · 会议 [· 当前议程 · 剩余] | 编导身份/接管/交还
```

- `节目`/`待播` 直接显示当前 applied program 与 preview（草稿会标“草稿 · …”）。
- `会议` 显示 未运行/讨论中/收尾中；会议运行时展开“当前议程/剩余”，空闲时自动收起，避免一排“—”。
- 这套状态由 `renderVisualState` 写入 `body[data-*]`，CSS 不依赖 `:has()`。
- 活动区的“会议”tab 仍保留详情和“打开会议主持”，用于深度查看。

### 2.4 排版与可访问性

- 删除 CONTROL AUTHORITY、TRANSITION、PROGRAM/PREVIEW、01–04 编号、WORKSPACE 等装饰性英文；保留 PGM/PVW/ON AIR/PREVIEW/TAKE/REC 这些播出行业词。
- 面板标题 14px、状态值 13px、场景名 13px、按钮 13px；关键状态不再用 9px 字。
- 每个面板标题左侧 2px 红色标尺，替代英文编号的结构提示。
- 场景 `PVW`/`PGM` 徽标移除 `aria-hidden` 并加中文 `aria-label`；舞台/会议状态加 `aria-live="polite"`；`setText` 对旧缓存页面缺 id 做空值保护。
- `prefers-reduced-motion` 覆盖所有入场、呼吸、扫光、TAKE 闪光。

### 2.5 动效

| 动效 | 触发 |
| --- | --- |
| 顶栏下滑、面板递进入场 | 首屏 |
| 舞台在线点呼吸、PGM tally 呼吸 | 舞台在线/on air |
| ON AIR 徽标入场 + 点脉冲 | `data-on-air` false→true |
| TAKE 扫光 + 灯珠脉冲 | TAKE 可用 |
| **TAKE 应用闪光** | 舞台回传 `applied_revision` 后 0.62s 一次 |
| 场景悬停上浮、PVW 选中左条 | 场景选择 |
| TOAST 上浮、对话框缩放、危险录入波纹 | 交互 |
| 录制 `REC` 淡入 | `data-recording=true` |

### 2.6 响应式

- 1920/1440/1280：控制条单行；节目/待播/会议在中间均布。
- 1120 以下隐藏“待播/议程”，保留节目+会议；760 以下控制条换行；560 以下改为纵向三行（权限 → 运行状态 → 操作），顶栏四个状态件同排。
- 860 以下 PGM/PVW 单列、操作区单列；390 实测无横向溢出。

## 3. 实现位置

| 文件 | 变更 |
| --- | --- |
| `web/console.html` | 常暗 multiviewer、运行条、去掉装饰标签/编号、徽标 aria、CSS/JS `?v=20261207-ui2` |
| `web/assets/console.css` | v2 全量重写；语义色、常暗墙、去毛玻璃面板、字号、响应式、动效 |
| `web/assets/console.js` | `renderVisualState`、运行条节目/待播、会议 chips、TAKE 闪光、`setText` 空值保护、编导名去重 |

`body` 状态字段（由 JS 维护）：

| attribute | 值 |
| --- | --- |
| `data-stage` | `online / offline` |
| `data-on-air` | `true / false` |
| `data-recording` | `true / false` |
| `data-control` | `own / other / readonly` |
| `data-transition` | `idle / draft / armed`（`armed` 仅在可写+舞台在线+预览可切时） |
| `data-meeting` | `running / idle` |

## 4. 验证

### 4.1 单测与门禁

- `venv/bin/python -m unittest tests.test_control_routes tests.test_show_routes tests.test_show_state`：**59 tests OK**。
- `venv/bin/python tests/tools/show_control_gate.py --id CONSOLE-UI-V2-20261207`：**26 PASS / 3 SKIP / 0 FAIL**（`PASS_WITH_SKIPS`）。
  - console 相关全 PASS：静态契约、舞台在线显示、PGM/PVW take/rollback DOM、frame 图像更新、页面无 pageerror、命令 ack/effect 延迟。
  - 3 SKIP 仍为固定项：真实音视频设备、90 分钟彩排、TTS/render 硬件延迟。
- 证据：`tests/baseline/gates/CONSOLE-UI-V2-20261207.GATE.md` / `.json`。

### 4.2 浏览器矩阵

`tests/baseline/gates/CONSOLE-UI-V2-20261207/ui-browser.json`（10 个页面组合）：

- 深/浅色 × 1920/1440/1280/1024/390：**全部 `舞台在线`、`ON AIR` 出现、frame 可见、`overflowX=false`、`page_errors=[]`**。
- 可写交互：`本机控制中`、`take_enabled=true`、运行条 `节目=数字人直播 / 待播=应急提示 / 会议=未运行`、`data-control=own`、`data-transition=armed`；场景草稿、还原、预检/命令记录 tab、设置内主题切换、交还控制全部通过。
- 截图：`01-dark-writable-1920.jpg` 至 `06-dark-stage-1920.jpg`；sha256：`sha256.txt`。

### 4.3 说明

- 本次只改 UI/状态显示，未触碰 `host/`、`tts/`、`avatars/`、`server/host_routes.py`、`config.yaml` 或 TTS/render/ASR 链路，§8 的 E2E-A/B 不触发。
- 真实麦克风/系统音频、90 分钟压力仍按原门禁在演练环境执行；这是本次无法替代的验证。
- 等待舞台连接时打开页面会看到 PGM `STANDBY`/“等待舞台回传”，这是现场连接状态，不是 UI 故障。

## 5. 部署与回滚

现网 `https://192.168.41.150:8010/console.html` 已生效（静态文件，无需重启 `kunyu-app`）。
CSS/JS 使用 `?v=20261207-ui2` 破缓存；`setText` 对旧缓存缺 id 安全。

上线前备份：

- v1：`/root/kunyu-backups/console-ui-v1-20261207-132013/`
- 原始版：`/root/kunyu-backups/console-ui-pre-20261207-122736/`

回滚到 v1：

```bash
BK=/root/kunyu-backups/console-ui-v1-20261207-132013
cp -p "$BK/console.html" /root/kunyu-app/web/console.html
cp -p "$BK/console.css"  /root/kunyu-app/web/assets/console.css
cp -p "$BK/console.js"   /root/kunyu-app/web/assets/console.js
curl -k -fsS https://127.0.0.1:8010/console.html >/dev/null && echo ROLLBACK_OK
```

> 150 工作树仍有其他未提交的 ASR/播放/index WIP；下次从 Windows 主仓执行 `sync-150.sh` 会覆盖 console 文件。合入主仓后再同步。

## 6. 还不能称为“最好”

这是一版可以拿证据 defend 的 v2，不是终点：

- 缺**真实编导**的 90 分钟彩排和多人抢话/真实音视频验证；门禁只能证明控制面与页面无异常，不能证明“专业手感”。
- 缺**多导演/多席位**、rundown/议程编辑、快捷键自定义、错误趋势等更深的播出产品能力。
- 视觉上仍有取舍：常暗监视墙在浅色页面里很“重”，这是有意为之；如果现场反馈刺眼，应做的是“降低墙亮度/切换柔和模式”，而不是把监视器改回白卡片。
- 下一步应找 1–2 位真实编导做任务测试（找 TAKE、找 PANIC、找当前议程、断网恢复），用操作时间/误触率决定第三版，而不是继续凭截图判断。
