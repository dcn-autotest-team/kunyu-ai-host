# 历史列表读侧去重（#408，第二批合并迁移前置）

> 状态：**默认开启、纯读侧**（2026-12-16）。不删行、不 UPDATE、不改 schema；
> 生产库至今仍是 3189 行。第二批「同秒重复会议合并迁移」是独立的写库动作，
> 本修只负责让列表、分类、导出与分页先看到折叠后的结果。

## 1. 接口与回滚开关

```
GET /api/history/meetings[...]                 # 默认折叠
GET /api/history/meetings?format=csv[...]      # 导出同样折叠（表头不变）
GET /api/history/meetings/<meeting_key>        # 单场深链：不变
```

| 环境变量 | 行为 |
|---|---|
| `KUNYU_HISTORY_DEDUPE` 未设置 / `1` / `true` / 其他值 | 折叠（默认） |
| `KUNYU_HISTORY_DEDUPE=0`（兼容 `false`/`no`/`off`，不区分大小写） | 恢复修前逐行行为 |

开关在每次请求读取：进程环境已更新时立即生效；`.env`/systemd 改动仍按常规重启。
`0` 回退路径是修前原代码（SQL 分页、无折叠字段），不是“近似旧行为”。

## 2. 分组键

```
(meeting_id, normalize_window(started_at, ended_at, created_at) 的 UTC 秒)
```

- `normalize_window()` 是 #435 的读侧时间口径：带偏移按原文；无偏移旧行按 CST；
  旧混排行（`started_at` 为 UTC 墙钟、`ended_at` 为 CST 墙钟）一次性推断。
  因此 `2026-12-08T01:04:26` 与 `2026-12-08T09:04:26` 会归到同一 UTC 秒。
- 与写入侧 #527 的秒级幂等键同口径（`meeting_id` + `started_at` 秒，容差 <1s）；
  本修不改写入侧。
- **空 `meeting_id` 不折叠**：脚本/测试会共用空值，不携带客户端身份（与 #527
  一致），按 `meeting_key` 各自成行。
- `started_at` 缺失或不可解析的行不折叠（无法证明是同一场运行）。
- `q`/`date` 先按 SQL 过滤再折叠，`duplicate_rows` 是**本次查询命中的组内行数**；
  同一个历史双行若只有一行命中筛选词，列表按单行返回（不给 `duplicate_rows`）。

## 3. 代表行（keeper）规则

逐行打分，取最大者；同样内容再按后一项兜底：

```
有纪要（minutes_docs.markdown 长度 > 0，即列表 has_minutes）
> minutes_turns 行数
> minutes_items 行数
> minutes_summaries 行数
> meeting_director 有行
> session_dir 非空（“有目录”）
> updated_at（UTC epoch，大者优先）
> rowid（小者优先，最早登记）
```

- “同 id 异文保留最全那份”：产物更多的行一定胜出；有纪要的一方必为主行。
- 生产快照中有 5 组是旧“超时收口僵尸行”与正常行同 `meeting_id`、同开始秒但
  `ended_at` 相差数小时：折叠键不看 `ended_at`，代表行按有纪要/产物选中正常行。
- 组内顺序沿用 SQL 排序（开始时间倒序、`meeting_key` 倒序）；代表行替换组内
  第一行出现位置，`total` 与分页都按折叠后的场次数。

## 4. 响应字段

| 字段 | 条件 | 语义 |
|---|---|---|
| `duplicate_rows` | 组内行数 > 1 时给 | 本次查询折叠了几行（快照全部为 2） |
| `alternate_title` | 仅当组内其它行有**不同且非空**的展示标题 | 字符串数组：去重后的其它展示标题；无差异则整个字段省略 |

- `alternate_title` 只给标题差异（`title` 库值 → 注册表标题 → 议程首项，与列表
  同口径），**不暴露** `meeting_key`、`meeting_id` 差异或内部 id。
- 代表行以外的真实行仍可通过 `GET /api/history/meetings/<被折叠的 meeting_key>`
  直达（见 §6）。

## 5. 计数、分页、分类、导出

- `total` = 折叠后的场次数；`limit`/`offset` 作用于折叠后列表。
- `kind=test|official` 与 `host` 过滤发生在折叠之后、按代表行判定（分类依赖
  展示标题与注册表，先折叠可避免同场两行落进不同分类）。
- CSV 与 JSON 列表用同一折叠结果；`X-Kunyu-Export-Rows` 是折叠后的行数。
  CSV 表头保持修前九列不变（不新增 duplicate 列）。
- `limit=0` 仍表示取上限 200；`total` 不受 `limit` 影响。

## 6. 单场深链不变

`GET /api/history/meetings/<id>` 的解析顺序、409 `ambiguous_instance_id`、
404 `minutes_not_found`、字段与截断规则全部未改：

- 先按 `meeting_key` 精确命中（运行唯一键），命中即返回该**真实行**，不经过
  列表折叠；被折叠掉的 key 照常可读自己的纪要。
- 未命中再按 `meeting_id`：恰好一场才返回，≥2 场 409 带候选 key。
- 快照验证：501 组 1002 个 `meeting_key` 的详情响应 sha256 与修前逐一相同。

## 7. 与 #408 第二批（合并迁移）的关系

- 本修**不动库**：不 DELETE、不 UPDATE、不建表/索引；`KUNYU_HISTORY_DEDUPE=0`
  可完全回到修前读法。
- 第二批迁移（方案见 `deploy/docs/OPS-408-PHASE2-20261216.md`）负责物理合并
  同秒双行、迁移 turns/items/summaries/director；执行后列表折叠自动变成无操作
  （组内只剩 1 行），无需再改本修。
- 写入侧 #527 已阻止新产生“同 `meeting_id`、同开始秒”的注册行；本修只处理
  存量双行的展示，不替代迁移。
- 第二批 K2 键是 `(meeting_id, 归一化 started_at, 归一化 ended_at)`；本修按
  #408 与 #527 口径只看 `started_at`，因此生产快照多折叠 5 组旧混排/超时收口
  对（496 → 501），代表行均为带纪要/产物的真实行。

## 8. 只读快照验证（2026-12-16）

只读快照：150 `meeting_host/minutes/meetings.db`（`mode=ro` + backup API）→
`/tmp/k408-readside-20261216T145951Z/meetings.db`，sha256
`01064b8cdaacb46fcaf9e39e598cfb4fd7cedefb8fc2034ffbfe80ab4dd23ba2`，
源文件导出前后 sha256 相同（`19c7fce13e4d0a6689c6a40ab8bb9434eeaf92f39b59e3a78e048982cf970ff5`），
integrity `ok`。3189 行；本地以同一快照启动历史接口（注册表用 150 只读副本）。

| 场景 | 修前 | 折叠后 |
|---|---:|---:|
| 默认列表 `total` | 3189 | **2688** |
| 默认首屏 50 行 | 42 场（8 组重复，17 行） | **50 场，0 重复**（11 行带 `duplicate_rows`） |
| `limit=200` | 3189 / 200 行 | 2688 / 200 行 |
| `q=同步测试` | 7 | 7（响应 sha256 与修前相同，无重复组） |
| `kind=test` | 3132 | **2631** |
| `kind=official` | 57 | 57 |
| `format=csv` 行数 | 3189 | **2688** |
| 折叠组 | — | 501 组 × 2 行，1002 行 |

- 代表行与独立复算的规则逐组一致；`duplicate_rows=2` 恰 501 项；`alternate_title`
  恰 495 项（501 组里 6 组标题相同）。
- 响应中不存在重复的 `(instance_id, started_at)`；501 个被折叠 `meeting_key`
  不出现在列表 JSON 中。
- 1002 个 `meeting_key` 的详情响应 sha256 修前/修后全部相同；
  `KUNYU_HISTORY_DEDUPE=0` 时 8 个列表/CSV 响应与 1002 个详情响应的 sha256
  与修前逐一相同。

回归：`tests.test_history_routes`（37 个用例，含默认折叠、开关回退、代表行各档、
`alternate_title` 有无、深链可达、分页/分类/q、CSV、空 `meeting_id` 不折叠）。
