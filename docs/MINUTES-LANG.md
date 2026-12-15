# 会后双语纪要接口（`GET /api/host/minutes?lang=`，#328 后半）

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
- 同一行有多块时，任一块失败就整行保留原文，避免半句混排。
- 部分失败（例如只有几行超时）：成功的行照常替换，失败的行保留原文；
  只有**本次尝试的单元全部失败**才标 `translation_unavailable=true`，不把部分
  成功说成整体不可用。

## 调用方须知

- **首次翻译耗时**：带 `lang` 且缓存未命中时，本次响应明显更慢——实测 33 段
  **19.121s**（真实 Magpie，单次 3s、并发 2）；命中缓存再请求 **0.009s**。
  这只在传 `lang` 时发生，不传 `lang` 的请求不受影响（中间件原样放行）；
  页面切语言时应显示加载态，不要按普通 GET 的超时处理。
- **`data.md` 是混合语义**：`translation_unavailable=true` 只表示“有段落未译”，
  `data.md` 可能是「**部分译文 + 原文**」，**不是全译文**；`truncated=true`
  同样表示部分译文（超段落/单元上限）。页面只有在 `translation_unavailable=false`
  **且** `truncated=false` 时才可当全译文展示/导出，否则应标“部分译文”
  （表格/代码围栏按设计保持原文；当前实现里全部尝试失败时 `md` 就是原文）。
- **简繁**：`zh-Hans` / `zh-Hant` 返回 **400 `unsupported_lang`**，
  `allowed=["en","ja","ko","zh"]`；仓库没有可信简繁字表，也**没有**用翻译模型
  冒充字形转换；待字表落地后再支持（见 issue `#328` 评论）。

## 相关

- 会中字幕：`docs/BILINGUAL-CAPTIONS.md`、`server/translate_routes.py`。
- 纪要存储与解析：`host/minutes/store.py`、`server/host_routes.py`。
- 回归：`tests/test_minutes_lang_routes.py`。
- 公开分享同款参数：`GET /api/public/minutes/{token}?lang=`（复用本模块的
  语言/翻译实现，另有限次与缓存命中口径）见 `docs/PUBLIC-MINUTES-LANG.md`。
