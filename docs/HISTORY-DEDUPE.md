# 历史列表读侧去重（#408，第二批合并迁移前置）

> 状态：**默认开启、纯读侧**（首版 2026-12-16，二修 2026-12-17）。不删行、
> 不 UPDATE、不改 schema；本修只负责让列表、分类、导出与分页看到折叠后的结果。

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

## 2. 分组键（2026-12-17 二修：±30s 聚类）

首版按「同 `meeting_id` + `started_at` 同 UTC 秒」折叠，生产上仍有同一场被
拆成相差 1–29s 的多行（QA 58eed10：3193 行中 5040 对同 id 行落在这个窗口），
于是二修把折叠键放宽成**聚类**，并加保护：

```
窗口:  同 meeting_id 且两条 started_at 相差 ≤30s（锚点=簇内最早行，簇跨度 ≤30s）
保护:  只有以下之一成立才并入同一簇，否则算先后两场、各自成行
       1) 两条 ended_at 都空（未结束，时长未知）
       2) 两条时长差 ≤5s
       3) 任一条 duration=0
       排除：两条都有非零时长且相差 >5s（连场会议）
```

- `normalize_window()` 是 #435 的读侧时间口径：带偏移按原文；无偏移旧行按 CST；
  旧混排行（`started_at` 为 UTC 墙钟、`ended_at` 为 CST 墙钟）一次性推断。
- 聚类逐行并入「锚点 30s 内、且与簇内**每一行**都满足保护」的簇：批量脚本
  每 20s 一场的连场行不会因链式漂移被一路并成一场；相邻差 1–29s 的同场双行
  正常合并。
- **空 `meeting_id` 不折叠**：脚本/测试会共用空值，不携带客户端身份（与 #527
  一致），按 `meeting_key` 各自成行。
- `started_at` 缺失或不可解析的行不折叠（无法证明是同一场运行）。
- `q`/`date` 先按 SQL 过滤再折叠，`duplicate_rows` 是**本次查询命中的簇内行数**；
  同一个历史双行若只有一行命中筛选词，列表按单行返回（不给 `duplicate_rows`）。
- 本修不改写入侧（#527 仍按秒级幂等键去重新行）。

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
- 生产快照里有旧“超时收口僵尸行”：折叠窗口/保护把它们与正常行分开或选中
  正常行作代表；本修不再看 `ended_at` 差异本身（只用于“是否都未结束”）。
- 组内顺序沿用 SQL 排序（开始时间倒序、`meeting_key` 倒序）；代表行替换所在
  簇第一行的出现位置，`total` 与分页都按聚类后的场次数。

## 4. 响应字段

| 字段 | 条件 | 语义 |
|---|---|---|
| `duplicate_rows` | 簇内行数 > 1 时给 | 本次查询折叠了几行（快照最大 10 行） |
| `alternate_title` | 仅当簇内其它行有**不同且非空**的库/注册表/议程标题 | 字符串数组：去重后的其它标题；无差异则整个字段省略 |
| `merged_into` | 簇内行数 > 1 时给 | 被并入行的可见信息数组（`title`/`started_at`/`ended_at`/`duration_seconds`/`state`），**不含** `meeting_key`、`instance_id` 或毫秒差 |
| `title`（列表/CSV） | 兜底条件见下 | 展示串；**深链详情仍返回库里原值**，库标题不写回 |

- 标题兜底（仅列表/CSV；`KUNYU_HISTORY_DEDUPE=0` 不走）：标题为空、UUID 形
  （`^[0-9a-f-]{32,}$`，不区分大小写）、≤2 字符且无中文、或纯 `a`（如 `aaa`）
  时显示 `未命名测试会议 · MM-DD HH:MM（N 行）`（时间取该场 `started_at` 的
  CST 墙钟，N = 簇内行数）。有真实标题（含 ≤2 字中文）不兜底。
- `alternate_title` 与 `merged_into.title` 用**未兜底**的真实展示标题，
  **不暴露** `meeting_key`、`meeting_id` 差异或内部 id。
- 代表行以外的真实行仍可通过 `GET /api/history/meetings/<被折叠的 meeting_key>`
  直达（见 §6）。

## 5. 计数、分页、分类、导出

- `total` = 聚类后的场次数；`limit`/`offset` 作用于聚类后列表。
- `kind=test|official` 与 `host` 过滤发生在聚类之后、按代表行判定（分类依赖
  展示标题与注册表，先折叠可避免同场两行落进不同分类）。
- CSV 与 JSON 列表用同一折叠结果；`X-Kunyu-Export-Rows` 是聚类后的行数，
  与 `limit=500` 响应的 `total`（表头另计）一致。CSV 表头保持修前九列不变。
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
  同秒双行、迁移 turns/items/summaries/director；执行后同秒折叠变成无操作。
- 迁移键仍是同秒窗口：迁移后仍可能留下 1–29s 漂移的同场行，二修的 ±30s 聚类
  负责把它们在列表里继续显示成一场。
- 写入侧 #527 已阻止新产生“同 `meeting_id`、同开始秒”的注册行；本修只处理
  存量多行的展示，不替代迁移，也不改 `ended_at` 本身。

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

## 9. 二修只读快照验证（2026-12-17）

只读快照：150 `meeting_host/minutes/meetings.db`（`mode=ro` + backup API）→
`meetings.db`，sha256 `79e1ef601941665140308e0e6a6bcfcabce21ae78e9764325d5394fdf3a208b5`；
源文件 sha256 `bf1395d40f121457f21111ef21969eef6fe6fc866cdff1364cc5874c0bcface3`
（导出前后一致）。**3193 行 / 103 个 `meeting_id`，状态全部 `closed`** →
`COUNT(status IN ('live','running')) = 0`（无真在跑的场次）。本地以同一快照启动
历史接口（注册表用 150 只读副本，23 条记录）。

| 场景 | 修前（d5cd54f） | 二修后 |
|---|---:|---:|
| 默认列表 `total` | 2692 | **1543** |
| 默认首屏 50 行 三元组（标题+开始+时长）重复数 | 0 | **0** |
| `limit=500` 响应 `total` / 行数 | 2692 / 200（上限 200） | **1543 / 200** |
| `format=csv` 数据行数 | 2692 | **1543**（= `total`） |
| `q=同步测试` | 7（sha256 `287c49a4…`） | 7（**同一 sha256**） |
| `kind=test` | 2633 | **1484** |
| `kind=official` | 59 | 59 |
| 聚类结果 | — | 1543 簇：600 单行 + 943 多行簇（2–10 行，2593 行） |

- 每簇行数之和 = 3193：`sum(duplicate_rows)=2593`，与 600 个单行合计正好覆盖全库。
- 3193 个 `meeting_key` 的详情响应 sha256 修前/修后**全部相同**（深链不变）。
- `KUNYU_HISTORY_DEDUPE=0` 时 10 个列表/CSV 响应 sha256 与修前**逐一相同**
  （含 `total`、首屏 50 行、CSV），标题兜底与 `merged_into` 都不出现。
- 抽查 10 个多行簇：代表行均为有纪要/产物/目录者，`merged_into` 列出被并入行的
  开始秒、时长与状态；首屏 50 行标题由 `a`/UUID 变为
  `未命名测试会议 · MM-DD HH:MM（N 行）` 或原议程标题。

回归：`tests.test_history_routes`（47 个用例，新增 ±30s 聚类、连场保护（同 id、
起点差 20s、时长 60s vs 120s 保留两条）、时长 ≤5s/0 时长/双未结束合并、
标题兜底（空/UUID/2 字非中文/纯 a/2 字中文不兜底）、`merged_into` 字段与
不泄露 key、深链原值、开关回退原样、`limit=500` 与 CSV 行数一致）。

回归：`tests.test_history_routes`（37 个用例，含默认折叠、开关回退、代表行各档、
`alternate_title` 有无、深链可达、分页/分类/q、CSV、空 `meeting_id` 不折叠）。
