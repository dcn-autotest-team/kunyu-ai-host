# 150 kunyu-app git 恢复说明

仓库：`/root/kunyu-app`（main）
快照 tag：`deploy-150-20261205`
每日 bundle：`/mnt/data2/kunyu-git-backup/`（另一块盘）和 `/root/kunyu-backups/git/`
备份日志：`/root/kunyu-backups/git/backup.log`

## 1. 先确认 bundle

```bash
ls -lh /mnt/data2/kunyu-git-backup | tail
sha256sum -c /mnt/data2/kunyu-git-backup/kunyu-app-YYYYMMDD-HHMMSS.bundle.sha256
git bundle verify /mnt/data2/kunyu-git-backup/kunyu-app-YYYYMMDD-HHMMSS.bundle
```

## 2. 演练恢复到一个临时目录

```bash
rm -rf /tmp/kunyu-restore
git clone /mnt/data2/kunyu-git-backup/kunyu-app-YYYYMMDD-HHMMSS.bundle /tmp/kunyu-restore
git -C /tmp/kunyu-restore log --oneline -3
git -C /tmp/kunyu-restore fsck --full --strict
```

## 3. 只恢复被 sync 覆盖的三个文件

```bash
git -C /root/kunyu-app checkout deploy-150-20261205 -- \
  web/manage.html web/host.html server/host_routes.py
systemctl is-active kunyu-app
```

## 4. .git 丢失时恢复仓库

```bash
# 先停写：不要在有会议/其他 agent 提交时做
rm -rf /tmp/kunyu-restore
git clone /mnt/data2/kunyu-git-backup/kunyu-app-YYYYMMDD-HHMMSS.bundle /tmp/kunyu-restore
cp -a /tmp/kunyu-restore/.git /root/kunyu-app/.git
git -C /root/kunyu-app checkout -f
git -C /root/kunyu-app fsck --full --strict
```

注意：bundle 只含代码，不含 `config.yaml`、`.env`、`certs/`、`data/`、`meeting_host/`；这些需要从别的备份恢复。

## 5. 每次 sync-150.sh 之后

bundle 只含**已提交**内容；重要改动先 `git commit`，否则不会进备份。

sync 只覆盖工作树，不删除 `.git`。同步后先看差异、再提交，避免 150 的
本地改动没有记录：

```bash
git -C /root/kunyu-app status
git -C /root/kunyu-app diff -- web/manage.html web/host.html server/host_routes.py
git -C /root/kunyu-app add -A
git -C /root/kunyu-app commit -m "sync from Windows $(date -Is)"
```

如果 sync 把这三个文件改回旧版，用 tag 恢复：

```bash
git -C /root/kunyu-app checkout deploy-150-20261205 -- \
  web/manage.html web/host.html server/host_routes.py
```

## 6. .git 恢复后补回 exclude

bundle 不含 `.git/info/exclude`，恢复仓库后必须补回，否则 `config.yaml`、
`.env`、`data/`、`meeting_host/`、`optimization/` 等会变成未跟踪文件：

```bash
cp /root/kunyu-app/deploy150/git-backup/exclude /root/kunyu-app/.git/info/exclude
git -C /root/kunyu-app status --short | head
```
