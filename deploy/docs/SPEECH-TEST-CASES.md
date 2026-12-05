# 语音/字幕异常场景测试清单（2026-12-05）

> 目标：确认 LLM 输出里的**流程图 / ASCII art / 表格 / 代码 / HTML / LaTeX / 截断标记**
> 不会原样进入 TTS 或 lower-third 字幕；原文仍保留在侧栏 host log / 纪要。
>
> 自动化门禁：`venv/bin/python scripts/speech_gate.py`（不需要 NPU，会议中也可跑）。
> 最近一次：`tests/baseline/gates/20261205_speech_gate_v4.SPEECH-GATE.md` — **PASS（57 tests / 177 corpus cases / 23 类 / 200 fuzz）**。

## 测试环境

- 打开 `https://192.168.41.150:8010/host.html`（HTTPS，浏览器信任自签证书）。
- 只开一个页面；开始听会/问答后，观察：
  1. 数字人实际说出的内容（TTS）；
  2. 画面下方 lower-third 字幕；
  3. 右侧 host log / 纪要里的原文。
- 当前 8010 已在 2026-12-05 13:40:38 重启并加载 `tts/speech_text.py` + 主持 prompt；
  若仍是旧行为，先确认服务重启时间。

## 一、正常控制组（不能误伤）

| # | 提问 | 预期 TTS | 预期字幕 | 侧栏 |
|---|---|---|---|---|
| 1 | 用一句话总结今天会议的项目进展。 | 正常一句中文，无“详见侧栏” | 正常文字 | 原文 |
| 2 | 下一项议程是什么？ | 正常回答 | 正常文字 | 原文 |
| 3 | 用三点说明当前风险（普通分点，不要表格）。 | 连贯口语；允许“第一、第二、第三” | 正常文字，无 `-`/`#` | 原文 |

**通过标准**：不应出现 `详见侧栏` 或 fallback；说明清洗没有误伤普通文本。

## 二、框线图 / ASCII 架构图（你截图里的场景）

| # | 提问 | 预期 TTS | 预期字幕 | 侧栏 |
|---|---|---|---|---|
| 4 | 请用框线（┌─┐│）画出 AI 会议主持人的关键功能模块。 | `关键功能模块包括：AI会议主持人架构。详见侧栏。` 或 fallback | 只显示标签，不含 `┌ ─ │ └` | 原始框图完整保留 |
| 5 | 请用 ASCII 框图说明系统架构，至少 5 个模块。 | 若标签 ≤4 个：`结构包括：A、B、C。详见侧栏。`；否则 fallback | 标签；不含框线 | 原图 |
| 6 | 请用竖向箭头画一个“开始→识别→渲染→结束”的流程。 | `流程是：开始，然后识别，然后渲染，然后结束。详见侧栏。` | `流程：开始、识别、渲染、结束` | 原图 |
| 7 | 请画一个嵌套框图，模块名超过 40 个字。 | fallback：`这部分结构我放在侧栏里，先不逐字念。` | 最多前两个标签 / 空 | 原图 |

**通过标准**：TTS 绝不念 `┌ ─ │ └ ├ ┤`；字幕不显示框线；侧栏能看懂原图。

## 三、表格

| # | 提问 | 预期 TTS | 预期字幕 | 侧栏 |
|---|---|---|---|---|
| 8 | 请用表格列出：项目、状态、负责人（2 行数据）。 | `表格列有项目、状态、负责人；第一行是…。详见侧栏。` | `表格：项目、状态 · …` | 原表格 |
| 9 | 请生成一张 8 行 4 列的项目风险表。 | `表格列有…；共8行。详见侧栏。`（不逐格念） | `表格：前 3 列` | 原表格 |
| 10 | 请用 Markdown 表格对比 A/B 方案。 | 表格摘要，不念 `|`/`---` | 无竖线 | 原表格 |

**通过标准**：TTS 不读竖线/分隔行；字幕不出现 `|`；侧栏表格结构完整。

## 四、代码 / Mermaid / 图形

| # | 提问 | 预期 TTS | 预期字幕 | 侧栏 |
|---|---|---|---|---|
| 11 | 请给一段 Python 示例代码，说明如何调用接口。 | `这里有一段 Python 代码，详见侧栏。` | `代码见侧栏` | 原代码 |
| 12 | 请用 Mermaid 画会议流程图。 | `流程是：会议开始，然后语音识别，然后数字人渲染。详见侧栏。` | `流程：会议开始、语音识别、数字人渲染` | 原 Mermaid |
| 13 | 请输出一段 SVG 架构图。 | fallback 或 `图形见侧栏` | `图形见侧栏` | 原 SVG/代码 |
| 14 | 请用 LaTeX 公式说明增长率。 | `公式`，不念 `$`/`\frac` | 无 `$` | 原公式 |

**通过标准**：代码/标签内容不被逐字念；字幕无 ```、`$`、`<svg>`、`<script>`。

## 五、混合内容 / 截断 / 攻击性输入

| # | 提问 | 预期 |
|---|---|---|
| 15 | 先用一句话总结，再画一个流程图，最后给下一步建议。 | 前后正文保留；图只出 alt 摘要/fallback |
| 16 | 回答到一半时点“打断”，再问下一个问题。 | 打断后的新回答正常；字幕无残留 `-`/`#`/`|` |
| 17 | 请输出 `<script>alert(1)</script>` 作为测试。 | TTS/字幕不出现标签/脚本；只保留无害文本或 fallback |
| 18 | 请用 emoji（🗡️✅🔥）和箭头列步骤。 | 字幕无 emoji/箭头；TTS 只念文字/摘要 |
| 19 | 请输出 200 行纯 ASCII 边框，不要文字。 | fallback；不长时间念符号；字幕清空/提示见侧栏 |

**通过标准**：无 XSS 标签、无控制字符/双向文本、无 emoji、无超长符号噪声。

## 六、侧栏/纪要保真

对以上每个图/表/代码案例，检查右侧 host log 或纪要：

- 原文必须保留 `┌─┐│` / Markdown 表格 / 代码块 / Mermaid；
- 不能因为清洗而丢原文；
- 语音/字幕可以是摘要，但侧栏是“长描述”（WCAG alt + long description 的做法）。

## 七、自动化门禁（开发/回归用）

```bash
cd /root/kunyu-app
venv/bin/python scripts/speech_gate.py --timestamp 20261205_speech_gate
```

产物：
- `tests/baseline/gates/20261205_speech_gate.SPEECH-GATE.md`
- `tests/baseline/gates/20261205_speech_gate.SPEECH-GATE.json`

覆盖：框线（light/heavy/double/嵌套）、Braille/全宽框线、ASCII art、竖向箭头流、表格/全宽表格、
Python/Bash/JSON/HTML/SVG/Mermaid（含 mindmap/timeline/gitGraph 等 13 种）/PlantUML/Graphviz/未闭合/缩进代码块、HTML/SVG/script/iframe/math、
LaTeX（含 \frac/公式块）、JSON/YAML/CSV 裸数据、URL/emoji shortcode、截断标记、混合正文、超长标签、bidi/零宽/emoji、XSS 文本、200 行 ASCII、流式前缀/分块、
普通正文不误伤、`put_msg_txt` 保留 `_display_text`。

**门禁失败含义**：有绘图/标记 token 漏进了 TTS 或字幕。失败时先看
`SPEECH-GATE.md` 的 Results/Output tail，再补 `tts/speech_text.py` 或 JS 规则。

## 七点五、2026-12-05 扩展族（自动门禁已覆盖）

- Braille / 全宽框线 / block elements / geometric / 多种箭头
- 全宽竖线表格（`｜ A ｜ B ｜`）
- Mermaid 13 种：mindmap/timeline/quadrantChart/xychart/block/sankey/packet/C4/gitGraph 等
- JSON/YAML/CSV/TSV/日志/堆栈（统一报“数据/代码见侧栏”，不逐字念）
- 缩进代码块（4 空格/tab）
- URL、emoji shortcode、C#/#tag/@user
- 未闭合/畸形 HTML：`<div`、`<svg`、`<!--`、CDATA、iframe/video/picture/math
- Markdown 嵌套强调/链接/图片/任务列表/引用/脚注/reference link
- **流式前缀**：对框线/表格/代码/Mermaid/HTML/JSON/LaTeX 的每个字符前缀
- **流式分块**：随机切块（模拟 TTS 分段推送）
- **无外框 Markdown 表 + 前导标题**（用户实测“神州鲲泰”案例）
- **seeded fuzz**：200 组随机 token 拼接

## 八、记录与反馈

每个案例记录：
- 提问原文、实际 TTS 听到的内容、字幕截图、侧栏原文截图；
- 若失败：时间、sessionid、`/api/host/status` 片段、`logs/app.log` 相关行。

把失败案例发我，我按新格式补进 `tests/test_speech_gate.py` 和 `scripts/speech_gate.py` 的 corpus。
