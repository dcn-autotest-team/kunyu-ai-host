# 公开分享纪要译文（`GET /api/public/minutes/{token}?lang=`，#328）

## 路径选择与理由

选 **`GET /api/public/minutes/{token}?lang=en|ja|ko|zh`**，不新增
`/lang` 子路径：

- 现有公开路由已经是单场 `{token}` 的 GET，带一个只影响正文的 query 参数
  是同一资源的内容协商，不需要第二个 URI；
- 已经发出去的分享链接/二维码保持原样，页面只需在切语言时加 `?lang=`，
  与 `after-meeting.html` 对 `/api/host/minutes?meeting_id=&lang=` 的调用习惯一致；
- 实现为**最内层中间件**（`server/public_minutes_lang_routes.py`）：无 `lang`
  时把请求原样交给现有 handler，所以 token 校验、404/410/503 文案、访问
  登记全部由 `server/host_routes.py` 的 `public_minutes` 继续负责，**不读**
  `KUNYU_CONTROL_TOKEN`，也不复制 token 解析逻辑。

登记只有一处：`server/routes.py` 追加 `setup_public_minutes_lang_routes(app)`
（try/except + 启动日志）。

## 响应

- **不传 `lang`**：与 `origin/main` 同请求正文 **sha256 逐字节一致**（中间件
  在 `"lang" not in request.query` 时直接放行）。
- **`lang=zh`**：`data.md`/`data.markdown` 为原文；`data.lang="zh"`、
  `data.translation_unavailable=false`；不发起翻译、不占配额。
- **`lang=en` / `ja` / `ko`**：HTTP 200 公开信封
  （`ok/code/data.meeting/markdown/closed_at/generated_at` 保留），并补：

```json
{"data": {
  "md": "本次语言的正文（与 data.markdown 同值）",
  "lang": "en",
  "translation_unavailable": false,
  "translated": 12, "total": 12, "attempted": 12,
  "truncated": false, "cached": 0, "paragraphs": 9,
  "elapsed_ms": 812.4
}}
```

  `data.md` 与 `/api/host/minutes?lang=` 同名；`data.markdown` 保留公开页面
  一直在读的字段，两者都是**本次语言**的正文。
- **`zh-Hans` / `zh-Hant` 及其别名（`zh-CN`/`zh-TW`…）和其它值**：HTTP 400，
  body 与 `/api/host/minutes?lang=` **同一个实现**
  （`{"code":"unsupported_lang","message":"…","allowed":["en","ja","ko","zh"]}`）；
  发生在 handler/翻译引擎之前，零翻译调用。
- **失效/过期 token**：沿用现有语义——HTTP 404，
  `{"ok":false,"code":"invalid_token","error":{"code":"invalid_token"},
  "message":"链接无效或已过期"}`。
- **已撤销 token**：HTTP 410，
  `{"ok":false,"code":"share_revoked","error":{"code":"share_revoked"},
  "message":"链接已失效，请联系主持人重新获取"}`。
  带 `lang` 时错误响应原样返回，不翻译、不计数。
- **翻译不可用/超时**：HTTP **200**，`data.md` 保持原文，
  `data.translation_unavailable=true`；失败原因只写日志
  （`[MINUTES-LANG] … 首位原因=…`），不写响应、不 500。

## 翻译复用

切分、段落/单元上限、3s 超时、并发 2、缓存、降级全部调用
`server/minutes_lang_routes.py`（`resolve_lang`、`_unsupported`、
`_translate_markdown`、`_engine`），本模块不造第二套；口径见
`docs/MINUTES-LANG.md`。

## 防刷（阈值写死，不读环境变量）

- 键：`token + meeting_id`（同一条分享链接的同一场会议；跨语言共用）。
- **每分钟 ≤10 次、每小时 ≤100 次**（滑动窗口：最近 60s/3600s 内已计入的
  cache-miss 请求数）。
- 超限：HTTP **429**，
  `{"ok":false,"code":"rate_limited","message":"请求过于频繁，请稍后再试",
  "retry_after_seconds":N,"error":{…}}`，并同时发 `Retry-After: N`。
- **失败请求不计入**：400/404/403/410/503、token 无效/过期在 200 之前返回，
  不进入计数器。
- **缓存命中不耗配额**：一次请求的全部翻译单元都命中
  `host/translate.py` 缓存（`attempted>0 且 cached>=attempted`）时，只累加
  进程内 `cache_hits_total` 并写 `[PUBLIC-MINUTES-LANG] cache hit` 日志，不计
  分钟/小时配额；
  `lang=zh` 或没有可翻译单元同样不计数。
- **先预占再翻译**：可能调用 LLM 的请求在排队/翻译前原子预占一次配额，
  超限立即 429（不执行任何翻译调用）；整批缓存快照直接出结果（即使随后
  缓存被清空也不回落 LLM），全缓存命中/取消/提交失败会退还预占；同一时间
  跨 key 只有一个公开翻译任务进入共享 `_JOB_POOL`，并有整体超时，超时/
  断连直到物理任务结束才释放任务槽。
  为避免把合法缓存命中误伤成 429，只读 handler（含分享访问统计）仍在
  配额预占之前执行；也就是说 **429 请求可能已经执行了一次只读 handler**，
  配额只约束翻译成本，不改变分享访问统计的现有语义。
- 计数器**不落盘**（`OrderedDict` + `deque`，键数上限 4096，按最久未用淘汰）。
  **单进程现实**：8010 今天是单进程 `kunyu-app.service`，进程内计数可接受；
  限制是——**多实例部署会各自计数**（总配额 = 实例数 × 阈值），
  **进程重启后配额重置**。出现多副本/多机部署，或需要跨重启保持配额时，
  才把 `RateLimiter` 换成共享存储（Redis 等）；在此之前不引入外部依赖。

## 验证

- 回归：`python -m unittest tests.test_public_minutes_lang_routes -v`
  （21 用例：en/zh/简繁 400、过期 404 与撤销 410 文案对齐、11 次 429、
  推进时钟/换 token 恢复、缓存命中不计配额、整批缓存快照与缓存失效窗口、
  部分命中不绕额、400/404 不计数、取消/提交失败退款、单公开任务槽与超时、
  翻译不可达 200 降级、无 `lang` 与基线 app sha256 一致）。
- 真实翻译：指向本机 Magpie（`CAPTION_TRANSLATE_BASE_URL` 或
  `MAGPIE_BASE_URL`）请求 `?lang=en`，检查 `data.md` 与
  `translation_unavailable=false`；首次耗时与缓存命中耗时见
  `docs/MINUTES-LANG.md`「调用方须知」。

## 相关

- 语言契约与翻译口径：`docs/MINUTES-LANG.md`、`server/minutes_lang_routes.py`。
- token/撤销与登记：`server/share_token.py`、`server/share_registry.py`、
  `server/host_routes.py` 的 `public_minutes`。
- 页面：`web/after-meeting.html`（#461 的语言切换仍精确调用
  `/api/host/minutes?lang=`，公开链接默认中文）。
