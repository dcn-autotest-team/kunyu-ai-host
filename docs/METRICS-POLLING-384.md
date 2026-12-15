# 指标轮询参数化（#384）

**状态：参数化完成，实测待部署。** 本次只改代码与文档；未部署到 150，也没有真实会议帧率对照。

## 1. 现状与调用链（改前）

| 采样 | 位置（改前） | 线程/协程 | 频率 |
| --- | --- | --- | --- |
| 主机负载（psutil） | `server/admin_metrics.py` 的 `_SystemSampler._run`，CPU 用 `psutil.cpu_percent(interval=2.0)` | 独立 daemon 线程 `admin-metrics-system`（`start()` 在模块导入时启动） | 每轮约 2 秒（`interval` 阻塞 + 采样开销） |
| NPU（`npu-smi info`） | 同文件 `_NpuSampler._run` / `_refresh`，`subprocess.run(..., timeout=8)` | 独立 daemon 线程 `admin-metrics-npu` | `time.sleep(10)`，即 10 秒 |
| 历史采样（写 `meeting_host/metrics.db`） | `server/monitor_routes.py` 的 `_metrics_loop`，`collect()` → `metrics_store.record_sample` | asyncio 任务 `admin-metrics-loop` | `HOST_METRICS_SAMPLE_SEC`，默认 60 秒、下限 10 |
| 前端面板 | `manage.html#admin` 轮询 `GET /api/admin/metrics` | 浏览器 | 3 秒（只读缓存快照，不触发 psutil/npu-smi） |

改前结论：

- psutil 已在**独立线程**，不与 asyncio 事件循环或渲染线程共享；所以没有「同线程与渲染共享」需要搬线程的问题，本次只把间隔参数化。
- npu-smi 已有 `timeout=8`，但写死；超时走的是通用 `except Exception`，日志语义不区分超时。本次加显式超时分支并参数化。
- `collect()` 每 3 秒被页面调用一次，但 `_system.snapshot()` / `_npu.snapshot()` 只读锁内快照，不重新采样；真正持续跑的是两个后台线程。

## 2. 参数（默认值与旧行为一致）

| 环境变量 | 默认 | 作用 | 生效方式 |
| --- | --- | --- | --- |
| `KUNYU_METRICS_INTERVAL_SEC` | `2` | psutil 主机负载采样周期；同时作为 `psutil.cpu_percent(interval=...)` 的统计窗口 | 进程启动/模块导入时读取；下限 1 秒 |
| `KUNYU_METRICS_NPU_INTERVAL_SEC` | `10` | `npu-smi info` 采样周期 | 同上；下限 1 秒 |
| `KUNYU_METRICS_NPU_TIMEOUT_SEC` | `8` | 单次 `npu-smi info` 子进程超时 | 同上；下限 1 秒 |
| `HOST_METRICS_SAMPLE_SEC` | `60` | 历史库采样周期（**本次未改**） | 同上；下限 10 秒 |

非法值（非数字、`<=0`）回退默认值。示例：

```bash
# 演示期降频：CPU 每 15 秒、NPU 每 60 秒采一次
KUNYU_METRICS_INTERVAL_SEC=15 KUNYU_METRICS_NPU_INTERVAL_SEC=60
```

改后行为位置：

- `_SystemSampler.__init__` 解析 `KUNYU_METRICS_INTERVAL_SEC`；`_run` 用 `psutil.cpu_percent(interval=self.interval)`。
- `_NpuSampler.__init__` 解析 NPU 间隔与超时；`_refresh` 用 `timeout=self.timeout`，`subprocess.TimeoutExpired` 单独处理；`_run` 每轮 `try/except` 后 `time.sleep(self.interval)`，异常不会跳过休眠或终止线程。
- 超时/失败只更新 `available=false` 与 `error`，保留上一次成功 `cards`/`processes`，不抛出到采样循环，不影响 HTTP 请求。

## 3. 取舍

- 调大间隔降低监控开销（psutil 的 `cpu_percent` 阻塞轮询与 `npu-smi` 子进程都变稀），代价是面板快照最多晚一个间隔才反映负载；CPU/网络是区间均值，间隔变长后对短时尖峰更不敏感。
- 指标**语义不变**：`/api/admin/metrics` 的 `server.cpu/memory/disk/network/process/npu` 字段名与结构不变；`metrics.db` 历史采样间隔由 `HOST_METRICS_SAMPLE_SEC` 决定，不受这三个变量影响。
- `scripts/monitor_live_signals.py` 写 `logs/monitor.log` 的字段与节奏（`--window 120`）不经过本模块，本次未改。
- 渲染帧率采样粒度：`livetalking.log` 的 `actual avg final fps` 与 monitor 窗口摘要不变；变粗的只是后台负载快照的取样密度，不是渲染帧率日志。

## 4. 回滚

改回默认即回滚：删除这三个变量，或在 `.env` 中显式写回

```bash
KUNYU_METRICS_INTERVAL_SEC=2
KUNYU_METRICS_NPU_INTERVAL_SEC=10
KUNYU_METRICS_NPU_TIMEOUT_SEC=8
```

重启 `kunyu-app.service` 生效（模块导入时读取）。代码回滚按仓库常规 `git revert`。

## 5. 部署后实测（本机不做）

同段音频前后对照，判定参数化是否真的降开销且不掉帧：

1. **部署前基线**（当前生产 150，未重启）：
   ```bash
   ssh kuntai 'cd /root/kunyu-app && venv/bin/python scripts/monitor_live_signals.py --once --minutes 30'
   curl -k -sS https://192.168.41.150:8010/api/admin/metrics | jq '.data.server.cpu.percent, .data.server.process.cpu_percent'
   ```
   同时记录 `/api/admin/metrics` 多次采样（间隔 3 秒、至少 20 次）的 CPU 百分位与 `npu-smi` 卡状态；用同一段 60–120 秒会议音频/预录 WAV 跑 3 次，记录每次 monitor 摘要的 `playback.fps_min`、`actual avg final fps` 平均值与 `resync_drops_max`。
2. **部署后**（`KUNYU_METRICS_INTERVAL_SEC=15`、`KUNYU_METRICS_NPU_INTERVAL_SEC=60` 写入 `.env`，重启 `kunyu-app.service`）用**完全相同**的音频段与页面前提再跑 3 次，采集同样的字段。
3. **判据**（三次中位数对照）：
   - `fps_min` 不低于基线 −1.0 fps，平均 `actual avg final fps` 不低于基线 −0.5 fps；
   - `resync_drops_max` 不大于基线；
   - 应用进程 `process.cpu_percent` 与主机 `cpu.percent` 不高于基线 +2 个百分点；
   - `/api/admin/metrics` 的 `alerts` 无新增 `error`，`npu` 仍 `available=true`（150 上）。
4. 不满足任一项：先把三个变量改回默认并重启，再按 §11/常规问题流程记账（附前后 monitor 摘要与指标采样）。

## 6. 单测覆盖

`tests/test_admin_metrics.py::SamplerIntervalTest`：

- 默认间隔 2/10/8 秒，等于旧行为；
- 环境变量覆盖后按参数生效；
- 非法值回退默认；
- `_SystemSampler._run` 把配置间隔传给 `psutil.cpu_percent`；
- NPU 采样循环单轮失败后仍按配置间隔继续（不退出）；
- `subprocess.TimeoutExpired` 不抛出、保留上一次 `cards`、`subprocess.run` 收到配置超时。
