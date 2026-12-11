# API 性能数据与测试门禁（v1）

性能入库表示「测过」，不表示「已通过」。本门禁只管隔离应用的本地 API；**不代替** 150 上的 `scripts/optimization_gate.py`、E2E-A/B 或真实域名验收。它既不是业务 SQLite 迁移，也不对生产发请求。

## 哪些会拦，哪些还没有门禁

| 范围 | v1 |
|---|---|
| 本地 20 个 HTTP 操作 + 2 个 WebSocket 操作，各自 P50/P95 | 必测；WebSocket 分开计算首次消息与注入 PCM 首包，不代表真实音视频首帧 |
| 同一 fixture 整个 Python 进程的峰值 RSS | 必测；MiB，不是单接口内存，更不是整机/模型/浏览器内存 |
| 其余 129 个业务操作、冷/热 relay、会议注册表和带替代媒体的整场流程 | 不参加本门禁；即使有结果，也不能当作本门禁覆盖或通过 |
| 外网域名从开始到结束、150 模型/硬件、现场声音画面 | 本门没有该环境的基线；要求这些 scope 时返回 BLOCKED，不能用隔离测量补位 |

规则与接口清单：`local-api-v1.json`。历史 `docs/performance/20261211/api.json` 是单轮测量，可用于回顾，**不是**已批准的回归阈值，也不可复制三遍当独立轮次。P99 随报告保留供查看；每轮仅 30 个样本，不能据此建立可靠 P99 门禁。

## 在受控测试机建立基线（与后续候选使用相同机器/运行配置）

使用 Linux、相同 CPU/配额、同一 Python/aiohttp/Pillow 版本及负载策略。给这一组合设唯一且稳定的 `ENV_ID`，依赖、硬件或负载策略变更时换新标识并重新走评审。不要在业务会议目录、现场服务或共享时序不稳定的 CI runner 采集。归档数据库放在有持久化/备份的受控路径，勿覆盖或清空。以下均从本变更 checkout 执行（`TOOLS=$PWD`），`REF`/`CAND` 是两个干净的工作树：

```sh
TOOLS=$PWD
# REF：固定 5f620a671fb25e6be973b4da90590db459b81bec；CAND：将要测试的提交
test "$(git -C "$REF" rev-parse HEAD)" = 5f620a671fb25e6be973b4da90590db459b81bec || exit 2
CAND_SHA=$(git -C "$CAND" rev-parse HEAD) || exit 2
test -z "$(git -C "$REF" status --porcelain)" && test -z "$(git -C "$CAND" status --porcelain)" || exit 2
cmp "$REF/scripts/bench_api_fixture.py" "$CAND/scripts/bench_api_fixture.py" || exit 2
: "${DB:?性能台账绝对路径}" "${ENV_ID:?受控测试机标识}" "${OUT:?独立报告目录}" "${BATCH:?本批次唯一标识}"
set -eu
mkdir -p "$OUT"
for n in 1 2 3; do
    (cd "$REF" && python scripts/bench_api_fixture.py --samples 30) > "$OUT/ref-$n.json"
    python "$TOOLS/scripts/perf_result_store.py" record-api --db "$DB" --run-id "$BATCH-ref-$n" \
        --source-sha "$(git -C "$REF" rev-parse HEAD)" --environment-id "$ENV_ID" --report "$OUT/ref-$n.json"
done
python "$TOOLS/scripts/perf_regression_gate.py" propose --db "$DB" --scope local-api-fixture \
    --environment-id "$ENV_ID" --reference "$BATCH-ref-1" "$BATCH-ref-2" "$BATCH-ref-3" > "$OUT/proposal.json"
```

`propose` 仅读库，输出候选锁（规则摘要、固定源码、运行机、三个不可变 run ID 及原始报告摘要）。由评审人检查机器/原始报告和波动，在受保护的基线目录或单独的评审 PR 中保存批准的锁；**不能让待测 PR 自行选门槛或把 proposal 自动当批准**。更换锁须单独评审和留痕。常规候选只执行下半段，沿用已批准的 lock 和 DB，不重跑/替换旧基线。若采集器变更，评审新的规则版本并重新定标。

```sh
# 保持同一 ENV_ID / 同一采集脚本；OUT、BATCH 是新候选专用值；LOCK 来自受保护位置。
set -eu
: "${LOCK:?已审核并固定的锁文件}"
mkdir -p "$OUT"
CAND_SHA=$(git -C "$CAND" rev-parse HEAD)
test -z "$(git -C "$CAND" status --porcelain)" || exit 2
cmp "$REF/scripts/bench_api_fixture.py" "$CAND/scripts/bench_api_fixture.py" || exit 2
for n in 1 2 3; do
    (cd "$CAND" && python scripts/bench_api_fixture.py --samples 30) > "$OUT/candidate-$n.json"
    python "$TOOLS/scripts/perf_result_store.py" record-api --db "$DB" --run-id "$BATCH-cand-$n" \
        --source-sha "$CAND_SHA" --environment-id "$ENV_ID" --report "$OUT/candidate-$n.json"
done
python "$TOOLS/scripts/perf_regression_gate.py" check --db "$DB" --scope local-api-fixture \
    --environment-id "$ENV_ID" --source-sha "$CAND_SHA" --baseline-lock "$LOCK" \
    --candidate "$BATCH-cand-1" "$BATCH-cand-2" "$BATCH-cand-3" > "$OUT/verdict.json"
```

**判定：** 每轮新进程，每个 API 预热 2 次，随后 30 次；对三轮的同一统计量取中位数。每个 API 独立比较，不能用整表平均掩盖一个端点。允许上界 = 基线 + max(绝对噪声底线, 基线 × 相对余量)。初始保守值为 P50 0.75 ms / 50%、P95 1.5 ms / 50%、RSS 4 MiB / 15%；这是亚毫秒本地 fixture 的抗噪门，**不是 SLA，也不能保证发现 4% 的小幅退化**。一轮偶发慢请求不决定结果；两轮同向越界会 FAIL。遇到进程争用、环境变动等应定位并保留原始失败记录，不能不断重测直到绿灯。

`check` 的退出码：0=仅本地 v1 通过，1=指标退化，2=证据/环境/基线缺失、不一致或被复用。任一项缺测/失败、范围错误、候选代码 SHA 不符，一律不能放行。通过的 45 项是 22×2 个延迟指标加 1 项 RSS，**不代表全站 100 倍或内存 10 倍**。

GitHub 静态 CI 运行 `tests.test_perf_result_store` 和 `tests.test_perf_regression_gate` 契约测试，不在共享 runner 上做耗时判定；真实耗时比较必须由上述受控任务将退出码作为测试结果，并保留原始报告、数据库与 verdict。此 PR 不设置 GitHub 分支保护，也不把共享 CI 的模拟计时作为真实验收。
