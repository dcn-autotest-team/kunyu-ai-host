# 编导台视觉方向（用户选定 · 2026-12-07）

> 这是用户的明确偏好记录，不是临时状态。后续任何编导台 UI 迭代先读本文件。

## 1. 已选定

- **S1 深空控制台** 是用户明确选择的方向；**2026-12-08 已合并到真实 `/console.html`**。
- S2 硬体切换台、S3 光幕演播厅**未选**，保留为备选参考，不作为默认。
- 用户原话：**“这是我喜欢的风格，我选择 S1。”**

## 2. 风格关键词

- **科技演播室**，不是通用卡片仪表盘；上一版 v2 的卡片式编导台不是目标，**不要回退**。
- 常暗监视墙 + 信号源机架 + 监视器 HUD + 切播台 + 运行单/RUNDOWN + 事件日志/EVENT LOG + 帧跟踪/FRAME TRACE + 命令行。
- 单编导、小团队、会议现场；不照搬 30 路 switcher、M/E、T-bar、复杂 transition。
- 视觉参考：`volcengine/OpenViking` 的 Console UI 结构/动效（纵向 source 列表、terminal log、command line、conic 扫描环、200ms/4px 轻过渡）；**不复制** Arco 蓝紫配色、毛玻璃通知、12/20px 大圆角、重依赖。
- **主题/配色不能变**：KUTAI 红 `#E11D2E` + 黑/白/灰；红只表示 PGM/主操作/危险；PVW 与普通交互走中性色；绿=健康，琥珀=警告。

## 3. 当前文件与证据

- Demo：`web/studio-demo.html`、`web/assets/studio-demo.css`、`web/assets/js/studio-demo.js`。
- S1/S2/S3 截图与 sha256：`tests/baseline/gates/CONSOLE-S1-20261207/`（S1 深色/浅色 1920、1024、390；S2/S3 对照）。
- 真实落地/优化后的截图与 sha256：`tests/baseline/gates/CONSOLE-S1-UX-20261208/`；门禁 `CONSOLE-S1-UX-20261208`（字体可读性与操作流 pass）。
- 真实编导调研：`deploy/docs/research/DIRECTOR-WORKFLOW-20261207.md`（29 个来源；P0/P1 已部分进 Demo：FTB、PANIC 按住、黑场移出 tile、RUNDOWN、EVENT LOG）。
- OpenViking 动效调研：`deploy/docs/research/OPENVIKING-MOTION-20261207.md`（commit `3342ff57e2c4ad7dfb7a003788b0a265236c4081`）。

## 4. 落地真实 `/console.html` 的约束

1. **不能改主题/配色**；只能引入 S1 的布局、组件和动效。
2. 必须保留 Show Control API/命令/租约/审计/DOM 契约；保留现有 `console.js` 的预览草稿、TAKE、PANIC、租约、语音/播报、字幕、预检、会议等行为。
3. 先做 staging 页面或独立文件，验证后再替换 `/console.html`；替换前备份现网 v2。
4. 跑 `tests/test_control_routes`、`tests/test_show_routes`、`tests/test_show_state` 和 `tests/tools/show_control_gate.py`；有 FAIL 不得上线。
5. 合并导演调研 P0：PGM 真实输出、live/stale/unknown + 帧龄、AI 播报先预览再上屏；P1：下一项/rundown、DSK、per-scene 音频/字幕策略、undo。
6. S1 的 `FTB` 独立于场景；`PANIC` 按住 400ms（无 modal）；黑场不再作为 source tile。
7. 交接记录更新到 `AGENTS.md` 与 `deploy/docs/CONSOLE-VISUAL-DIRECTION-20261207.md`。

## 5. 不要做

- 不要回退到 v2 白卡片/彩色 PGM/PVW 卡片；不要把 S1 改成 Arco/蓝紫/青绿/毛玻璃皮肤。
- 不要把 S2/S3 作为默认；不要在未选定前混入 S2 的金属皮肤或 S3 的大圆角。
- 不要为了动效引入 React/Arco/Base UI/i18next 等依赖；原页面保持原生 HTML/CSS/JS。
- 不要把 S1 的 mock 数据当成真实 stage 状态；落地时必须接 `/api/show/state`、`/api/show/frame`、`/api/show/command`。
