# 会议记忆（#332）— 写侧、两路召回、软删与开关

> 状态：开发完成，待发布评审。本机验证只跑 `KB_PROVIDER=local`；`openviking` 路径**未验证**。
> 基线 `origin/main` = `16893913`（#333 已合）。实现范围：`host/kb/*` + 新 `server/kb_memory_routes.py`（`server/routes.py` 只加注册块）。

## 1. 数据契约

每条会议记忆至少包含（与 `/api/kb/brief` 的读法同一套字段命名）：

| 字段 | 含义 |
|---|---|
| `meeting_id` | 客户端/项目作用域（同一客户跨场复用，也是召回范围） |
| `meeting_key` | 单场运行的会话目录名（去重/溯源） |
| `created_at` | 会议结束时间（ISO，brief 可读） |
| `kind` | `conclusion` / `todo` / `risk` / `unconfirmed` / `qa` |
| `owner` | 负责人，可空（`待确认` 归一为空） |
| `source_quote` | 原句出处（同一条纪要 evidence 的 quote；问答为原问题） |
| `text` | 正文，≤500 字；问答为答复 |
| `question` / `answer` / `cited_docs` | 仅问答条目；`cited_docs` 为 `[{title, section}]` |

另有内部字段：`id`（`mem-<sha1 12>`）、`meeting_title`、`deleted_at`（软删标记）、`active`（列表派生）。

纪要类型映射：`decision→conclusion`、`action→todo`、`risk/issue→risk`、`open_question→unconfirmed`。
**不写草稿**：`status="disputed"` 的条目跳过；问答只收 `verified=true` 且 `refused=false` 的 `/api/kb/ask` 记录。
**不写录音/转写原文**：只保留一条 `source_quote`，不落 L0 turns / 纪要 Markdown。

## 2. 存储与迁移

同一 `meetings.db` 增加：

- `kb_memories`：条目主表（索引：`meeting_id+created_at`、`meeting_key`；主键 `id`）。
- `kb_memory_ingests`：每场会一次写入状态/计数（`status`、`entry_count`、`truncated_entries`、`truncated_chars`、`qa_count`、`attempts`、`error`），防止重复沉淀。
- `kb_chunks` 追加两列：`source TEXT NOT NULL DEFAULT 'pack'`、`meeting_key TEXT NOT NULL DEFAULT ''`；源分区 `pack|memory`，memory 块 idx 从 `1000000` 起，避开原 `PRIMARY KEY (meeting_id, idx)`。

迁移是**只追加**：`host/kb/pack_db.py:_db()` 在首次访问时 `CREATE TABLE IF NOT EXISTS` + `PRAGMA table_info(kb_chunks)` 缺列才 `ALTER TABLE ... ADD COLUMN`。老库的 pack 块默认 `source='pack'`，旧读取路径不变；迁移失败直接抛出（status/build 返回错误并记日志），**不会**建空表后假装成功。

老数据读取：`kb_packs`/`kb_chunks` 原列保留；`load_chunks(include_memory=False)`（克隆资料包）只取 `source='pack'`。

回滚：
- 代码：`git revert <本 PR 合并提交>` 后推送，150 由 `kunyu-git-sync.timer` 自动拉取；新增表/列可留在库中，旧代码忽略它们。
- 彻底删除记忆数据（**破坏性，仅确认不要时**）：
  `sqlite3 meeting_host/minutes/meetings.db "DROP TABLE IF EXISTS kb_memories; DROP TABLE IF EXISTS kb_memory_ingests;"`
  `source`/`meeting_key` 两列留在 `kb_chunks`，旧代码不读取，无需重建表。

## 3. 写入链路（复用 queue_build）

`LocalPackProvider.build(..., source="memory", meeting_key=<closed run>)` 复用与资料包相同的 `_lock_for` / `_run_queued_build` / `_invalidate` 管线：

1. 读 `meetings`（必须 `status='closed'`）+ `minutes_docs.doc_json`；
2. 过滤 `disputed`，映射 kind，截断 `text`/`question`/`answer`/`source_quote` 到 500；
3. 单场最多 30 条：多余条目丢弃并计数（`truncated_entries` / `truncated_chars` 写入 `kb_memory_ingests`）；
4. 幂等插入 `kb_memories`（`ON CONFLICT(id) DO NOTHING`，已软删的 id 不会被复活）；
5. 用**全部 active 条目**重写该 `meeting_id` 的 memory 分区块（`kb_chunks.source='memory'`），再 bump `kb_packs.updated_at`（索引 stamp）并清缓存。

触发：`provider.status(meeting_id)` 与 `provider.retrieve(...)` 会调用 `_maybe_ingest_closed`（每 `KB_MEMORY_INGEST_THROTTLE_S=5` 秒最多扫一次）。会议关闭时 `brain.status()` 会走 `provider.status()`，因此关闭响应内即完成沉淀；失败写 `kb_memory_ingests.status='error'`（最多重试 3 次），不吞异常。

已结束但没有纪要（崩溃收口）的会记 `status='skipped', error='no_minutes'`，不再重试。

**发布后首次回填**：开关默认开启；上线后第一次 `provider.status()` 或 `retrieve()` 会对该 `meeting_id` 下已关闭且有纪要的旧会议补沉淀（每次最多 3 场，5 秒节流）。不想补历史，先在 `.env` 设 `KB_MEMORY_INGEST=0` 再启动，确认后再打开。

## 4. 两路召回

同一个 BM25 索引里按 `source` 分区打分：

- 资料包：`source='pack'`，沿用原 top_k / max_chars；
- 会议记忆：`source='memory'`，独立预算 `KB_MEMORY_TOP_K=2`、`KB_MEMORY_EVIDENCE_CHARS=600`；普通问法走 BM25，命中后 `Evidence.source='memory'`；
- **复盘问法**（`上次|上一场|之前|历史|回顾…`）：BM25 跨不过“上次定了什么 → 上周确定采用方案B”的零 bigram，改由 `memory.recap_rows()` 返回**最近一场**同 `meeting_id` 的有效条目（按 `定了/决定/结论`、`待办`、`风险`、`待确认` 意图选 kind；同 kind 无命中时回退全部 kind）。
- `host/kb/relevance.py` 对 memory 命中跳过字段级证据门（BM25 置信度 + recap 已先过一轮），否则自然问法会被误拒。

来源标注：`Evidence.title = 会议记忆 · <YYYY-MM-DD> · <会议标题|上一场会议>`，`section=结论/待办/…`；memory 引用于 `as_citation()` 额外带 `source/memory_id/meeting_key/meeting_title/created_at/text`，其中 `text` 含原句，满足“引用里写明哪场会、哪一句”。

跨客户隔离：召回只用当前 `meeting_id`；不同 `meeting_id` 的 `kb_memories` 不会进入该索引。

## 5. 软删 / 恢复 / 开关

- 软删：`deleted_at=now`；随后重写该 `meeting_id` 的 memory 分区块（被删条目不再进 `load_chunks`），并清索引/查询缓存。**两路召回都查不到**（资料包分区本来就不含记忆，memory 分区已重写）。
- 恢复：`deleted_at=NULL`，同样重写分区；重复删/恢复是幂等 no-op。
- `KB_MEMORY_INGEST=0`：`kb_memory.enabled()` 在调用时读取；`status/retrieve` 跳过 ingestion，memory 分区块不参与打分。**不执行任何删除**；`kb_memories` 行保持原样（管理列表 `counts` 可证）。

## 6. 管理接口（`server/kb_memory_routes.py`）

鉴权沿用全局 `control_auth_middleware`（`/api/` 前缀已受保护，本模块不新增 401/403 规则；未配令牌时与既有内网演示行为一致）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/kb/memory?meeting_id=&include_deleted=1&limit=200` | 列表；`counts{active,deleted}`、`ingests[]`、`memory_enabled`；`active` 区分有效/已失效 |
| POST | `/api/kb/memory/delete` `{id}` 或 `{meeting_id}` | 软删；不存在 → 404；重复 → 200 `changed=false` |
| POST | `/api/kb/memory/restore` `{id}` 或 `{meeting_id}` | 恢复；语义同上 |
| POST | `/api/kb/memory/entries` `{meeting_id, entries[], meeting_key?, meeting_title?}` | 结构化写入（运维/测试路径）；缺 `meeting_id`、非法 `kind`、空 `text` → 400；`KB_MEMORY_INGEST=0` → 409 |

`id` 由 `mem-<12 hex>` 构成；非该格式的 id → 400。后端无 memory 能力（`openviking`）→ 501。

## 7. 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `KB_MEMORY_INGEST` | `1` | `0/false/off/no/disabled` 停写 + 停召回，不删数据 |
| `KB_MEMORY_TOP_K` | `2` | 记忆分区每次最多返回条数（1–6） |
| `KB_MEMORY_EVIDENCE_CHARS` | `600` | 记忆分区字符预算（120–1500） |
| `KB_MEMORY_INGEST_THROTTLE_S` | `5` | `status/retrieve` 扫描待沉淀会议的间隔（≥1 秒） |

## 8. 验证

```bash
python -m unittest tests.kb.test_meeting_memory -v          # 写侧/两路召回/软删/开关/迁移/隔离
python -m unittest tests.test_kb_memory_routes -v           # HTTP 400/404/幂等/401/501/brief 兼容
python tests/tools/kb_memory_evidence.py                    # 打印落库原文 + 引用 + 开关证据
python scripts/rules_gate.py
```

`tests/tools/kb_memory_evidence.py` 在临时 `MEETING_DB` 上跑，不触碰 150/8010/OpenViking，输出 A–E 五段真实 SQL/检索结果，末行 `RESULT: PASS`。

未验证/已知边界：

1. **openviking**：本机只有 `local_pack` 可跑，OpenViking 需要远端服务；本 PR 未连 `127.0.0.1:1933`/远端，openviking 的 memory 管理路径返回 501，召回路径也未验证。
2. **live ASR 问答对**：`host_log` 只存主持人的答复与 citations，不存问题；自动沉淀只收 `/api/kb/ask` 的 `verified` 问答。要沉淀现场问答，需要在 brain 侧记录问题—答复对（本 PR 白名单外，未改）。
3. 会议关闭后再“结束并出纪要”重写纪要时，不会重新沉淀（避免复活已删条目）；修正入口是管理接口的软删/恢复 + 结构化写入。
4. 召回范围用 `meeting_id`（仓库没有项目/标签字段），同客户不串场；如未来新增项目/标签，需要扩展 `kb_memories` 的 scope 列与召回键。
