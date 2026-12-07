# OpenViking 动效 / 过渡 / 可复用组件研究

> 研究日期：2026-12-07。只读研究：未修改 `/root/kunyu-app`，未在 clone 内执行 npm install / 构建 / 脚本。  
> Clone 位置：`/tmp/kunyu-research/openviking-repo`  
> 仓库：<https://github.com/volcengine/OpenViking>（`main`）  
> Commit：`3342ff57e2c4ad7dfb7a003788b0a265236c4081`（2026-12-07T20:00:42+08:00，`fix(api): 统一模型错误分类并跨任务边界保留上游状态码 (#8995)`）

---

## 0. 结论摘要

1. **OpenViking 的 Console UI 不是独立 React 应用，而是 `@openviking/react` 组件库**：`frontend/packages/react`，版本 `0.4.0`，宿主 React 18/19 + Arco Design `2.66.15`。所谓 Console 由 `modules/console`（命令台、任务通知、会话）+ `modules/file-browser`（文件树、预览、搜索）+ `components/*` 组合而成。
2. **它几乎不使用 Arco 的 motion token**。Arco 只提供组件结构与视觉基线（主题只在 `<body>` 上切 `arco-theme`），动效全部是手写 CSS：`transition` / `@keyframes` / `cubic-bezier`，且以 `transform`、`opacity` 为主。
3. **它的动效词汇非常克制**：交互过渡集中在 **100–300ms**，最常用 `160ms`（19 次）、`220ms`（11 次）、`150ms`（11 次）；最常用缓动是 `cubic-bezier(0.22, 1, 0.36, 1)`（12 次，快出慢收）。超过 300ms 的只有抽屉（300ms）、页面切换（260ms）、引导高亮（3s 循环）。
4. **最值得鲲语编导台借的不是“炫技”，而是三件事**：状态切换有连续锚点（tab 指示条、目录高亮、通知堆栈高度）、换内容不闪（双槽 + 宽限期）、以及“只在合成层动”的性能纪律（循环动画用 opacity / background-position，不用 box-shadow / width）。
5. **不建议把 OpenViking 的视觉语言搬来**：蓝紫 `#5252ff`、青绿 conic 高亮、毛玻璃通知、12/20px 大圆角、浮动插画，都会破坏神州鲲泰红白灰与现有 `--kt-*` / `--c-*` 体系。

---

## 1. 资源定位与事实核查

### 1.1 本机是否有 OpenViking 实例

检查结果：**没有本地 Console 实例/仓库配置**。

- `/root` 下只有与知识库接入相关的备份：`/root/kunyu-backups-20261205-openviking-evidence/`（`docs/OPENVIKING-INGEST-20261205.md`、`OPENVIKING-QWEN4-TTS-EVIDENCE-20261205.md`）。
- `~/.openviking/ovcli.conf` 不存在；环境变量无 `OPENVIKING_*`。
- `/root/kunyu-app/host/kb/openviking.py` 是知识库 adapter，不是 UI。
- 本机 clone 到的公开仓库即研究对象。

### 1.2 仓库与技术栈

| 项 | 值 | 证据 |
|---|---|---|
| 仓库/分支 | `volcengine/OpenViking` / `main` | `git remote -v`、`git branch` |
| Commit | `3342ff57e2c4ad7dfb7a003788b0a265236c4081` | `git show -s HEAD` |
| UI 包 | `frontend/packages/react`，`@openviking/react@0.4.0` | `frontend/packages/react/package.json:3` |
| UI 技术栈 | React 18/19（peer）+ TypeScript + Rslib + Arco Design `2.66.15` | `frontend/packages/react/package.json:179-183`；`frontend/package.json` devDependencies |
| Arco 的使用方式 | 宿主提供 Arco 样式；本仓库只借用结构/视觉规则；主题切换只写 `arco-theme` 属性 | `frontend/docs/arco-theme.tsx:6-15`；`frontend/AGENTS.md` 样式章节 |
| 组件/区块目录 | `frontend/packages/react/src/components/`、`modules/`、`shared/primitives/` | `frontend/README.md`、`frontend/AGENTS.md` |
| 文档站 | Rspress，`frontend/docs/docs/{zh,en}` | `frontend/README.md` |

> 注意：仓库里的 `web-studio/` 是另一个 Vite + Base UI 应用（`@base-ui/react`、CodeMirror），**不是**本题所说的 Arco Console UI；不要混淆。

### 1.3 为什么说“没有用 Arco motion token”

- 全量 grep `motion|Motion|duration|easing|bezier` 后，`frontend/packages/react/src` 中没有 Arco 的 `--motion-*` / `Duration` token 引用；只有业务上的 `durationMs` 字段。
- 动效只出现在 CSS：`transition`、`@keyframes`、`cubic-bezier`。
- `frontend/docs/arco-theme.tsx:6-15` 只做 `document.body.setAttribute('arco-theme','dark')`，不注入 Arco 主题变量。
- 因此可迁移的是**节奏、状态组织、性能取舍**，不是 Arco 的 token 名。

---

## 2. OpenViking 的动效词汇表（实测统计）

统计范围：`frontend/packages/react/src/**/*.css`。

### 2.1 时长

| 时长 | 次数 | 典型用途 |
|---|---:|---|
| 160ms | 19 | 颜色/透明度、tab 文案、行 hover、状态切换 |
| 220ms | 11 | 背景色、tab 切换、通知堆栈高度 |
| 150ms | 11 | chevron 旋转、hover、快捷键提示 |
| 200ms | 10 | tab 指示条、通知进出、复选框 |
| 180ms | 9 | 链接/hover、编辑器高度 |
| 100ms | 7 | 按钮/输入框背景、select 箭头 |
| 260ms | 5 | 分段控件宽度/内边距、Console 面板切换 |
| 300ms | 2 | Drawer 遮罩/面板 |
| 900ms | 3 | 加载 spinner 一圈 |
| 1.2s / 1.4s / 1.8s / 3s | 各 1–2 | 骨架 shimmer、文本 shimmer、引导高亮 |

### 2.2 缓动

| 缓动 | 次数 | 语义 |
|---|---:|---|
| `cubic-bezier(0.22, 1, 0.36, 1)` | 12 | 快出慢收，最常用的“界面位移/显现” |
| `cubic-bezier(0, 0, 1, 1)` | 8 | 纯线性，按钮/输入框颜色 |
| `cubic-bezier(0.4, 0, 0.2, 1)` | 6 | Material 标准曲线，通知堆栈高度 |
| `cubic-bezier(0.34, 0.69, 0.1, 1)` | 2 | Drawer 进出（300ms） |
| `cubic-bezier(0.3, 1.3, 0.3, 1)` | 2 | 复选框勾/单选点，轻微回弹 |
| `cubic-bezier(0.2, 0, 0, 1)` | 2 | Tab 指示条 200ms |

### 2.3 三条硬规则（从代码里读出来的）

1. **循环动画只用 opacity / background-position / transform**：加载钻石用 opacity（`viking-bot.css:223-240`），任务文字 shimmer 用 `background-position`（`task-notifications.css:85-111`），骨架用 `background-position`（`command-console.css:1708-1768`）。**没有**无限循环动画 box-shadow / width / height。
2. **reduced-motion 是“定向关”，不是“全杀”**：装饰性动画 `animation: none`；功能性 spinner 保留但降速到 2s/6s（`file-tree.css:576-584`、`loading-icon.css:34-37`）。
3. **hover 位移只在可 hover 且允许动效时发生**：`@media (hover: hover) and (prefers-reduced-motion: no-preference)`（`command-console.css:1185-1194`）。

---

## 3. 具体证据

### 3.1 Tab 指示条：位置跟随，而不是各自显隐

文件：`frontend/packages/react/src/shared/primitives/tabs/tabs.css:55-72`

```css
.ov-tabs__indicator {
  position: absolute;
  bottom: 0;
  left: 0;
  border-bottom: 2px solid var(--ov-ui-tabs-text, ...);
  border-radius: 1px;
  transition:
    transform 200ms cubic-bezier(0.2, 0, 0, 1),
    width 200ms cubic-bezier(0.2, 0, 0, 1);
}
@media (prefers-reduced-motion: reduce) {
  .ov-tabs__indicator { transition: none; }
}
```

位置不是猜的，是由 `useTabIndicator` 量出来的：

- `shared/primitives/tabs/use-tab-indicator.ts:20-70`
  - `useLayoutEffect` 中读 `active.offsetLeft` / `active.offsetWidth`
  - `ResizeObserver` 覆盖字体加载、容器缩放
  - 指示条固定 14×2，切换是“一条线滑过去”，不是“旧线消失、新线出现”
- `shared/primitives/tabs/tab-list.tsx:20-90`
  - `role="tablist"` / `role="tab"` / `aria-selected`
  - roving tabindex（只有选中项 `tabIndex=0`）
  - `ArrowLeft/Right/Home/End` 键盘切换

### 3.2 目录选中高亮：200ms 淡入 + 4px 上抬 + 贴合行高

文件：`frontend/packages/react/src/components/directory-tour/directory-selection-guide.css`

```css
/* 73-77 */
.ov-directory-selection-guide[data-visible='true'] > .ov-directory-tour__card,
.ov-directory-selection-guide-panel {
  animation: ov-directory-selection-appear 200ms cubic-bezier(0.22, 1, 0.36, 1) both;
}

/* 150-158 */
@keyframes ov-directory-selection-appear {
  from { opacity: 0; transform: translateY(4px); }
  to   { opacity: 1; transform: none; }
}
```

同一文件 `94-124` 还有一条“流动描边”：`@property --angle` + `conic-gradient` + `mask-composite: exclude`，3s linear 无限旋转。这是 OpenViking 的标志性引导，不建议直接搬到编导台（见 §5）。

高亮的尺寸不是覆盖整个滚动视口，而是贴合真实渲染行：`directory-selection-guide.css:78-92` 把 `.ov-file-tree__rows` 设为 `height:auto; min-height:0; flex:none`。定位循环在：

- `components/directory-tour/use-tour-position.ts:152-185`
  - `requestAnimationFrame` 每帧 `update()`
  - `ResizeObserver` 观察 anchor、surface、祖先链和所有高亮元素
  - `MutationObserver` 观察 `class/style/hidden/open/role/aria-modal`
  - 注释明确写了 “Layout can move without resizing (transforms, sibling reflow, animations)”

Release note 也直接写了这条（`frontend/docs/docs/en/guide/changelog.md:52-56`、`frontend/packages/react/CHANGELOG.md:154-156`）：

> “Fit the highlight to the rendered directory rows and add a 200ms fade-in with a subtle 4px lift when the guide becomes visible, respecting reduced-motion preferences.”

### 3.3 文件树：chevron 150ms、文件夹两层 220ms

文件：`frontend/packages/react/src/components/file-tree/file-tree.css`

```css
/* 277-283 */
.ov-file-tree__chevron {
  transition: transform 150ms cubic-bezier(0.22, 1, 0.36, 1);
}
.ov-file-tree__chevron[data-expanded] { transform: rotate(90deg); }

/* 303-314 */
.ov-file-tree__folder-layer {
  opacity: 0;
  transition: opacity 220ms cubic-bezier(0.22, 1, 0.36, 1);
}
.ov-file-tree__folder-layer[data-open='true'] { opacity: 1; }
```

- 行 hover / selected 只是切换一个 CSS 变量（`file-tree.css:180-213`），背景色过渡由父级/行自身处理；没有逐个属性 `transition: all`。
- 行内 loading spinner 是纯 CSS 环 + `animation: ov-file-tree-spin 900ms linear infinite`（`file-tree.css:552-567`），reduced-motion 下降到 2s（`576-584`）。
- 焦点：`outline: 2px solid ...; outline-offset: -2px`（`file-tree.css:223-227`），在滚动容器里不会被裁掉。

### 3.4 分段控件：`grid-template-columns: 0fr → 1fr` 的标签展开

文件：`frontend/packages/react/src/modules/console/console-toolbar.css:35-73`

```css
.ov-console__mode {
  transition:
    padding 260ms cubic-bezier(0.22, 1, 0.36, 1),
    background-color 220ms ease,
    color 220ms ease,
    box-shadow 220ms ease,
    transform 140ms ease;
}
.ov-console__mode:active { transform: scale(0.96); }

.ov-console__mode-label {
  display: inline-grid;
  grid-template-columns: 0fr;
  opacity: 0;
  transition:
    grid-template-columns 260ms cubic-bezier(0.22, 1, 0.36, 1),
    opacity 200ms ease,
    margin-inline-start 260ms cubic-bezier(0.22, 1, 0.36, 1);
}
.ov-console__mode[aria-pressed='true'] .ov-console__mode-label {
  grid-template-columns: 1fr;
  opacity: 1;
  margin-inline-start: 4px;
}
```

这是“宽度从 0fr 到 1fr”的经典写法：不需要测宽、不需要 JS，文字自然展开。适合“选中项才显示文字”的分段控件，不适合会推动主操作按钮的直播布局（见 §4 U8）。

### 3.5 浮层：Drawer 300ms，Tooltip/Popover 120ms 纯淡入

- Drawer：`shared/primitives/drawer/drawer.css:93-103`

```css
@media (prefers-reduced-motion: no-preference) {
  .ov-drawer__mask.ov-drawer--enter-active,
  .ov-drawer__mask.ov-drawer--exit {
    transition: opacity 300ms cubic-bezier(0.34, 0.69, 0.1, 1);
  }
  .ov-drawer__panel.ov-drawer--enter-active,
  .ov-drawer__panel.ov-drawer--exit {
    transition: transform 300ms cubic-bezier(0.34, 0.69, 0.1, 1);
  }
}
```

- Tooltip：`shared/primitives/tooltip/tooltip.css:37, 73-85`，只有 `opacity` 的 120ms `ease-out`；reduced-motion 直接 `animation:none`。
- Popover：`shared/primitives/popover/popover.css:36-50`，同样只有 120ms opacity。
- Notification：`shared/primitives/notification/notification.css:119-139`，`translateX(100%) → 0` + opacity，200ms；reduced-motion `transition:none; transform:none`。

**要点**：提示类浮层不位移/不缩放，只有淡入；只有“面板级”的 Drawer 才做 300ms 位移。

### 3.6 任务通知堆栈：折叠 3 层、220ms 高度、reduced-motion 归零

文件：`frontend/packages/react/src/modules/console/task-notifications.css`

- 折叠态最多 3 层，每层露出 10px（`--ov-task-notice-expose: 10px`），后层是“底部对齐的窗口”，只露底边（`232-276`）。
- 展开/收起只差窗口高度，用 `height` / `width` / `border-radius` / `opacity` 过渡（`253-263`、`302-320`）：

```css
.ov-task-notice-stack__layer:not(:first-child) {
  transition:
    height var(--ov-task-notice-motion-duration) var(--ov-task-notice-motion-easing),
    width var(--ov-task-notice-motion-duration) var(--ov-task-notice-motion-easing),
    border-radius var(--ov-task-notice-motion-duration) var(--ov-task-notice-motion-easing),
    opacity 160ms ease;
}
```

- 时长/曲线是局部变量：`--ov-task-notice-motion-duration: 220ms`、`--ov-task-notice-motion-easing: cubic-bezier(0.4, 0, 0.2, 1)`（`236-237`）。
- reduced-motion 把 duration 直接设为 0ms（`558-568`）。
- TS 侧 `modules/console/task-notice-stack.tsx:20-100` 用 `phase` 状态保持控件挂载，展开后延迟一帧补测高度（`ResizeObserver`），让 `0 → 内容高度` 真的产生过渡；同时把焦点移到“展开/收起”按钮，避免动效期间焦点丢失。

### 3.7 加载 / pending / 骨架

- 命令结果 pending：14px 圆环，`border-block-start-color` 高亮，900ms linear 旋转（`components/command-console/command-console.css:225-280`）。
- 骨架 shimmer：`linear-gradient(90deg, skeleton, skeleton-bright, skeleton)` + `background-size:200% 100%` + `background-position: 200% → -200%`，1.2s ease-in-out（`command-console.css:1698-1768`）。
- 搜索骨架更轻：只做 opacity 0.45 的 1.4s pulse（`modules/file-browser/file-browser-search.css:260-289`）。
- 空态箭头：hover 时 360ms 水平 nudge（`command-console-empty.css:114-131`），只在 `hover:hover` 且允许动效时触发。

### 3.8 焦点与键盘：结构级可复用

- Tabs：`role=tablist`、roving tabindex、方向键/Home/End（`tab-list.tsx:20-90`）。
- Drawer 关闭按钮：`inset 1px` 内环 + `0 0 0 2px` 外环的 focus-visible（`drawer.css:68-75`）；`forced-colors` 下换成 `Highlight` outline（`drawer.css:107-111`）。
- Dropdown 菜单项：内环 + 外环（`shared/primitives/dropdown/dropdown.css:38-43`）。
- Button：`focus-visible` 用 `border-color + box-shadow: 0 0 0 2px ring`（`shared/primitives/button/button.css:73-80`），不是简单 outline。
- Dialog（`shared/feedback/scoped-modal.tsx:50-70`）：记录触发元素、关闭后 `queueMicrotask` 恢复焦点；`focusLock`、`autoFocus`、`mountOnEnter/unmountOnExit`。

### 3.9 换内容不闪：双槽 + 150ms 宽限 + 250ms 最短停留

文件：`frontend/packages/react/src/components/file-preview/file-preview-transition.tsx`

- 核心思想（`1-60`）：旧内容留在屏幕上，新内容在背后加载，就绪后无缝换上；两个固定槽位 `a/b`，只翻转哪个可见，旧槽在新槽可见后才卸载。
- 参数：`level-transition-phase.ts:15-20`

```ts
export const LEVEL_TRANSITION_GRACE_MS = 150;
export const LEVEL_TRANSITION_MIN_VISIBLE_MS = 250;
```

- 效果（`file-preview-transition.tsx:140-195`）：
  - 目标变化后 150ms 内旧内容仍可见；新内容在宽限期内就绪则“无缝替换”。
  - 宽限期用尽才露加载态，并至少停留 250ms，避免“加载态一闪而过”。
  - 失败态立即换上，不让兜底提示被遮罩挡住。

这套逻辑不是视觉装饰，是**防止直播画面/内容闪黑**的工程做法，和编导台 PGM/PVW 换源高度相关。

---

## 4. 可迁移动效/组件 Upgrade（15 条）

> 颜色只用现有 `--kt-*` / `--c-*`；红 = 节目/主操作/危险，PVW 与普通交互中性色。下文的 `--c-ease` 即 `console.css:14` 的 `cubic-bezier(.22,.75,.25,1)`；需要更“快出慢收”时建议新增局部变量 `--c-ease-out: cubic-bezier(.22,1,.36,1)`，不引入新色值。

### U1. 活动 Tab 指示条滑动（字幕/预检/命令记录/会议）

- **用在哪**：`/root/kunyu-app/web/console.html:256-264` 的 `.tab-strip`；当前 `console.css:840-890` 是每个 tab 各自 `border-bottom-color`，切换是“跳变”。
- **实现**：
  - HTML：`.tab-strip` 内加 `<span class="tab-indicator" aria-hidden="true"></span>`；tab label 加 `role="tab"` / `aria-selected`。
  - CSS：
    ```css
    .tab-strip { position: relative; }
    .tab { border-bottom: 0; }
    .tab-indicator {
      position: absolute; left: 0; bottom: 0; height: 2px;
      background: var(--c-pgm);
      border-radius: 1px;
      transition: transform 200ms var(--c-ease), width 200ms var(--c-ease);
    }
    @media (prefers-reduced-motion: reduce) { .tab-indicator { transition: none; } }
    ```
  - JS：监听 4 个 `tab-radio` 的 `change`，读选中 `label.offsetLeft/offsetWidth`，写 `transform: translateX(...)` 与 `width`；`ResizeObserver` 观察 `.tab-strip`。可复用 OpenViking 的 `useTabIndicator` 思路（`use-tab-indicator.ts:20-70`）。
- **优先级/工作量/风险**：P1 / S（1–2h）/ 低。红色仅用于当前活动 tab，仍然是“节目/主操作”语义，不是新增装饰色。

### U2. Tab 面板切换：4px 轻移 + 180ms 淡入

- **用在哪**：`.tab-panels` 四个面板（`console.css:883` 目前只有 `ui-fade .22s`）。
- **实现**：
  ```css
  #tabCaptions:checked ~ .tab-panels .panel-captions,
  #tabPreflight:checked ~ .tab-panels .panel-preflight,
  #tabAudit:checked ~ .tab-panels .panel-audit,
  #tabMeeting:checked ~ .tab-panels .panel-meeting {
    display: block;
    animation: panel-rise 180ms var(--c-ease) both;
  }
  @keyframes panel-rise {
    from { opacity: 0; transform: translateY(4px); }
  }
  ```
- **优先级/工作量/风险**：P1 / S / 低。不要用 OpenViking Console 面板的 ±28px 横移（`modules/console/console.css:49-68`，260ms），对直播控制台过大。

### U3. PGM tally 呼吸：把无限 box-shadow 改成 opacity-only 光晕

- **用在哪**：`console.css:364` 的 `body[data-on-air="true"] .program-bus .tally { animation: tally-breathe ... }`；`1092-1095` 的 keyframes 每帧改 `box-shadow`（paint）。
- **实现**：
  ```css
  .program-bus .tally { position: relative; }
  .program-bus .tally::after {
    content: ""; position: absolute; inset: -5px;
    border-radius: 9px;
    box-shadow: 0 0 18px color-mix(in srgb, var(--c-pgm) 55%, transparent);
    opacity: .45;
    pointer-events: none;
  }
  body[data-on-air="true"] .program-bus .tally::after {
    animation: tally-glow 2.8s ease-in-out infinite;
  }
  @keyframes tally-glow { 50% { opacity: 1; } }
  ```
  `box-shadow` 只画一次，动画只改 opacity；合成层友好，观感与现在几乎一致。
- **优先级/工作量/风险**：P0（性能）/ S / 低。注意父级 `.bus` 有 `overflow:hidden`，光晕会被裁到 bus 内，属预期。

### U4. 音频电平条：`width` → `transform: scaleX()`

- **用在哪**：`console.css:600-612` 的 `.monitor-meter span`；JS `console.js:1225-1227` 每帧写 `style.width`（布局抖动）。
- **实现**：
  ```css
  .monitor-meter span {
    width: 100%;
    transform: scaleX(0);
    transform-origin: left center;
    transition: transform .1s linear;
  }
  ```
  JS 改为 `el.style.transform = 'scaleX(' + level + ')'`（level 0–1）。同时补 `role="meter" aria-valuemin="0" aria-valuemax="100" aria-valuenow="..."`。
- **优先级/工作量/风险**：P0（性能）/ S / 低。渐变会随 scale 压缩，但电平条本来就读“长度”，可接受；如要渐变不压缩，可把渐变放父级、只动子级宽度遮罩（不推荐，回到布局）。

### U5. 场景 tile：按压缩放 + PVW/PGM 徽标交叉淡入 + 左条 220ms

- **用在哪**：`console.html:190-221` 的 6 个 `.source`；CSS `console.css:700-740`。当前 `:active` 只回 0；徽标 `display:none` 瞬现；左条 `cue-arm .5s` 偏慢。
- **实现**：
  ```css
  .source {
    transition:
      transform 140ms var(--c-ease), background-color 160ms ease,
      border-color 160ms ease, box-shadow 180ms ease;
  }
  .source:active:not(:disabled) {
    transform: translateY(0) scale(.985);
    transition-duration: 80ms;
  }
  .source[aria-pressed="true"]::before { animation-duration: 220ms; }

  .source-badges :is(.badge-pvw, .badge-pgm) {
    display: inline-flex;
    opacity: 0;
    transform: translateY(-2px);
    transition: opacity 160ms ease, transform 160ms var(--c-ease);
  }
  .source[aria-pressed="true"] .badge-pvw { opacity: 1; transform: none; }
  .source[data-program="true"] .badge-pgm { opacity: 1; transform: none; }
  ```
  徽标是绝对定位，保留 `display:inline-flex` 不会推布局。
- **优先级/工作量/风险**：P1 / S / 低。`scale(.985)` 对 70px tile 约 1px，足够给按下反馈，不制造“按钮在跳”的观感。

### U6. `<details>` 展开箭头旋转 150ms

- **用在哪**：`.utility` 有三处：“维护与录像”“快捷话术与音频”（`console.html:332, 374`）；当前 summary 没有自定义箭头。
- **实现**：
  ```css
  .utility summary { display: flex; align-items: center; gap: 6px; list-style: none; }
  .utility summary::-webkit-details-marker { display: none; }
  .utility summary::after {
    content: ""; width: 6px; height: 6px; margin-left: auto;
    border-right: 1.5px solid var(--c-text-3);
    border-bottom: 1.5px solid var(--c-text-3);
    transform: rotate(-45deg);
    transition: transform 150ms var(--c-ease);
  }
  .utility[open] summary::after { transform: rotate(45deg); }
  ```
  90° 旋转 + 150ms，是 OpenViking 树 chevron 的同款节奏（`file-tree.css:277-283`）；select 的 180° 100ms 可用于更小的下拉（`select.css:37-43`）。
- **优先级/工作量/风险**：P1 / S / 低。若不想改 HTML，可只用 `summary::after`，无需 JS。

### U7. 预检状态：先做 DOM 去抖，再做颜色/弹性过渡

- **用在哪**：`console.js:555-569` 的 `renderPreflight()` 每次 `renderAll()` 都 `innerHTML = ...` 重建，即使数据没变；这会让任何 CSS 过渡/动画反复重置。对应 CSS `console.css:905-930`。
- **实现**：
  - JS：加 `lastPreflightSig`（和 `renderCaptions/renderAudit` 一样用 `JSON.stringify` 比较），只在变化时重建；变化时重建反而让新节点的一次性动画自然触发。
  - CSS：
    ```css
    .check-dot {
      transition: background-color 160ms ease, box-shadow 180ms ease;
    }
    .check-row.is-ok .check-dot {
      animation: check-pop 200ms cubic-bezier(.3, 1.3, .3, 1);
    }
    @keyframes check-pop { from { transform: scale(.6); } }
    .preflight-status { transition: color 160ms ease, border-color 160ms ease, background-color 160ms ease; }
    ```
    `cubic-bezier(.3,1.3,.3,1)` 来自 OpenViking 复选框勾的 200ms 微回弹（`checkbox.css:37-52`），只用于 6px 小点，不会显得弹。
- **优先级/工作量/风险**：P1 / M / 低。收益：预检从 NO-GO → GO 时，操作员能看见“哪个点变了”，而不是整块闪一下。

### U8. 场景字段区稳定高度：别让 TAKE 按钮随字段显隐上下跳（防误触）

- **用在哪**：`console.js:402, 442` 切换 `previewFields.hidden`；`console.css:749-760`。当前选择“黑场”会隐藏整个字段区，`.cues` 变矮，下面的 `.cut-bar`（TAKE）上移；选择需要字段的场景又下移。直播中这是误触风险。
- **实现（推荐）**：
  - 给 `.cues` / `.preview-fields` 一个稳定的最小高度（按最高场景测一次），字段区内部滚动：
    ```css
    .cues { min-height: 318px; }        /* 以实际最高场景测量后固定 */
    .preview-fields { min-height: 132px; overflow: auto; }
    .preview-fields[data-empty="true"] { display: grid; place-items: center; color: var(--c-text-4); }
    ```
  - 不再用 `hidden` 折叠字段区；改用 `data-empty` 保留占位。字段内容切换用 160ms opacity + 2px 位移：
    ```css
    .preview-fields .field { animation: field-in 160ms var(--c-ease) both; }
    @keyframes field-in { from { opacity: 0; transform: translateY(2px); } }
    ```
  - 如果一定要收起空间，至少让 `.cut-bar` 脱离该面板的流（例如放在 `.buses` 之后、`.cues` 之前），确保 TAKE 不随字段高度移动。
- **不推荐**：对 `.cues` 做 `height:auto → 0` 过渡。OpenViking 只在**浮层**（通知堆栈）里做高度过渡（`task-notifications.css:253-263`），因为浮层不影响主操作位置；直播控制台的主操作按钮不能跟着动。
- **优先级/工作量/风险**：P0（误触）/ M / 中（要测 6 个场景的最高高度与窄屏）。收益最大的是“TAKE 永远在同一个位置”。

### U9. 命令记录：新行进入高亮 + 键控更新，不整表重绘

- **用在哪**：`console.js:972-994` 的 `renderAudit()`；有新命令时 `innerHTML` 全量替换，行会“跳”且新行不显眼。对应 CSS `console.css:930-945`。
- **实现**：
  - 给每行加稳定 key（`row.id || row.ts + row.action`），只对新出现的 key 加 `.is-new`（比较上一次 key 集合），其余行不重建。
  - CSS：
    ```css
    .audit-table tr.is-new { animation: audit-in 1.1s var(--c-ease) both; }
    @keyframes audit-in {
      from { background: color-mix(in srgb, var(--c-pgm) 12%, transparent); }
      to   { background: transparent; }
    }
    ```
  - 如果不想做 diff，最低成本是只给第一行加 `.is-new` 并在 `animationend` 后移除。
- **优先级/工作量/风险**：P2 / M / 中。注意保留滚动位置与选中行；全量 `innerHTML` 本身也会丢焦点。

### U10. Toast 队列：最多 3 条 + 折叠“还有 N 条”

- **用在哪**：`console.js:105-110` 单条 `toast`，错误 4.2s、普通 2.6s；连续“应用到预览/切播/预检”会互相覆盖。
- **实现**（借 OpenViking 任务堆栈，不搬视觉）：
  - 底部容器 `.toast-stack`，`max 3` 条；第 4 条起折叠成“还有 N 条”文字按钮。
  - 单条进入：`opacity 0→1` + `translateY(8px)→0`，200ms `var(--c-ease)`；退出 160ms。
  - 折叠/展开高度：220ms `cubic-bezier(.4,0,.2,1)`；`prefers-reduced-motion` 下 duration 0ms（对应 OpenViking `task-notifications.css:558-568`）。
  - 错误 toast 不自动消失，必须手动关闭；普通 toast 保持 2.6s。
- **优先级/工作量/风险**：P2 / M / 中。控制台注意力有限，只在“非关键确认”使用；错误/危险仍用单条持久提示，避免堆栈遮挡。

### U11. 预检/会议 tab 的骨架态

- **用在哪**：`console.html:270-295` 的 `preflightChecks` 初始为空、`meeting` 首次加载；现在只有“等待预检数据”。
- **实现**：
  - `aria-busy="true"`，渲染 3 行 8px 高骨架条，`border-radius:999px`。
  - 背景：`linear-gradient(90deg, var(--c-surface-2) 0%, color-mix(in srgb, var(--c-text-3) 18%, var(--c-surface-2)) 50%, var(--c-surface-2) 100%)`，`background-size:200% 100%`，`animation: skeleton 1.2s ease-in-out infinite`，`background-position:200%→-200%`。
  - 数据到达后移除骨架；`prefers-reduced-motion` 下 `animation:none`，保留静态条。
- **优先级/工作量/风险**：P2 / M / 低。只在首次连接/重连时出现，不常驻。

### U12. Focus-visible 内环加固（暗色 + overflow:hidden）

- **用在哪**：`.source`（`overflow:hidden`，`console.css:703`）、`.tab`、`.channel-action`。当前全局 `outline-offset:2px`（`console.css:110-113`）在密集网格里可能被裁/压到邻元素。
- **实现**：
  ```css
  .source:focus-visible,
  .tab:focus-visible,
  .channel-action:focus-visible {
    outline: 2px solid var(--c-pgm);
    outline-offset: -2px;
  }
  ```
  需要更强对比时用 OpenViking 的“内环 + 外环”：
  ```css
  box-shadow:
    inset 0 0 0 1px color-mix(in srgb, var(--c-pgm) 70%, transparent),
    0 0 0 2px color-mix(in srgb, var(--c-pgm) 24%, transparent);
  ```
  证据：`drawer.css:68-75`、`dropdown.css:51-57`、`button.css:77-82`。
- **优先级/工作量/风险**：P1（a11y）/ S / 低。不要给所有控件加动画；焦点环应即时出现。

### U13. 状态解释用 120ms 纯淡入 Popover，不用 title

- **用在哪**：`waiting/stalled/degraded` 等状态文案（`console.js:282-300`、`renderScenes`）现在只靠 `title`；浏览器 title 慢且不可控。
- **实现**：
  - 用原生 Popover API：`<button popovertarget="tip-1" class="info-dot" aria-label="说明">i</button>` + `<div id="tip-1" popover role="tooltip">...</div>`。
  - CSS：`popover` 定位在触发器下方 6px；`animation: tip-in 120ms ease-out`，只改 opacity；`@media (prefers-reduced-motion: reduce) { animation: none }`。
  - 颜色用 `--c-surface-solid` / `--c-line` / `--c-text-2`；不要用 OpenViking 的深色 tooltip 或 Arco 气泡箭头。
- **优先级/工作量/风险**：P2 / M / 低。只给“状态含义”加，不给每个按钮加；避免满屏问号。

### U14. reduced-motion 与 hover 门控：先修这套“全杀”规则

- **用在哪**：`console.css:1192-1199` 目前是 `* { animation-duration:.001ms !important; transition-duration:.001ms !important }`。它会把“正在连接/预检中”的旋转反馈也冻住，用户以为卡死。
- **实现**（按 OpenViking 的分级）：
  ```css
  @media (prefers-reduced-motion: reduce) {
    /* 装饰性：直接关 */
    .dot-pulse, .tally-glow, .voice-pulse, .take-sheen { animation: none; }
    /* 功能性加载：保留但降速，仍能表达“在跑” */
    .spinner { animation-duration: 2s; }
    /* 位移/高度：归零 */
    .toast, .source, .btn, .tab-indicator { transition-duration: .001ms; }
  }
  @media (hover: hover) and (prefers-reduced-motion: no-preference) {
    .btn:hover { transform: translateY(-1px); }
    .source:hover { transform: translateY(-2px); }
  }
  ```
  证据：`file-tree.css:582-584`（spinner 2s）、`loading-icon.css:34-37`（6s）、`command-console.css:1185-1194`（hover 门控）、`task-notifications.css:558-568`（duration 0ms）。
- **优先级/工作量/风险**：P0（a11y 前置）/ S–M / 低。先把这条修好，再加新动效；否则新动效在 reduced-motion 下也会被 0.001ms 杀掉。

### U15. PGM/PVW 换源“双槽不闪黑”

- **用在哪**：`console.js:322-342` 的 `paintCanvas()`。切场景时 `frame.hidden = !hasFrame` 立即隐藏；新 `src` 解码前可能出现空白/旧帧闪烁，节目监视器尤其不能闪。
- **实现**（借 OpenViking 双槽思想，不搬 React）：
  - `.viewport` 内保留两个 `<img class="signal-frame">`（A/B 槽），都 `position:absolute; inset:0`。
  - 新 URL 先放到隐藏槽，`await img.decode()`（或 `onload`）成功后再切 `data-active`：
    ```css
    .signal-frame { opacity: 0; transition: opacity 160ms var(--c-ease); }
    .signal-frame[data-active="true"] { opacity: 1; }
    ```
  - 失败时保持旧帧可见，只更新状态文案；不要把 `src` 清空。
  - 如果不想双 `<img>`，至少“先 `decode()` 再 `hidden=false`”，并把 `hidden` 改成 opacity 过渡，避免瞬切。
- **证据**：`file-preview-transition.tsx:1-60, 140-195`；`level-transition-phase.ts:15-20`（150ms 宽限 / 250ms 最短停留）。编导台不需要 250ms 加载态，但“旧帧留到新帧就绪”同样成立。
- **优先级/工作量/风险**：P0（可读性/信任）/ M / 低。两张 1080p 图内存可接受；注意 `object-fit: contain` 与现有 `frame.hidden` 逻辑兼容。

---

## 5. 明确“不要抄”的 3 类

### 5.1 配色 / Arco 视觉身份

- **不要**：`--ov-ui-primary-default: #5252ff`、`--ov-ui-primary-light-default: #f5f7ff`、青绿 conic `#23cdcd/#009fa6`（`theme.css` 基线、`directory-selection-guide.css:110-117`）、`backdrop-filter: blur(10px)` 毛玻璃通知（`notification.css:33-44`）、12/20px 大圆角与重投影（`file-browser-search.css:20-26`、`acl.css:10-16`）。
- **原因**：神州鲲泰红白灰是品牌语义，红只代表节目/主操作/危险；PVW 和普通交互必须中性。引入蓝紫/青绿会让“当前节目”与“待播”失去颜色层级。

### 5.2 Arco 组件皮肤 / 重依赖

- **不要**：为了动效引入 `@arco-design/web-react`、`@base-ui/react`、i18next、Rspress、dayjs；不要 import Arco 默认 CSS 或 `theme-ve-o-aml-design`；不要把 Arco Drawer/Notification 的 DOM + portal + focus-lock 整套搬进无框架页面。
- **原因**：编导台是原生 HTML/CSS/JS，现有 `<dialog>`、radio tabs、toast 已经够用；引入组件库会带来主题冲突、包体与升级负担。需要结构时借“模式”（roving tabindex、测量指示条、双槽），不借“皮肤”。

### 5.3 过度 / 装饰性动效

- **不要**：3s 无限旋转 conic 描边（`directory-selection-guide.css:96-124`）、±28px / 260ms 的面板横移（`modules/console/console.css:49-68`）、4.8–5.4s 浮动插画（`viking-bot-features.css:59-106`）、800ms 钻石脉冲（`viking-bot.css:223-240`）、通知 `translateX(100%)` 整屏滑入（`notification.css:119-134`）、抽屉 300ms 全屏位移（`drawer.css:93-103`）。
- **也不要**：在直播主布局上动画 `height:auto` / `width` / `box-shadow` 无限循环；不要给每个 hover 都加位移；不要在 PGM 画面上加“呼吸/扫光”之外的装饰。
- **原则**：OpenViking 的 3s conic 是“引导层”的临时高亮，不是常驻控制台；直播控制台的动效应只回答三个问题：**现在在播什么、我刚改了什么、系统还在不在跑**。

---

## 6. 最值得先做的 3 个（按操作可读性 / 误触 / 性能）

1. **U8 场景字段区稳定高度，TAKE 不随字段显隐移动**（误触）。
   - 直播中 TAKE 是最高风险按钮；字段区一收一放就把 TAKE 推上推下。先固定 `.cues` 字段区高度/内部滚动，再做 160ms 内容淡入。收益最大、风险可控。
2. **U15 PGM/PVW 换源双槽不闪黑**（操作可读性/信任）。
   - 节目监视器闪一下黑，导播会怀疑“是不是切错了/舞台掉了”。旧帧留到新帧 `decode()` 完成，再 160ms 交叉淡入；不需要 250ms 加载态。
3. **U3 + U4 tally 光晕与电平条改合成层**（性能）。
   - 这两个是常驻/高频更新：tally 无限 box-shadow、meter 每帧 width。改成 opacity-only 光晕与 `scaleX()` 后，长时间直播的 paint/layout 开销明显下降，观感不变。

> 前置：先做 **U14**（reduced-motion 定向关 + hover 门控），否则新增动效在 reduced-motion 下会被现有全局规则杀掉；U1/U2 是低风险快赢，可与 U8 同批。

---

## 7. 实际查看的关键文件 / 目录

### OpenViking（clone 根：`/tmp/kunyu-research/openviking-repo`）

- `frontend/packages/react/package.json`（0.4.0、React peer、Arco 版本）
- `frontend/packages/react/src/theme.css`（颜色基线，仅作对照，不采用）
- `frontend/packages/react/src/components/directory-tour/directory-selection-guide.css`（200ms/4px + conic）
- `frontend/packages/react/src/components/directory-tour/use-tour-position.ts`（rAF + ResizeObserver + MutationObserver）
- `frontend/packages/react/src/components/file-tree/file-tree.css`（chevron 150ms、folder 220ms、focus、reduced-motion）
- `frontend/packages/react/src/components/command-console/command-console.css`（pending spinner、骨架 shimmer、hover 门控）
- `frontend/packages/react/src/modules/console/task-notifications.css`（220ms 堆栈、10px 露出、reduced-motion 0ms）
- `frontend/packages/react/src/modules/console/task-notice-stack.tsx`（phase/测量/焦点）
- `frontend/packages/react/src/modules/console/console-toolbar.css`（0fr→1fr、active scale .96）
- `frontend/packages/react/src/modules/console/console.css`（面板 260ms ±28px，作为“不要照搬”的反例）
- `frontend/packages/react/src/shared/primitives/tabs/{tabs.css,tab-list.tsx,use-tab-indicator.ts}`
- `frontend/packages/react/src/shared/primitives/{drawer,tooltip,popover,notification,button,checkbox,dropdown}/*.css`
- `frontend/packages/react/src/components/file-preview/{file-preview-transition.tsx,level-transition-phase.ts,file-preview.css}`（双槽 + 150/250ms）
- `frontend/packages/react/CHANGELOG.md:154-156`、`frontend/docs/docs/en/guide/changelog.md:52-56`（tree highlight release note）
- `frontend/docs/arco-theme.tsx`（只切 `arco-theme` 属性，无 motion token）

### 鲲语（只读，未修改）

- `/root/kunyu-app/web/console.html`（tabs 256-264、场景 tile 190-221、cut-bar 237-253）
- `/root/kunyu-app/web/assets/console.css`（tabs 840-890、tally 364/392-432/1092-1095、meter 600-612、source 700-740、toast 1040-1050、reduced-motion 1192-1199）
- `/root/kunyu-app/web/assets/console.js`（paintCanvas 322-342、renderPreflight 555-569、renderAudit 972-994、meter 1225-1227）
- `/root/kunyu-app/web/assets/theme.css`（`--kt-*` token，不改配色）

---

## 8. 五个最有用链接

1. 仓库（commit 固定）：<https://github.com/volcengine/OpenViking/tree/3342ff57e2c4ad7dfb7a003788b0a265236c4081/frontend/packages/react/src>
2. Tab 指示条：<https://github.com/volcengine/OpenViking/blob/3342ff57e2c4ad7dfb7a003788b0a265236c4081/frontend/packages/react/src/shared/primitives/tabs/tabs.css>
3. 文件树（chevron/选中/reduced-motion）：<https://github.com/volcengine/OpenViking/blob/3342ff57e2c4ad7dfb7a003788b0a265236c4081/frontend/packages/react/src/components/file-tree/file-tree.css>
4. 目录选中高亮（200ms/4px/conic）：<https://github.com/volcengine/OpenViking/blob/3342ff57e2c4ad7dfb7a003788b0a265236c4081/frontend/packages/react/src/components/directory-tour/directory-selection-guide.css>
5. 任务通知堆栈（220ms/折叠/0ms）：<https://github.com/volcengine/OpenViking/blob/3342ff57e2c4ad7dfb7a003788b0a265236c4081/frontend/packages/react/src/modules/console/task-notifications.css>

文档站（辅助）：<https://docs.openviking.net> / <https://docs.openviking.ai>

---

## 9. 复现命令（只读，不构建）

```bash
# 1) 本机是否有 OpenViking 实例/配置
ls -la ~/.openviking 2>/dev/null
env | grep -i openviking
find /root -maxdepth 3 -iname '*openviking*'

# 2) 浅克隆（已执行，位置 /tmp/kunyu-research/openviking-repo）
git clone --depth 1 https://github.com/volcengine/OpenViking.git /tmp/kunyu-research/openviking-repo
git -C /tmp/kunyu-research/openviking-repo rev-parse HEAD

# 3) 动效证据
grep -rnE 'transition|animation|@keyframes|cubic-bezier|transform|prefers-reduced-motion' \
  /tmp/kunyu-research/openviking-repo/frontend/packages/react/src --include='*.css'
```

> 未执行：`npm install`、`npm run build`、`npm run dev`、任何 clone 内脚本。
