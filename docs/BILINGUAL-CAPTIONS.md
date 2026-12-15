# 实时双语字幕：增量翻译 + 术语表锁定译法（#328 后端）

## 可用性结论

- 本仓库**没有专用机器翻译服务**：全仓没有 MT API，`翻译` 只出现在文案/纪要注释里。
- 但**LLM 现成可用**：主持问答、KB 应答、纪要抽取都走 OpenAI 兼容客户端，默认
  `MAGPIE_BASE_URL=http://127.0.0.1:3425/v1`（`host/brain.py`、`host/kb/answer.py`、
  `host/minutes/extractor.py`）。150 上的 3425 也是反向隧道回到工作站 Magpie → 141 DeepSeek。
- **依赖风险**：这条隧道依赖工作站与 Magpie 在线。工作站一断，150 上的翻译不可用，
  因此本实现必须**显式降级**：返回原文 + `translation_unavailable=true` + `reason`，
  不许静默、不许假装翻译成功。

## 接口契约

`POST /api/host/caption/translate`，JSON，≤12 KB，落在统一鉴权中间件后（与 `/api/host/*` 相同）。

请求：

```json
{
  "text": "鲲语是本次会议的主持人。",
  "lang": "en",
  "meeting_id": "可选；缺省取本进程正在开的会（vocab.active_meeting()）",
  "context": ["可选，最多 3 句前文，仅用于理解指代，不翻译"],
  "final": true
}
```

- `text`：必填，非空，≤1200 字；空白归一化（NFKC + 连续空白折叠）后参与缓存键。
- `lang`：必填，`en` / `ja` / `ko` / `zh-Hans` / `zh-Hant`；大小写不敏感，
  另接受 `zh`、`zh-CN`、`zh-TW` 别名。**非法 `lang` → 400**。
- `final`：默认 `true`。**只翻译定稿句**；`false` 直接返回
  `translation_unavailable=true, reason="partial_skipped"`，不发 LLM 请求。
- `context`：最多 3 句字符串，每句 ≤1200 字；超出 → 400。

成功响应（HTTP 200）：

```json
{"code": 0, "data": {
  "original": "鲲语是本次会议的主持人。",
  "translation": "Kunyu is the host of this meeting.",
  "lang": "en",
  "target_language": "English",
  "terms": [{"source": "鲲语", "term": "鲲语", "translation": "Kunyu"}],
  "terms_enforced": true,
  "cached": false,
  "translation_unavailable": false,
  "reason": "",
  "elapsed_ms": 812.4,
  "vocab_version": "1f0c…",
  "meeting_id": "default"
}}
```

降级响应仍是 HTTP 200：`translation` 为空、`translation_unavailable=true`，`reason` 为
`circuit_open` / `timeout` / `llm_error: …` / `empty_translation` / `meeting_cap` /
`partial_skipped` / `translation_disabled` / `busy` / `internal_error`。页面必须展示
「译文暂不可用」而不是空白，原文照出。

## 术语表锁定（复用 #324 词表）

- 生效词表 = `host/vocab.py` 的全局层 + 会级覆盖。
- 词条新增可选字段 `translations`：`{"en": "Kunyu", "ja": "…"}`，最多 5 种语言、每条 ≤64 字。
- 命中的词条（词条名或其 synonyms 出现在原文）连同「必须原样使用的译法」一起进提示；
  `zh-Hans`/`zh-Hant` 等标签直接作为提示目标。
- 返回后**校验译文文本**确实包含指定译法（大小写不敏感），不是“提示词里写了就算”。
  缺失时用更严格的提示重试一次，仍缺失则 `terms_enforced=false`（`reason="term_not_enforced"`），
  调用方能看到这一事实，不会静默成功。

## 缓存 / 去重

- 键 = 归一化原文 + 目标语言 + **词表版本**。词表版本是生效词表的 SHA-256 内容摘要
  （不是 JSON 的 `version: 1` 模式号），所以改任意词条后旧缓存全部不再命中，同一句会重新翻译。
- 进程内 LRU，默认 1000 条，`CAPTION_TRANSLATE_CACHE_SIZE` 可调。
- 同一句并发请求单飞：一个线程发请求，其余等待同一结果，不重复计费。
- 缓存命中 `cached=true`、`elapsed_ms=0.0`。

## 限流、超时与熔断

| 项 | 默认 | 环境变量 |
|---|---|---|
| 单句超时 | 3 s | `CAPTION_TRANSLATE_TIMEOUT` |
| 并发上限 | 2 | `CAPTION_TRANSLATE_CONCURRENCY` |
| 每场上限 | 200 句 | `CAPTION_TRANSLATE_MAX_PER_MEETING` |
| 连续失败熔断 | 3 次 | `CAPTION_TRANSLATE_CIRCUIT_FAILURES` |
| 熔断冷却 | 60 s | `CAPTION_TRANSLATE_CIRCUIT_COOLDOWN` |
| 总开关 | 开 | `CAPTION_TRANSLATE_ENABLED=0` |

- 每场第 201 句起直接 `translation_unavailable=true, reason="meeting_cap"`，**不再发请求**，
  计数见 `translation_circuit.capped_meetings`。
- 连续 3 次失败打开熔断；熔断期间原文照出、不发请求；60 s 后下一次调用是探测
  （状态 `probe`），成功关闭、失败重新计时。
- 熔断/限额/缓存状态在 `GET /api/host/status` 的 `translation_circuit` 字段可读：
  `{state, opened_at, open_for_s, failures, threshold, cooldown_s, open_count, last_error,
  requests, timeout_s, max_per_meeting, capped_meetings, cache:{entries,hits,misses}}`。
- 单句失败只影响该句，其它句继续。

## 页面接线（页面 owner 负责 `web/`）

1. 页面在收到 ASR `final`（现有舞台页 `caption` 消息已是 `final: true`）后调用本接口；
   不要对 partial/interim 调用。
2. 把返回的 `translation`、`lang`、`terms`、`translation_unavailable` 随 `caption` WS 消息回传；
   `server/show_state.add_caption` 已保留这些字段进 `/api/show/state` 的 `captions.recent`。
3. `translation_unavailable=true` 时显示「译文暂不可用」，原文仍显示。
4. 字幕条三档（原文/译文/双语）和 1440/375 布局属于页面切片。

## 验证与边界

- 本机真实 LLM 实测（3 段字幕、每段 5 次，`python tests/tools/caption_translate_live.py` 可复跑）：
  median 632.7 / 675.4 / 679.8 ms，p90 744.0 / 721.9 / 698.4 ms；术语命中段译文包含
  `Kunyu`；缓存命中 engine 0.0 ms / wall 0.19 ms；LLM 指向关闭端口时 200 +
  `translation_unavailable=true`（原文保留）；非法 `lang` 400；词表变更后同一句缓存未命中。
- 150 只读直调 3425 实测（3 段 × 3 次）：各段 median 580.2 / 734.8 / 742.4 ms，
  总体 median 734.8 ms、p90 749.7 ms；术语段 3/3 含 `Kunyu`。
- **未验证**：150 上本后端接口尚未部署（150 当前 `ffa599f9` 不含本分支）；150 数字依赖
  反向隧道回到工作站 Magpie，**隧道稳定性与断线比例需部署后实测**。断线时按上面的降级路径处理。
- 不翻译 interim/partial；每场 200 句上限防止单场打爆 3425。
