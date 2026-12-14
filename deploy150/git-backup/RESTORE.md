# 150 kunyu-app git 恢复说明

仓库：`/root/kunyu-app`（main）
快照 tag：`deploy-150-20261205`
每日 bundle：`/mnt/data2/kunyu-git-backup/`（另一块盘）和 `/root/kunyu-backups/git/`
备份日志：`/root/kunyu-backups/git/backup.log`

**代码和数据库是两组独立备份。** 本目录不安装计划任务、不发送远端数据、不更改管理台。
合并代码不等于运维已替换脚本、恢复调度或验证线上数据。先核对实际调用的脚本路径和作业账号。
两卷目录应由运维预建、专用、只允许备份账号访问，核实物理磁盘与容量；不同文件系统并不证明异地容灾。
主卷缺失或两个目录位于同一文件系统时，保留本地新副本但以失败退出，不创建缺失的主卷，不执行旧代码包轮转。

## 1. 代码包与时效检查

`backup-git-150.sh` 无参数仍只备份已提交代码，校验明确指定代码仓库。
`bash deploy150/git-backup/backup-git-150.sh --check` **只检查**最新一对代码包，缺失、两卷不一致、校验错误、未来时间或超过 48 小时返回非零。
必须从**独立于备份作业**的巡检调用，把非零结果接入告警；检查命令不会自行通知。
旧版校验和可能写有另一卷的绝对路径，不能用它断言当前卷已校验；下面显式比较当前文件的散列。

## 2. 在全新临时目录演练代码恢复

只针对已核实来源的自有备份。把 `BUNDLE` 设为选定卷上的绝对文件路径，留足解包空间。不要在工作目录里直接覆盖。

```bash
set -euo pipefail
test "$(sha256sum "$BUNDLE" | cut -d' ' -f1)" = "$(cut -d' ' -f1 "$BUNDLE.sha256")"
scratch=$(mktemp -d)
git init -q "$scratch/empty"
git -C "$scratch/empty" bundle verify "$BUNDLE"
git clone "$BUNDLE" "$scratch/restored"
git -C "$scratch/restored" fsck --full --strict
git -C "$scratch/restored" log --oneline -3
```

## SQLite 两库（独立启用）

- 仅在受控环境用 `python3 -I` 运行仓库里的 `backup_sqlite.py`。不会自动读取服务的配置文件、密码或 `.env`。调度环境必须显式传入**与服务一致**的路径变量，先核对生效路径，避免误备旧库。
- `APP` 为服务工作目录，`DATA_PATH` 为启动参数或 YAML 的 `data_path`（默认 `./data`）。和 #189 一致，`KUNYU_DATA_ROOT` 优先定位 `admin.db`，`KUNYU_RECORD_DIR` 不参与；纪要库使用 `MEETING_DB`，否则使用 `HOST_MINUTES_DIR`（默认 `meeting_host/minutes`）下的 `meetings.db`。相对路径均相对 `APP`。
- `LOCAL`、`MIRROR` 是仓库外、已挂载、权限 0700 的专用目录。一次只安排一个写入者。每次完整备份两库，**不删除旧快照**，启用前确定空间预算和人工保留策略。不要放入静态资源、代码仓库或公开网盘。

```bash
tool=deploy150/git-backup/backup_sqlite.py
python3 -I "$tool" create --repo "$APP" --data-path "$DATA_PATH" --local "$LOCAL" --mirror "$MIRROR"
# 独立巡检，仅核对最近一组；离线恢复已有历史快照使用 verify，不限时效
python3 -I "$tool" check --local "$LOCAL" --mirror "$MIRROR"
python3 -I "$tool" verify "$SNAPSHOT"
```

数据库通过 SQLite 在线备份分别读取已提交快照（含 WAL），不是跨库原子事务。核对源快照与副本的会议、纪要、形象数量，校验各库完整性、字节数及 SHA-256。完整一组包含两库和 `manifest.json`，不要混用代次。成功输出 UTC 秒、总字节数与校验结果；任一失败返回非零。SHA-256 用于检测损坏，不能替代签名、加密或对备份来源的鉴别。

恢复演练：从选定卷复制**整组**到全新的私有临时目录，先对复制件执行 `verify`。再用隔离服务指向复制件（`MEETING_DB` 指会议库文件，`KUNYU_DATA_ROOT` 指复制目录），禁用真实录音、播控、外呼与同步任务，核对已知会议的纪要内容及形象数据。不要在原备份上启动服务。录像、资料、音色文件及配置需独立保护。
上线前还需授权运维确认定时运行、独立告警、受控加密异地副本与回读、管理台接入及实际恢复点。回退时停用新增任务，保留各卷备份，不能用旧库覆盖新写入。

## 3. 只恢复被 sync 覆盖的三个文件

```bash
git -C /root/kunyu-app checkout deploy-150-20261205 -- \
  web/manage.html web/host.html server/host_routes.py
systemctl is-active kunyu-app
```

## 4. .git 丢失时恢复仓库

不要把临时目录直接覆盖到当前工作树。按照第 2 节先在隔离目录恢复，核对分支、版本、未提交差异和第 6 节的排除规则。生产切换另行审批，在无会议、写入已停且保留当前完整副本后执行。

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
