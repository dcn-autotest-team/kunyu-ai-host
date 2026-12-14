# 录像/数据盘：现状、清理与水位告警（#176）

录像与数据根路径的配置项已经落地（见 `STORAGE-ROOTS.md`：`KUNYU_RECORD_DIR` /
`KUNYU_DATA_ROOT`，启动环境变量）。本页补上两个可执行动作：**按天清理成片**
与**水位持续告警**，并给出 150 上只读核对 / 变更 / 回滚的顺序。

## 现状与清理

```bash
# 只读：当前指向、根盘与录像盘剩余空间（JSON）
python3 -I /root/kunyu-app/scripts/storage_ops.py usage --json

# dry-run（默认）：列出 N 天前的成片、合计字节
python3 -I /root/kunyu-app/scripts/storage_ops.py cleanup --days 14 --json

# 真正删除（必须显式 --apply）
python3 -I /root/kunyu-app/scripts/storage_ops.py cleanup --days 14 --apply --json
```

清理规则只针对**录像目录的直接子文件**：非软链、`*.mp4`、mtime 早于 `--days`。
不删子目录、不跟软链、不碰 `meeting_host/` 或 `data/admin.db`。`--days 0` 会被拒绝。
删除前先复制一份清单到工单/日志；跨盘迁移或删档属于数据变更，需运维审批。

定时任务模板 `deploy/systemd/kunyu-record-cleanup.{service,timer}` 每天 04:10 跑，
但**只有运维在 `/etc/kunyu-ops/storage.env` 设置 `KUNYU_RECORD_RETENTION_DAYS`
后才会真的删**，未设置时只打印“retention days unset; no deletion”。
安装脚本会把模板 `deploy/systemd/storage.env.example` 放到 `/etc/kunyu-ops/storage.env`
（仅当该文件不存在；已存在则保留现场值）。默认全注释 = 不删文件、告警 90%/10 分钟。

装 timer 前按本机策略改 `/etc/kunyu-ops/storage.env`（不改也能装：清理不执行、
告警用模板默认 90%/10min）：

```bash
install -d /etc/kunyu-ops
install -m 600 deploy/systemd/storage.env.example /etc/kunyu-ops/storage.env
# 改 KUNYU_RECORD_RETENTION_DAYS / KUNYU_RECORD_DIR / 阈值
```

## 水位告警（事件）

```bash
# 每次调用写一次状态并输出事件；持续超过阈值时退出码 1
python3 -I /root/kunyu-app/scripts/storage_ops.py guard \
  --threshold 90 --sustain-min 10 --json
```

- 阈值默认 90%，清除线默认 85%（滞回），持续 `sustain-min` 分钟才发 `disk_high`。
- 状态文件 `/var/lib/kunyu-ops/disk-alert.json`；`disk_watch` 表示刚越线、`disk_high`
  表示已持续、`disk_recovered` 表示回落到清除线。
- `deploy/systemd/kunyu-storage-alert.{service,timer}` 每 5 分钟跑一次。退出码 1 会让
  单元记为 failed；要真正“推通知”，在 drop-in 里加告警渠道：例如
  `OnFailure=kunyu-alert@%n.service`，把 journal 里最后一条 `disk_high` 事件送给值班。
- 150 上首次只读核对可用临时状态目录，避免写 `/var/lib`：
  `--state-dir /tmp/kunyu-disk-check`。

## 150 执行顺序（只读先行）

```bash
# 1) 只读：磁盘与时序
df -h | grep -v tmpfs
findmnt -T /mnt/data1/kunyu/record 2>/dev/null || true
grep -E 'KUNYU_(RECORD_DIR|DATA_ROOT)' /root/kunyu-app/.env 2>/dev/null
du -shx /root/kunyu-app/data /root/kunyu-app/meeting_host
python3 -I /root/kunyu-app/scripts/storage_ops.py usage --json
python3 -I /root/kunyu-app/scripts/storage_ops.py cleanup --days 14 --json

# 2) 配置模板（install-ops-units 会自动放置；先按策略改值，不改也能装）
install -d /etc/kunyu-ops
install -m 600 /root/kunyu-app/deploy/systemd/storage.env.example /etc/kunyu-ops/storage.env
# 按策略修改 KUNYU_RECORD_RETENTION_DAYS / KUNYU_RECORD_DIR / 阈值

# 3) 安装单元（不启停 8010）
bash /root/kunyu-app/scripts/install-ops-units.sh --dry-run
systemd-analyze verify /root/kunyu-app/deploy/systemd/kunyu-storage-alert.service /root/kunyu-app/deploy/systemd/kunyu-record-cleanup.service   # 只读语法核对
bash /root/kunyu-app/scripts/install-ops-units.sh

# 4) 观察一轮（不执行清理）
systemctl list-timers kunyu-storage-alert.timer kunyu-record-cleanup.timer
bash /root/kunyu-app/scripts/install-ops-units.sh --dry-run   # 只核对未改文件
```

## 回滚

```bash
bash /root/kunyu-app/scripts/install-ops-units.sh --disable   # 停用新增 timer
rm -f /var/lib/kunyu-ops/disk-alert.json                     # 清告警状态
```

录像目录本身的回滚见 `STORAGE-ROOTS.md`（停写 → 备份新盘 → 恢复原环境变量）。
本次新增脚本不迁移、不删除历史文件。

## 未在本 PR 内（管理台动作）

「清理 N 天」「录像目录 + 剩余空间」按钮与告警黄条仍要在 `web/manage.html`
（Lane E2）接：服务端可直接消费上面两个命令的输出。`server/*.py` 不在本 lane
文件锁内，故不跨 lane 修改。
