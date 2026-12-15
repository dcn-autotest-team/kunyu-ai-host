# 拒答问题台账（#344）

拒答文案承诺「我先记下来，会后确认」；本文件记录它落到哪里、怎么读、
怎么回滚。

## 存什么

同一 meetings.db（`meeting_host/minutes/meetings.db`，`MEETING_DB` 可覆盖）
新增只追加表：

```sql
CREATE TABLE kb_open_questions (
    id              TEXT PRIMARY KEY,      -- oq- + sha1(meeting_id \x01 norm_question)[:12]
    meeting_id      TEXT NOT NULL,         -- 客户端 meeting_id（/api/kb/ask 的键）
    question        TEXT NOT NULL,         -- 原始问题（首条，≤500 字）
    norm_question   TEXT NOT NULL,         -- NFKC + casefold + 合并空白 + 去尾部标点
    refused_reason  TEXT NOT NULL,         -- no_kb_hit | low_confidence | llm_error
    citations_json  TEXT,                  -- 拒答时已有的引用（可为 NULL）
    created_at      TEXT NOT NULL,         -- 首次拒答时间（ISO 本地）
    last_refused_at TEXT NOT NULL,         -- 最近一次拒答时间
    hit_count       INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX idx_kb_open_questions_scope ON kb_open_questions (meeting_id, created_at);
```

写入点在 `/api/kb/ask`：`answer_with_kb` 返回 `refused=True` 后，按
`meeting_id + norm_question` UPSERT；重复拒答只累加 `hit_count`，不新增行。

不记录两种瞬时状态：`build_in_progress`（资料还在解析）与
`index_not_built`（索引没建）。它们的文案是「等建好再问」，没有承诺记录，
`host/brain.py` 也明确不把 `build_in_progress` 算作资料缺口。

`refused_reason` 由现有分支映射：

| answer error | reason |
| --- | --- |
| `no_evidence` | `no_kb_hit` |
| `unsupported_number` / `uncited_number_claim` | `low_confidence` |
| LLM 异常 / `empty_llm` / `empty_answer` | `llm_error` |
| 无 error，模型说「资料里没有」 | `no_kb_hit` |
| 无 error，模型没带引用 | `low_confidence` |

写入失败（例如 SQLite 锁超时）只记日志，**不改变回答**：拒答文本照常返回，
不会因为台账写失败改成能答或 500。

## 怎么读

`GET /api/kb/open-questions?meeting_id=<id>&reason=<enum>&limit=<1-500>`，
鉴权沿用统一中间件的 `/api/` 前缀。

- `meeting_id` 必填；缺失或非法 → 400。
- `reason` 可选；非法枚举 → 400。
- 不存在的 meeting_id → 200 + 空列表（不伪造、不 500）。
- 返回字段：`id`、`meeting_id`、`question`、`refused_reason`、
  `reason_label`、`created_at`、`last_refused_at`、`hit_count`、
  `citations`（无引用时 `[]`）；顶层 `total`（问题条数）、
  `total_hits`（含重复命中次数）、`reason_labels`。
- 页面展示建议：`total` 做「本场 N 个问题资料未覆盖」角标，展开每行显示
  `question` + `reason_label` + `hit_count`；`created_at` 用本地时间。

## 迁移与回滚

- 新增：仅一张表 + 一个索引，`CREATE TABLE/INDEX IF NOT EXISTS`，由
  `host/kb/pack_db.py::_db()` 在首次访问 DB 时执行。老库不删列、不改行。
- 老数据怎么读：本表从空开始，`kb_queries`、`kb_memories`、`kb_chunks` 的
  历史数据语义不变；旧代码仍能读同一 DB 的其他表。
- 回滚一条命令：

  ```bash
  python3 -c "import sqlite3; c=sqlite3.connect('meeting_host/minutes/meetings.db'); c.execute('DROP TABLE IF EXISTS kb_open_questions'); c.commit()"
  ```

  SQLite 会随表一起删除 `idx_kb_open_questions_scope`。
- 失败不静默空表：建表在 `_db()` 的 `executescript` 里执行，失败直接抛；
  查询接口返回 500，不会把「没有表」当成空列表。写入失败只影响台账并记
  ERROR 日志，回答照常返回。
- `_INITED` 是进程内缓存；升级代码后需重启应用（正常发布本来就会重启）
  才会在新 DB 上建表。
