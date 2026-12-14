# 备份调度与时效告警（#192）

代码侧已经补齐：bundle 校验改为 `git -C "$REPO"`、`--check` 增加 48h/损坏/
两卷一致性判断、SQLite 在线快照 `backup_sqlite.py`（两库 + manifest + 两卷）。
缺的是**调度与告警**：最新 bundle 停在 12-08、校验连续失败却没人被通知。
本页给出两个 timer、统一巡检脚本与 150 执行顺序。

## 单元

| 单元 | 做什么 | 默认时间 |
| --- | --- | --- |
| `kunyu-backup.service/.timer` | `backup-git-150.sh`：两卷 bundle + sha256 | 03:30（随机 15min） |
| `kunyu-backup-sqlite.service/.timer` | `backup_sqlite.py create`：meetings.db/admin.db | 03:50（随机 15min） |
| `kunyu-backup-check.service/.timer` | `check-backups.sh`：bundle 48h、SQLite 新鲜度/完整性 | 09:15 |

`kunyu-backup-sqlite.service` 需要 `/etc/kunyu-backup/backup.env`（不存在时
`install-ops-units.sh` 不会启用该 timer）。模板：

```ini
# 与服务一致的路径；相对路径均相对 /root/kunyu-app
HOST_MINUTES_DIR=meeting_host/minutes
# MEETING_DB=/root/kunyu-app/meeting_host/minutes/meetings.db
# KUNYU_DATA_ROOT=/root/kunyu-app/data
KUNYU_BACKUP_DATA_PATH=data
KUNYU_BACKUP_SQLITE_LOCAL=/mnt/data2/kunyu-sqlite-backup
KUNYU_BACKUP_SQLITE_MIRROR=/root/kunyu-backups/sqlite
```

`check-backups.sh` 退出码：2 bundle 失败、3 SQLite 失败、4 两者失败。把它接到
告警的方式是**独立 timer + OnFailure**（不要在备份作业内部自检，否则备份一卡
检查也停）：

```bash
systemctl edit kunyu-backup-check.service
# [Unit]
# OnFailure=kunyu-alert@%n.service
```

RESTORE.md 里已有恢复演练步骤（隔离目录 clone/fsck、SQLite 整组 verify + 读出
一条纪要）；演练成功后才算“有备份”。

## 150 执行顺序（只读先行，不动 8010）

```bash
# 1) 只读：现状与失败原因
ls -lt /root/kunyu-backups/git/*.bundle 2>/dev/null | head -3
tail -20 /root/kunyu-backups/git/backup.log 2>/dev/null
bash /root/kunyu-app/deploy150/git-backup/backup-git-150.sh --check
ls -l /root/kunyu-app/meeting_host/minutes/meetings.db /root/kunyu-app/data/admin.db
findmnt -T /mnt/data2 2>/dev/null || echo "data2 未挂载：bundle 只在 root 卷"

# 2) 单元安装（不会立即跑备份）
bash /root/kunyu-app/scripts/install-ops-units.sh --dry-run
bash /root/kunyu-app/scripts/install-ops-units.sh

# 3) 首轮手动跑一次（只读核对之后再执行；不重启服务）
systemctl start kunyu-backup.service
systemctl start kunyu-backup-sqlite.service   # 仅在 backup.env 存在时
bash /root/kunyu-app/deploy150/git-backup/check-backups.sh
systemctl list-timers kunyu-backup.timer kunyu-backup-check.timer
```

首轮成功后，`ls -lt` 应出现当天 `kunyu-app-YYYYMMDD-*.bundle` 与
`sqlite-*/`；`--check` 输出 `OK bundle=... age_s=...`。

## 回滚

```bash
bash /root/kunyu-app/scripts/install-ops-units.sh --disable
# 只停 SQLite timer
systemctl disable --now kunyu-backup-sqlite.timer
```

已产出的 bundle/快照保留；不要用旧库覆盖新写入（见 RESTORE.md）。

## 未在本 PR 内

- 「最近成功时间/体积/校验结论」进管理台需要 `server/monitor_routes.py` +
  `web/manage.html`，属于其他 lane；本 PR 提供的 `check-backups.sh --json`
  可直接被它们消费（当前为文本输出，接入时再补 JSON 包装）。
- 远端（跨机）副本与加密由运维定落点（另见 RESTORE.md 的“待拍板”条款）。
