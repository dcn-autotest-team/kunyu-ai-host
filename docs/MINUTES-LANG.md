# 会后双语纪要接口（`GET /api/host/minutes?lang=`，#328 后半）

## 主持人的「双语全文」

1. 在 `minutes.html` 打开一场纪要，点「双语全文」。此时只显示原文，不请求模型。
2. 选择英语、日语或韩语。使用现有受保护的纪要接口，按已打开的文件请求；
   有本场 ID 时一并带上供术语表使用。首译等待时原文仍可读。切换会议不沿用上场译文；
   切回「仅看原文」或切走视图会取消未完成的页面请求并忽略迟到的结果。
3. 译文、原文分两节显示。可复制、打印或下载含两节的 UTF-8 TXT。部分译文会在
   页面、正文标题与 TXT 文件名中标识；失败时不提供假双语下载，可以重试。
   这是一份**完整纪要**，可包含逐字记录，不是公开分享稿；不会修改原文、归档包或分享链接。

本次不改公开分享范围。现有签名允许读取指定场次的公开纪要，不等同于主持人翻译授权。
若后续支持将主持人选定的双语稿分享给外宾，应先预览、明确勾选本次分享的译文版本，且可撤销。
不能让访客代为请求主持人接口，也不能默认扩大既有链接可读的内容。

## 契约

`GET /api/host/minutes` 新增可选查询参数 `lang`；路由、鉴权与解析逻辑仍由
`server/host_routes.py` 的现有 handler 负责。`server/minutes_lang_routes.py`
只在最内层追加一个中间件：无 `lang` 原样放行；带 `lang` 时先取回与无参请求
完全相同的 Markdown/来源头，再翻译并包成 JSON。

### 响应

- **不传 `lang`**：响应与修前逐字节一致（`text/markdown`，来源头不变）。
- **`lang=zh`**：`data.md` 就是原文；`data.lang="zh"`、
  `data.translation_unavailable=false`；不发起任何翻译调用。
- **`lang=en` / `ja` / `ko`**：HTTP 200 JSON：

```json
{"code": 0, "data": {
  "md": "译文 Markdown",
  "lang": "en",
  "translation_unavailable": false,
  "file": "…md",
  "meeting_id": "…",
  "generated_at": "…",
  "translated": 12,
  "total": 12,
  "attempted": 12,
  "truncated": false,
  "cached": 0,
  "paragraphs": 9,
  "elapsed_ms": 812.4
}}
```

- 原有 404/400/503 语义不变：`lang` 只包 200 的正文，错误响应原样返回。
- 非法 `lang`：HTTP 400，
  `{"code":"unsupported_lang","message":"…","allowed":["en","ja","ko","zh"]}`；
  校验发生在调用 handler 与翻译引擎之前，不会产生任何翻译请求。

### `zh-Hans` / `zh-Hant`

仓库里没有可信的简繁映射数据表（也没有 `opencc`/`zhconv` 之类依赖），而契约
禁止用 LLM 冒充字形转换。因此 `zh-Hans`、`zh-Hant`（以及 `zh-CN`/`zh-TW`/
`zh-HK`/`zh-SG` 等别名）一律 **400 `unsupported_lang`**，`allowed` 只列
`en/ja/ko/zh`。字表落地后在这里加确定性转换，并补 `converted_by: "table"`；
在字表落地前不要用翻译模型做简繁。

## 翻译复用与换算口径

- 引擎：`host/translate.py` 的 `Translator`（#415）。只翻 final 文本；单次调用
  沿用 `CAPTION_TRANSLATE_TIMEOUT`（默认 3s）、并发 2、3 次失败熔断、缓存。
- 翻译单元：Markdown 的**行正文**（去掉 `#`/`-`/`1.` 等结构前缀）。超过
  `translate.MAX_TEXT_CHARS`（1200 字）的行按句读点切成 ≤1200 字的块，仍算
  同一行。表格行、HTML 行、代码围栏保持原文。
- **段落上限与超时换算**：字幕策略是“200 句/场、单次 3s、并发 2”。中文纪要
 按**每段约 4 句**折算：
  - 段落上限 `MINUTES_TRANSLATE_MAX_PARAGRAPHS` = 200 ÷ 4 = **50 段**；
  - 调用单元上限 `MINUTES_TRANSLATE_MAX_UNITS` = **200**（= 200 句）；
  - 单次超时仍是 **3s**，并发仍是 **2**；最坏墙钟 200×3s÷2 = **300s**，与字幕
    的最坏预算一致。
  - 一个段落可包含多行（如标题行紧接条目行）；行数超过 200 时由单元上限先截断。
- 缓存键：**单元文本 + `lang` + 词表内容摘要**（`host/translate.py`
  `_vocab_version`：词条/类型/读音/同义词/译法排序后的 SHA-256 前 16 位；
  不是 schema 里的静态 `version`）。命中缓存时单次 `elapsed_ms=0`，重复请求的
  `data.cached` 大于 0。
- 术语表：`meeting_id` 来自现有响应头或查询串（`default` 与空值不参与），与
  `host/vocab.py` 的 `effective(meeting_id)` 语义一致；术语锁定译法由引擎完成。

## 截断与降级

- 超过段落/单元上限：只翻前 50 段、前 200 个单元，其余保留原文；
  `data.truncated=true`，`translated/total` 给出实际比例。不静默丢正文。
- 翻译服务不可达/超时/熔断：HTTP **200**，`data.md` 保持原文，
  `data.translation_unavailable=true`；失败原因（`timeout`、`circuit_open`、
  `llm_error` 等）只写日志 `[MINUTES-LANG] … 首位原因=…`，**不写响应**，绝不 500。
- 同一行有多块时，任一块失败就整行保留原文，避免半句混排。`attempted` 统计实际请求的单元，
  `translated` 只统计整行实际替换的单元。若只有原文，不提供双语下载。上限切在长行中间时，
  整行留原文，不消耗前半句的额度。术语表的指定译法经引擎严格重试后仍未被采用时，
  同样保留这一行的原文，不把错误术语当成完整译文导出。
- 部分失败（例如只有几行超时）：成功的行照常替换，失败的行保留原文；
  只有**本次尝试的单元全部失败**才标 `translation_unavailable=true`，不把部分
  成功说成整体不可用。

## 调用方须知

- **首次翻译耗时**：带 `lang` 且缓存未命中时，本次响应明显更慢——实测 33 段
  **19.121s**（真实 Magpie，单次 3s、并发 2）；命中缓存再请求 **0.009s**。
  这只在传 `lang` 时发生，不传 `lang` 的请求不受影响（中间件原样放行）；
  页面切语言时应显示加载态，不要按普通 GET 的超时处理。
- **不要只看 `translation_unavailable`**：没有译出任何单元时只显示原文并提示不可用。
  有译文但 `translated < total`、`truncated=true` 或 `translation_unavailable=true`
  任一成立时，标记“部分译文”。表格和代码围栏按设计保留原文。
- **简繁**：`zh-Hans` / `zh-Hant` 返回 **400 `unsupported_lang`**，
  `allowed=["en","ja","ko","zh"]`；仓库没有可信简繁字表，也**没有**用翻译模型
  冒充字形转换；待字表落地后再支持（见 issue `#328` 评论）。

## 相关

- 会中字幕：`docs/BILINGUAL-CAPTIONS.md`、`server/translate_routes.py`。
- 纪要存储与解析：`host/minutes/store.py`、`server/host_routes.py`。
- 回归：`tests/test_minutes_lang_routes.py`、`tests/test_minutes_translation_browser.py`。
- 公开分享同款参数：`GET /api/public/minutes/{token}?lang=`（复用本模块的
  语言/翻译实现，另有限次与缓存命中口径）见 `docs/PUBLIC-MINUTES-LANG.md`。
