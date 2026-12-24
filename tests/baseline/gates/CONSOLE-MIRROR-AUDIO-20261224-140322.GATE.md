# CONSOLE-MIRROR gate CONSOLE-MIRROR-AUDIO-20261224-140322

- status: **PASS**
- created: 2026-12-24T14:03:57.111617+00:00
- baseline: `tests/baseline/20261224_console_mirror/perf.json`

| check | status | detail |
|---|---|---|
| functional_regressions | PASS | [#408] 测试库隔离：MEETING_DB=/tmp/kunyu-test-db-1jb3kkeo/meetings.db（本次运行独立临时目录）；HOST_METRICS_DB=/tmp/kunyu-test-db-1jb3kkeo/metrics.db（本次运行独立临时目录）；KUNYU_DATA_ROOT=/tmp/kunyu-test-db-1j |
| functional_baseline | PASS | matrix=16 |
| protocol_invariants | PASS | viewer-only, no stage slot, display offer, teardown ok |
| perf_ready_ms | PASS | measured=181.75 max=969.55 center=169.55 |
| perf_heap_delta_mb | PASS | measured=2.72 max=22.717 center=2.717 |
| perf_nodes_delta | PASS | measured=481.0 max=1681.0 center=481.0 |
| perf_task_delta_ms_per_s | PASS | measured=12.2 max=128.228 center=8.228 |
| perf_long_tasks_delta | PASS | measured=0.0 max=5.0 center=0.0 |
| perf_requests_delta | PASS | measured=43.0 max=64.5 center=43.0 |
| perf_cycle_heap_mb | PASS | measured=6.619 max=26.628 center=6.628 |

## metrics

```json
{
  "ready_ms": 181.75,
  "heap_delta_mb": 2.72,
  "nodes_delta": 481.0,
  "task_delta_ms_per_s": 12.2,
  "long_tasks_delta": 0.0,
  "requests_delta": 43.0,
  "cycle_heap_mb": 6.619,
  "a_heap_mb": 1.235,
  "b_heap_mb": 3.955,
  "a_task_ms_per_s": 0.676,
  "b_task_ms_per_s": 12.876,
  "a_nodes": 6.0,
  "b_nodes": 487.0
}
```
