# 分屏舞台模式（代码方案）

> 目标：让 `host.html` 在大屏全屏时支持“左侧议程 + 右侧 AI 窗口 + 底部全宽字幕”，
> 作为 1228 实时问答的干净舞台；**默认不带参数时旧舞台完全不变**。
> 状态：已在隔离副本实现 + 静态测试 + 1920×1080 截图验证；**尚未部署到 150 生产**。

## 1. 用法

```text
https://192.168.41.150:8010/host.html?event_pack=<id>&stage_layout=split
```

- 点「大屏模式」进入全屏后生效；普通 640px 预览不变。
- `stage_layout=split` 可与其他参数共存；不带该参数时行为与旧版一致。
- 事件包建议：`stage.captions = "host_only"`，`show_countdown/show_next/show_speaker/show_event_title = true`。

## 2. 改动点（5 处）

| 位置 | 改动 |
|---|---|
| CSS（`.stage-caption.is-captions-off` 之后） | 新增 `#stage.is-split-stage:fullscreen` 规则块：视频右 40%、左侧信息卡 46%、字幕全宽、AI 窗口边框/铭牌/角标、空状态/错误状态也落在 AI 窗口 |
| HTML（`<video id="video">` 之后） | 新增 `.stage-ai-frame`，内含 `鲲语 · AI 主持` 铭牌和 `KUTAI` 角标；默认 `display:none` |
| JS（`EVENT_PACK_ID` 附近） | 新增 `STAGE_LAYOUT`，读取 `stage_layout` 参数 |
| JS（`applyStagePackChrome` 前） | 新增 `applyStageLayoutChrome()`，只在 `split` 时给 `#stage` 加 `is-split-stage` |
| JS（`updateStageClock` 初始化后） | 页面加载即应用一次 class |

不改 WebRTC、`/offer`、`/api/host/*`、事件包、Q&A、TTS/渲染逻辑。

## 3. 已验证尺寸（1920×1080）

| 元素 | 实测 |
|---|---|
| 视频窗口 | x=1056, y=194, 768×432（右侧 40%，16:9，圆角 24px） |
| 左侧信息卡 | x=96, y=720, 883×154（46% 宽，红条 6px） |
| 字幕 | 42.24px，底板 `rgba(10,10,12,.78)`，距底 54px，最多 2 行 |
| 倒计时 | 80.64px；`.is-warn/.is-over` 放大到约 112px |
| 默认模式 | 视频 1920×1080，`.stage-ai-frame` 为 `display:none`，旧 overlay 不变 |

## 4. 测试

隔离副本：

```text
/root/kunyu-stage-split/
  web/host.html                  # 已打补丁的副本
  host-split.patch               # 相对 150 当前 web/host.html 的 diff
  tests/test_host_stage_split.py # 5 项静态测试
  preview.png                    # 1920×1080 分屏预览
  preview-default.png            # 默认全屏对照
```

运行：

```bash
cd /root/kunyu-stage-split
/root/kunyu-app/venv/bin/python -m unittest tests.test_host_stage_split -v
node --check /tmp/host-split-script-0.js   # 脚本块已通过
```

已通过：5/5 静态测试、`node --check` 3 个 script 块、Playwright 全屏截图、带事件包的 CSS 优先级验证。

## 5. 部署步骤（严格）

1. **不要直接改 150 的 `/root/kunyu-app/web/host.html`**；150 不是 git，下一次 `sync-150.sh` 会覆盖。
2. 把 `host-split.patch` 的 5 处改动合并到 Windows 源码仓库 `web/host.html`（以仓库 HEAD 为准；150 当前文件含未回迁的事件包改动，patch 仅作对照）。
3. 在 Windows/隔离实例跑：
   - 默认 `host.html`（无参数）回归：旧舞台、字幕、事件包、Q&A 不变；
   - `?event_pack=<id>&stage_layout=split`：全屏布局、字幕、倒计时、名牌、下一项；
   - 实时问答：开画面 → 开始听会 → 3 个预审问题 → 切预渲染；
   - 故障：断画面、静音、切备份。
4. 过 `AGENTS.md` §8 五道性能门禁；附 `tests/baseline/gates/<id>.GATE.md`。
5. 1228 冻结期（演示前）不部署；若 12-10 前未完成测试+门禁，1228 实时问答改用 host.html 全屏，不用 split。
6. 解除冻结后，按正常 commit → `bash scripts/sync-150.sh`；生产重启需在无会议窗口。

## 6. 已知边界

- **a36 源图右下角有生成水印**（小菱形）：预渲染前用修图/裁切去掉；实时若保留，把 `KUTAI` 角标放大/移到水印位置，或在 OBS 上加遮罩。当前角标只是品牌标识，不保证完全遮住水印。
- 字幕只在“正在说话”时显示；不说话时清空，避免旧句常驻。
- 字幕最多 2 行、42px、6 字/s；长句需要台本阶段拆短，不能靠 CSS 自动缩小。
- 全屏需要用户手势（点「大屏模式」）；OBS 浏览器源直接开 host.html 不推荐，WebRTC 手势/单会话闸门会出问题。
- 单会话闸门仍在：实时问答页和投影页不能同时开两个 host.html。
- 事件包 `stage.show_event_title=false` 会隐藏左侧大标题；`show_next/show_countdown/show_speaker=false` 会隐藏对应块，布局会留白。
- 右侧 AI 窗口是 16:9 `object-fit: cover`；a36 源图 1280×698（≈1.834:1）会裁掉少量左右边缘，属预期。

## 7. 回滚

- 运行时：去掉 URL 的 `&stage_layout=split` 即回旧舞台，无需改代码。
- 代码：`git revert` 对应 commit → 重新同步；或恢复 `web/host.html` 备份。
- 150 当前文件备份：`/root/kunyu-backups-20261204/prod-host-before-eventpack.html`（事件包前）；本次未改 150 生产文件。

## 8. 预览截图

`/root/kunyu-stage-split/preview.png`（分屏）与 `preview-default.png`（默认全屏）。
预览使用 a36 第 0 帧作为 poster，仅验证版式；不是实时渲染效果。
