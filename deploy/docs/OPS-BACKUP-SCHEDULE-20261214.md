# 备份调度与时效告警（#192）

代码侧已经在 main 上：bundle 校验改为 `git -C "$REPO"`、`--check` 增加 48h/
损坏/两卷一致性判断、SQLite 在线快照 `backup_sqlite.py`（两库 + manifest +
两卷）。下述故障为 2026-12-14 记录，不是当前现场结论。先确认生效脚本与实际调度。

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
安装器启动后又会停用该 timer，不可假定没有补跑）。仓库内有模板
`deploy/systemd/backup.env.example`（示例，不能代替现场核对）。

仅在批准窗口按实际源库和卷配置，严禁覆盖已有文件。两个目录必须**已存在且在不同文件系统**上（`backup_sqlite.py` 用 `st_dev`
校验）；脚本故意不替运维创建目录/挂盘，避免落到系统卷。

模板里的 `KUNYU_PYTHON=/usr/bin/python3` 是新单元统一解释器（备份脚本只依赖
标准库）；要换解释器只改这一处。

`check-backups.sh` 不带参数时保留旧 timer 行为：未配齐 SQLite 路径会跳过该项，
即使返回 0 也不能认定两库已验收。`--strict` 强制校验 Git 和两库双卷，并要求两个 SQLite 目录为绝对路径。
退出码 2 = Git 失败，3 = SQLite 失败，4 = 两者失败，64 = 无效参数。
建议用**独立 timer + OnFailure** 接入告警，先核对现场告警服务（不要在备份作业内部自检，否则备份一卡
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
findmnt -T /mnt/data2   # 核实实际 TARGET 为 /mnt/data2；只返回 / 不算挂载
```

核对挂载、唯一调度和服务实际源库后，按 [#271 操作手册](OPS-INSTALL-271-20261214.md) 第 2–3 节处理：
已有正确调度时不重装。安装器会立即启动 timer，可能补跑任务，只能在授权窗口执行。
每次变更后按第 2.4 节将与服务一致的两个 SQLite 路径显式传给 `check-backups.sh --strict`；
只出现 `OK bundle=...` 或缺少严格标记不算成功。完整验收和回退分别见第 5、2.5 节。
已有 bundle/快照保留，不能以恢复件覆盖新写入。

## 未在本 PR 内

- 「最近成功时间/体积/校验结论」进管理台需要 `server/monitor_routes.py` +
  `web/manage.html`，属于其他 lane；`check-backups.sh` 目前只有文本输出，
  接入时再补 JSON 包装（不在本 PR）。
- 远端（跨机）副本与加密由运维定落点（见 RESTORE.md 的上线前确认项）。
