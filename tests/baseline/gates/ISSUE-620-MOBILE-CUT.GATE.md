# Issue #620 · 专业编导台手机首屏切播

基线：`e2ea4abd7fdd89e845143918350fbe1499272c4a`，`web/console-next.html` SHA-256 `c0cf6856ea5ac0220ca2432ad770cd5664f0f3c01421b22cab24a7f681507414`。
候选 HTML SHA-256 `1131660217b1736d1072a33623dd2775187d4e9a24d04d60b30813dcd207bddc`。

## 浏览器 PASS

隔离 localhost 实际页面 `/console-next.html`（专业台演示模式，未接管播控）；固定视口，点击实际 DOM 按钮，不允许任何非 GET/HEAD。页面主文件及直接引用的 JS/CSS 取自同一基线，其余静态资源来自本地 fixture。后端接口返回隔离 404。不使用真实观众屏、会议或直播服务。

- 同一路径打开首屏：390×844 旧版「确认上屏／回切」y=1012，只有应急按钮 y=744；候选切播按钮 y=592–636，待播画面完整在按钮前，应急按钮 y=868。无滚动即可点击上屏、回切，触控高度 44px。
- 320×640 切播按键 y=589–633、待播高 108px；430×932 为 y=617–661，待播高 155px；宽屏 1440×900 仍为 y=678–722，左右监视器保持同一行。
- Chromium 与 Firefox 共 8 组宽高各过实际「模拟上屏 → 回切 → 只关画面 → 恢复画面 → 安全静音 → 恢复播出」。上屏/回切时无滚动；应急状态仍阻止切播，恢复后原控件可用；无 API 写入、JS 异常或横向溢出。
- 390→1040→390 校验切播键盘焦点保留，播出 DOM 节点从未卸载。没有复制按钮或修改播控、长按和授权处理程序。
- 精确基线的 `rules_gate.check_entry` PASS；候选六组内联脚本通过 `node --check`。

## 复跑

安装 Playwright 浏览器后，执行同一脚本；可用 `KUNYU_TEST_CHROMIUM`／`KUNYU_TEST_FIREFOX` 指定浏览器可执行文件。

```sh
python tests/verify_console_mobile_cut.py --browser chromium --evidence /tmp/issue620-chromium
python tests/verify_console_mobile_cut.py --browser firefox --evidence /tmp/issue620-firefox
# 单独将脚本带到基线，使用 --web <baseline checkout>/web，预期 390 首屏命中断言失败。
```

## SKIP

完整 checkout 静态／快速单元门禁未运行；未进行上线、安卓 Firefox 真机、真实会议、应急静音或物理投屏验证。该候选仅调整局部布局，不修改媒体、语音、或实际播控流程。
