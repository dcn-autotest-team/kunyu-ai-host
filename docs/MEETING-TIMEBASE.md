# 会议时间口径（#435）

## 结论

- **库内 `meetings` 时间列一律 UTC，带显式偏移**（`2026-12-15T08:00:00+00:00`）：
  `started_at` / `ended_at` / `created_at` / `updated_at` 由
  `host/minutes/timebase.py::meeting_now_iso()` 与 `host/minutes/store.py::iso_time()`
  写入；后者把旧调用方传来的 CST naive 串按 `+08:00` 解释后再转 UTC。
- **展示层仍按 CST 墙钟**（`YYYY-MM-DDTHH:MM:SS`，无偏移），只在序列化处转换
  （`display_cst()`），不动存储值。
- **历史行不迁移、不批量 UPDATE**；读侧一次性推断，且从不写回。

## 历史行推断（只对无偏移的时间戳）

`host/minutes/timebase.py::normalize_window()`：

| 行类型 | 判定 | 解释 |
|---|---|---|
| 新行 | 时间戳带偏移（`+00:00`） | 权威，原样换算；**绝不再减 8 小时** |
| 旧行同源 | `started_at`、`ended_at`、`created_at` 都无偏移，且 `ended_at - created_at < 7h55m` | 都是服务 CST 墙钟，时长不变 |
| 旧混排行 | 都无偏移，`started_at` 与 `created_at` 差 ≤ 5 分钟，`ended_at - created_at ≥ 7h55m` | `started_at` 是测试进程 UTC 墙钟；`ended_at` 是服务 CST 墙钟 |

混排依据见 #408 的生产快照：`started_at=05:11:51`、`ended_at=13:16:21`，
接口算出 29070s，真实约 270s（差恰好 8 小时）。

**幂等机制**：显式标记 = 时间戳是否带偏移。新写入永远带偏移，所以无偏移的行
只可能是修复前的历史行；推断是纯函数、读取结果不写回，同一行读多少次结果恒定。

**已知边界**：修复前若真实会议 ≥ 7h55m，会被混排规则缩短 8 小时。会议主持场景
不存在这种时长；修复后写入带偏移，不再进入推断分支。

## SQL 侧

历史行的排序与 `date` 筛选不能再用字符串比较（CST 墙钟与 UTC 偏移混排会偏
8 小时）。`history_routes._ORDER` / `_where_clause`、`list_meetings` /
`list_minutes_docs` / `latest_minutes_doc`、归档与语音声纹的最近一场查询统一
使用 `sql_start_epoch()` / `sql_stamp_epoch()` / `sql_cst_date()`，常量与 Python
推断同源（`LEGACY_SHIFT_SECONDS`、`LEGACY_MIX_THRESHOLD_SECONDS`）。

## 影响面

- `GET /api/history/meetings` 的 `duration_seconds`、`started_at`/`ended_at` 展示、
  倒序与 `date` 筛选。
- `GET /api/host/minutes/list` 的 `duration_s`、目录排序与 `latest`。
- 会议归档文件名日期与 `meta.json` 起止时间。
- `talk/speaker labels` 的“最近一场”选择（按 `updated_at`）。

## 验证

```bash
python -m unittest tests.test_meeting_time tests.test_minutes_store_time \
  tests.test_history_routes tests.test_minutes_list_items \
  tests.test_minutes_reconcile tests.test_meeting_archive tests.test_public_minutes_share
python scripts/rules_gate.py --json
```
