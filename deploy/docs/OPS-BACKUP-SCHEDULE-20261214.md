# 备份调度与时效告警（#192）

代码侧已经在 main 上：bundle 校验改为 `git -C "$REPO"`、`--check` 增加 48h/
损坏/两卷一致性判断、SQLite 在线快照 `backup_sqlite.py`（两库 + manifest +
两卷）。但仍没有调度与告警：最新 bundle 停在 12-05、SQLite 从未备份过，而
每天的失败只写进日志，没人被通知。

## 根因（2026-12-14 只读复核）

`/etc/cron.d/kunyu-git-backup` 执行的是**仓库外的旧副本**：

```cron
17 3 * * * root /root/kunyu-backups/git/backup-git-150.sh >/dev/null 2>&1
```

这份副本缺 `git -C "$REPO"`，所以每天 03:17 都失败：

```text
2026-12-12T03:17:02+00:00 ERROR bundle verify failed
error: need a repository to verify a bundle
2026-12-13T03:17:02+00:00 ERROR bundle verify failed
2026-12-14T03:17:01+00:00 ERROR bundle verify failed
```

仓库里的 `/root/kunyu-app/deploy150/git-backup/backup-git-150.sh` 已经是修好的
版本（`git -C "$REPO" bundle verify`），但没人执行它。修复 = 用 systemd timer
指向仓库脚本，并把旧 cron 改名（`install-ops-units.sh --replace-cron`）。

## 单元

| 单元 | 做什么 | 默认时间 |
| --- | --- | --- |
| `kunyu-backup.service/.timer` | `backup-git-150.sh`：两卷 bundle + sha256 | 03:30（随机 15min） |
| `kunyu-backup-sqlite.service/.timer` | `backup_sqlite.py create`：meetings.db/admin.db | 03:50（随机 15min） |
| `kunyu-backup-check.service/.timer` | `check-backups.sh`：bundle 48h、SQLite 新鲜度/完整性 | 09:15 |

`kunyu-backup-sqlite.service` 需要 `/etc/kunyu-backup/backup.env`（不存在时
`install-ops-units.sh` 不会启用该 timer）。仓库内有模板
`deploy/systemd/backup.env.example`（150 现网值）：

```bash
install -d /etc/kunyu-backup
install -m 600 /root/kunyu-app/deploy/systemd/backup.env.example /etc/kunyu-backup/backup.env
install -d /mnt/data2/kunyu-sqlite-backup /root/kunyu-backups/sqlite
```

两个目录必须**已存在且在不同文件系统**上（`backup_sqlite.py` 用 `st_dev`
校验）；脚本故意不替运维创建目录/挂盘，避免落到系统卷。

模板里的 `KUNYU_PYTHON=/usr/bin/python3` 是新单元统一解释器（备份脚本只依赖
标准库）；要换解释器只改这一处。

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
grep -n "backup-git-150" /etc/cron.d/kunyu-git-backup 2>/dev/null
grep -n "bundle verify" /root/kunyu-backups/git/backup-git-150.sh 2>/dev/null
bash /root/kunyu-app/deploy150/git-backup/backup-git-150.sh --check
ls -l /root/kunyu-app/meeting_host/minutes/meetings.db /root/kunyu-app/data/admin.db
findmnt -T /mnt/data2 2>/dev/null || echo "data2 未挂载：bundle 只在 root 卷"

# 2) 配置与目录（先建目录再装 timer；不覆盖已有配置）
install -d /etc/kunyu-backup
install -m 600 /root/kunyu-app/deploy/systemd/backup.env.example /etc/kunyu-backup/backup.env
install -d /mnt/data2/kunyu-sqlite-backup /root/kunyu-backups/sqlite
ls -ld /mnt/data2/kunyu-sqlite-backup /root/kunyu-backups/sqlite

# 3) 单元安装（不会立即跑备份）；--replace-cron 把旧 cron 改名为 .disabled
bash /root/kunyu-app/scripts/install-ops-units.sh --dry-run
bash /root/kunyu-app/scripts/install-ops-units.sh --replace-cron
ls -l /etc/cron.d/kunyu-git-backup* 2>/dev/null

# 4) 首轮手动跑一次（只读核对之后再执行；不重启服务）
systemctl start kunyu-backup.service
systemctl start kunyu-backup-sqlite.service
bash /root/kunyu-app/deploy150/git-backup/check-backups.sh
systemctl list-timers kunyu-backup.timer kunyu-backup-sqlite.timer kunyu-backup-check.timer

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
  `web/manage.html`，属于其他 lane；`check-backups.sh` 目前只有文本输出，
  接入时再补 JSON 包装（不在本 PR）。
- 远端（跨机）副本与加密由运维定落点（另见 RESTORE.md 的“待拍板”条款）。
