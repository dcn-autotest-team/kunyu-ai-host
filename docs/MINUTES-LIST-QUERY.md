# 纪要列表服务端筛选与 limit（#214）

> 状态：代码 + 测试完成，待发布（HOLD）。核对日期 2026-12-15。
> 改动范围：`server/host_routes.py`（仅 `GET /api/host/minutes/list` handler 与
> 解析/合并 helper）、`host/minutes/store.py`（新增只读查询函数）、
> `host/minutes/meeting_titles.py`（标题只读缓存）、`tests/test_minutes_list_filter_214.py`。
> **没有改 DB schema、没有加索引、没有动 `web/`**。

## 1. 接口契约（给页面线）

```
GET /api/host/minutes/list[?q=<筛选词>][&limit=<1..500>]
```

| 参数 | 缺省 | 语义 |
|---|---|---|
| `q` | 无 | 在 **标题 / 展示日期 / meeting_id** 三处做**字面子串**匹配；去首尾空白、转小写（SQLite `lower()` 只折 ASCII，中文不受影响）；空串或全空白等价“不带 q”；最多取前 200 字符参与匹配（与 `/api/history/meetings` 的 q 上限一致）。 |
| `limit` | 30 | 返回条数上限；允许 `1..500`。`501`/`0`/负数/非纯数字（`abc`、`1.5`、`1e2`）→ **400**，`message` 固定为 `limit 必须是 1–500 的整数`；空 `limit=` 等价缺省（响应与无参逐字节一致）。 |

- **不带 `q` 且不带 `limit`**：响应与修前逐字节一致（页面现有 `fetch('/api/host/minutes/list')` 不需要改）。
- **带 `q` 或 `limit` 任一个**：`data` 里**只多**一个 `total`：
  - `q` 路径：`total` = 匹配的纪要份数（按 `md_name` 去重），不受 `limit` 影响；
  - 仅 `limit` 路径：`total` = 库里真纪要总份数（按 `md_name` 去重）。
- 既有字段一个不动：`dir`、`items[]` 的 `meeting_id/title/status/file/mtime/time/date/clock/size/duration_s/agenda/latest`。
- 排序不变：结束时间 → 纪要生成时间 → 开始时间 → 更新时间（#435 口径），同一文件只留一份，首项 `latest=true`。
- `total` 与 `items.length` 可能不等：`limit` 截断、同 `md_name` 去重、或库标题为空的历史行（见 §3）都会让 `items` 更少。

错误响应（400）：

```json
{"code": "invalid", "message": "limit 必须是 1–500 的整数"}
```

**分页语义**：本接口没有 `offset`/游标。`limit` 只决定“最多发多少份”，要翻到第 500 份之外的旧纪要，用 `q` 按标题片段、日期（`YYYY-MM-DD`，兼容 `12-10` 这类片段）或 `meeting_id` 精确检索；单份正文的 `GET /api/host/minutes?file=` 深链不受影响。

**q 的边界**：只匹配上述三列；**不搜**议程（`agenda`）、`clock`/`time`、正文 Markdown、`status`、纪要正文。页面若把议程/时刻作为本地补充筛选项，需要自己在客户端保留。

## 2. SQL（筛选在 SQL 侧完成，不是先取 30 再内存过滤）

`q` 命中的全量行（**不带 LIMIT**，合并注册表标题命中后才切片）：

```sql
SELECT m.meeting_key, m.meeting_id, m.title, m.status, m.started_at, m.ended_at,
       m.updated_at, m.created_at, m.agenda_json, d.md_name,
       length(d.markdown) AS size, d.generated_at
FROM meetings m JOIN minutes_docs d ON d.meeting_key = m.meeting_key
WHERE d.md_name IS NOT NULL AND d.md_name <> '' AND TRIM(d.markdown) <> ''
  AND (instr(lower(m.title), ?) > 0
       OR instr(lower(m.meeting_id), ?) > 0
       OR instr(<STAMP_DATE>, ?) > 0)
ORDER BY <STAMP_EPOCH> DESC, m.meeting_key DESC
```

- `<STAMP_EPOCH>` = `host/minutes/store.py:_MINUTES_DOC_EPOCH`（与 `list_minutes_docs` 的
  `ORDER BY` 同一表达式；历史 CST 墙钟 −8h、带偏移按原文，见 #435）。
- `<STAMP_DATE>` = `date(<STAMP_EPOCH>, 'unixepoch', '+8 hours')`，与列目录项的
  `date` 字段同口径（CST `YYYY-MM-DD`）。
- 用 `instr(lower(col), ?)` 而不是 `LIKE`：用户输入里的 `%`/`_` 不是通配符；三个值全走
  SQLite 参数绑定（源码 `(needle, needle, needle)`），没有字符串拼接。

`limit` 只走原查询加 `LIMIT ?`（与修前同一个 SQL）；仅 `limit` 时另跑一条计数：

```sql
SELECT COUNT(DISTINCT d.md_name) AS n
FROM meetings m JOIN minutes_docs d ON d.meeting_key = m.meeting_key
WHERE d.md_name IS NOT NULL AND d.md_name <> '' AND TRIM(d.markdown) <> ''
```

历史空标题行的补查（`m.title = ''`，同一排序、无 LIMIT）：

```sql
... WHERE d.md_name IS NOT NULL AND d.md_name <> '' AND TRIM(d.markdown) <> ''
      AND m.title = ''
ORDER BY <STAMP_EPOCH> DESC, m.meeting_key DESC
```

## 3. 历史空标题行为什么要多查一次

`meetings.title` 在 #380 之前从未落库；列表里旧纪要的显示标题是**读会议注册表**
（`meeting_host/meetings/<meeting_id>.json`，按 `meeting_id` 只读合成）得来的。
如果 q 只查 `m.title`，这些旧行的可见标题就搜不到。处理：

1. SQL 先在标题/日期/meeting_id 上匹配；
2. 再取 `m.title = ''` 的历史行，按 `meeting_id` 批量读注册表标题，命中 q 的并入；
3. 两批按 `meeting_key` 去重，按同一时间口径倒序，截 `limit`，再合成短标题。

注册表标题读取加了可按 `(mtime_ns, size)` 失效的进程内缓存（`meeting_titles.py`，
上限 4096 条、满则清空），避免每次搜索重复读近 600 个 JSON；标题文件被改写后
mtime 变化，缓存自然失效。

## 4. 727 份库上的实测耗时

环境：Windows 10 本机，CPython 3.12.10，727 份真纪要 + 20 条无纪要行的本地副本；
**未连 150**（生产 Linux 数字未测）。每个用例取 5 次中位数（SQL 函数取 3 次）：

| 场景 | 中位耗时 | 返回 |
|---|---|---|
| SQL `list_minutes_docs(30)`（无参路径实际执行） | 3.6 ms | 30 行 |
| SQL `list_minutes_docs(500)` | 4.9 ms | 500 行 |
| SQL `find_minutes_docs("2026-12")` | 3.8 ms | 118 行 |
| SQL `untitled_minutes_docs()` | 5.5 ms | 697 行 |
| SQL `count_minutes_docs()` | 2.9 ms | 727 |
| `read_titles(598 ids)` 注册表标题（缓存冷/热） | 6.9 / 6.7 ms | 598 条 |
| handler 无参 | 4.9 ms | 30 条 |
| handler `?q=Alpha&limit=200`（进程内首次，文件冷） | 75.5 ms | 1 条（第 201 份） |
| handler `?q=Alpha&limit=200`（稳态） | 16.6 ms | 1 条（第 201 份） |
| handler `?q=历史会议&limit=200`（596 条命中，仅发 200） | 22.5 ms | 200 条 |
| handler `?limit=500`（含计数） | 20.5 ms | 500 条 |
| handler `?q=2026-11-20&limit=200` | 17.7 ms | 7 条 |

“进程内首次”的 75.5 ms 来自更早一次冷进程请求（首次读注册表、磁盘缓存冷）；稳态每请求约 17–23 ms，
无参路径 4.6 ms。若页面按每次输入实时请求，建议 250 ms 防抖（页面线的实现选择）。

## 5. 页面线接入建议（`web/` 本次不改）

- 保持现有无参调用；搜索框变化时改发
  `fetch('/api/host/minutes/list?q=' + encodeURIComponent(text) + '&limit=200')`；
- 用 `data.total` 显示“共 N 份命中”，用 `data.items.length` 判断是否被 `limit` 截断；
- 需要“加载更多”时把 `limit` 提高到 500（上限），或引导用日期/`meeting_id` 收窄；
- `q` 不覆盖议程/时刻，页面如仍需按议程筛选，保留本地二次过滤或另行提需求。
