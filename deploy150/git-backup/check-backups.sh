#!/usr/bin/env bash
# 备份时效巡检：bundle >48h/损坏、SQLite 快照陈旧或缺失时非零退出（#192）。
# 只读：不生成新备份、不删除旧代次、不碰服务。
#
# 用法：
#   bash deploy150/git-backup/check-backups.sh            # 有 SQLite 配置则一起查
#   KUNYU_BACKUP_SQLITE_LOCAL=... KUNYU_BACKUP_SQLITE_MIRROR=... bash ...
#
# 退出码：0 全部新鲜且校验通过；2 bundle 失败；3 SQLite 失败；4 两种都失败。
# 建议由独立 timer 调用（deploy/systemd/kunyu-backup-check.*），失败即 journal
# 告警；不要把这个检查塞进备份作业本身，否则备份卡住时检查也一起停。
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# 路径可覆盖（本机演练/PR 验证可把 KUNYU_CHECK_APP 指向只读副本/临时目录）。
APP="${KUNYU_CHECK_APP:-$(cd "$HERE/../.." && pwd)}"
# 与服务单元共用同一个可配置解释器（/etc/kunyu-backup/backup.env 的 KUNYU_PYTHON）。
PY="${KUNYU_PYTHON:-/usr/bin/python3}"
rc_bundle=0
rc_db=0

if ! bash "$APP/deploy150/git-backup/backup-git-150.sh" --check; then
  rc_bundle=2
  echo "bundle: FAIL" >&2
fi

if [[ -n "${KUNYU_BACKUP_SQLITE_LOCAL:-}" && -n "${KUNYU_BACKUP_SQLITE_MIRROR:-}" ]]; then
  if ! "$PY" -I "$APP/deploy150/git-backup/backup_sqlite.py" check \
       --local "$KUNYU_BACKUP_SQLITE_LOCAL" --mirror "$KUNYU_BACKUP_SQLITE_MIRROR"; then
    rc_db=3
    echo "sqlite: FAIL" >&2
  fi
else
  echo "sqlite: not configured (KUNYU_BACKUP_SQLITE_LOCAL/MIRROR unset); skipped"
fi

case "$rc_bundle$rc_db" in
  00) echo "backup-check: OK"; exit 0 ;;
  20) exit 2 ;;
  03) exit 3 ;;
  *) exit 4 ;;
esac
