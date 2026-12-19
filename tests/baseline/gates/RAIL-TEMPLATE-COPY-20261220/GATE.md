# #742/#743/#744：竖栏第四项、模板 5xx、同名模板文案

基线 `319a7ec`。真实 Chromium，390×844 与 1440×900；页面取 `console-next.html?rehearsal=1&remote=1` 与 `console-next.html`。模板接口由 Playwright 路由拦截（502/500 用 HTML 网关页模拟），未触碰真实模板库。

## 结果

| 问题 | 改后读数 |
| --- | --- |
| #742 侧栏 | 1440：四项均 62×50、带图标、文字 12px/600、单行；第四项可见文本「返回彩排」，`aria-label` 仍是「返回本机彩排」。390：四项均 94×44、12px/600、单行；≤420 四项统一不显示图标。 |
| #743 5xx | 首发 `模板库暂时没有响应，2 秒后自动重试。`，`data-tone=""`（soft 色），无 HTTP 码；2 秒后第二次 POST 自动重试并成功（`requests=2`）。持续 500 时 `未保存模板。模板库暂时没有响应，请稍后重试。` + 44×44「重试」；`#reuseMore` 宽度 1288（1440）/ 362（390）前后一致。 |
| #744 同名 | 弹窗「已有同名模板「还是不错」」/「覆盖会替换这份模板的内容；当前节目单、播出和大屏都不变。」；选「取消，改名」后状态行「未保存：名字重复，改名后再保存。」，中性色 rgb(154,160,170)，不再是红字。 |

## 证据文件

- `rail-1440.png`、`rail-390.png`：侧栏四项与第四项单行。
- `transient-1440.png`、`transient-390.png`：502 首发中性提示；重试成功后同一区域为成功文案。
- `persistent-1440.png`、`persistent-390.png`：持续 500 时的「重试」按钮。
- `duplicate-dialog-1440.png`、`duplicate-dialog-390.png`、`duplicate-status-1440.png`、`duplicate-status-390.png`。
- `measurements.json`：上表全部原始读数（尺寸、字号、行数、tone、色值、宽度、请求次数）。

## 回归

- `python -m unittest tests.test_meeting_templates_browser`（7/7，含 #743 两条新用例）。
- `python -m unittest tests.test_director_guide.DirectorGuide.test_rail_guide_entry_matches_the_other_nav_items`
- `python -m unittest tests.test_director_guide.DirectorGuide.test_back_button_names_the_card_it_returns_to`
- `python -m unittest tests.test_director_guide.DirectorGuide.test_guide_card_uses_only_the_shared_type_steps`
- `node --check web/assets/js/director-guide.js`；`console-next.html` 内联脚本逐块 `node --check`。
