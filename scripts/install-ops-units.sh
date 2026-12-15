#!/usr/bin/env bash
# 安装/更新 #176/#190/#192/#193/#256 的运维单元（不安装服务、不重启任何东西）。
#
# 用法：
#   bash scripts/install-ops-units.sh --dry-run
#   bash scripts/install-ops-units.sh                 # 备份/水位/清理/branch-watch
#   bash scripts/install-ops-units.sh --engines       # 另装 SenseVoice + 开机引擎核对
#   bash scripts/install-ops-units.sh --replace-cron  # 迁移旧 cron（缺 git -C 的仓库外副本）
#   bash scripts/install-ops-units.sh --disable       # 停用本脚本新增的 timer
#
# 只写 /etc/systemd/system，不触碰 kunyu-app/8010、不启停容器。安装后先
# `systemctl list-timers` 与 `journalctl -u <unit>` 核对，再按文档执行验证。
set -euo pipefail

UNIT_DIR=/etc/systemd/system
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

MODE=install
ENGINES=0
REPLACE_CRON=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) MODE=dry ;;
    --disable) MODE=disable ;;
    --engines) ENGINES=1 ;;
    --replace-cron) REPLACE_CRON=1 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

core_units=(
  kunyu-branch-watch.service kunyu-branch-watch.timer
  kunyu-storage-alert.service kunyu-storage-alert.timer
  kunyu-record-cleanup.service kunyu-record-cleanup.timer
  kunyu-backup.service kunyu-backup.timer
  kunyu-backup-check.service kunyu-backup-check.timer
  kunyu-backup-sqlite.service kunyu-backup-sqlite.timer
  kunyu-public-entry-check.service kunyu-public-entry-check.timer
)
engine_units=(kunyu-sensevoice.service kunyu-engines.service kunyu-engines.timer)

timers=(
  kunyu-branch-watch.timer kunyu-storage-alert.timer kunyu-record-cleanup.timer
  kunyu-backup.timer kunyu-backup-check.timer kunyu-backup-sqlite.timer
  kunyu-public-entry-check.timer
)
[ "$ENGINES" = 1 ] && timers+=(kunyu-engines.timer)

if [ "$MODE" = disable ]; then
  for timer in "${timers[@]}"; do
    systemctl disable --now "$timer" 2>/dev/null || true
  done
  systemctl disable kunyu-sensevoice.service 2>/dev/null || true
  echo "disabled: ${timers[*]}"
  echo "units 文件保留；kunyu-sensevoice.service 仅取消开机自启（在跑的进程未停）"
  exit 0
fi

units=("${core_units[@]}")
[ "$ENGINES" = 1 ] && units+=("${engine_units[@]}")

echo "repo:  $REPO_DIR"
echo "units: ${units[*]}"
echo "timers to enable: ${timers[*]}"

CRON_FILE=/etc/cron.d/kunyu-git-backup
cron_plan() {
  # 旧 cron 指向仓库外的副本，缺 `git -C`，每天 03:17 verify 失败（#192）。
  if [ -f "$CRON_FILE" ]; then
    echo "cron: $CRON_FILE 仍指向 /root/kunyu-backups/git/backup-git-150.sh（仓库外旧副本）"
    if [ "$REPLACE_CRON" = 1 ]; then
      echo "      --replace-cron：迁移为 $CRON_FILE.disabled-<date>"
    else
      echo "      未迁移：加 --replace-cron 才会改名；保留它会与 kunyu-backup.timer 重复"
    fi
  else
    echo "cron: 无 $CRON_FILE（备份只由 kunyu-backup.timer 驱动）"
  fi
}
echo
cron_plan

if [ ! -f /etc/kunyu-ops/storage.env ]; then
  echo "WARN: 缺 /etc/kunyu-ops/storage.env（模板 deploy/systemd/storage.env.example）"
  echo "      正式安装会自动放模板；装 timer 前先按本机策略改值"
fi

if [ "$MODE" = dry ]; then
  for unit in "${units[@]}"; do
    echo "----- $unit"
    sed -n '1,80p' "$REPO_DIR/deploy/systemd/$unit"
  done
  echo "(dry-run) 不写文件、不 systemctl、不改 cron"
  exit 0
fi

for unit in "${units[@]}"; do
  test -f "$REPO_DIR/deploy/systemd/$unit"
  install -m 644 "$REPO_DIR/deploy/systemd/$unit" "$UNIT_DIR/"
done
mkdir -p /var/lib/kunyu-restart/queue /var/lib/kunyu-ops /var/lib/kunyu-branch-watch

if [ "$REPLACE_CRON" = 1 ] && [ -f "$CRON_FILE" ]; then
  stamp=$(date +%Y%m%d)
  mv "$CRON_FILE" "$CRON_FILE.disabled-$stamp"
  echo "cron: 已迁移 $CRON_FILE -> $CRON_FILE.disabled-$stamp"
fi

systemctl daemon-reload

# 配置模板：只补缺的模板，绝不覆盖现场值（评审指出 #255 缺 storage.env / sensevoice.env 模板）
place_env_template() {
  src=$1; dst=$2
  if [ -e "$dst" ]; then echo "env: $dst 已存在，保留现场值"; return 0; fi
  mkdir -p "$(dirname "$dst")"
  install -m 600 "$src" "$dst"
  echo "env: 已放置 $dst（按需修改；不改也不影响任何服务）"
}
place_env_template "$REPO_DIR/deploy/systemd/storage.env.example" /etc/kunyu-ops/storage.env
place_env_template "$REPO_DIR/deploy/systemd/public-entry.env.example" /etc/kunyu-ops/public-entry.env
if [ "$ENGINES" = 1 ]; then
  place_env_template "$REPO_DIR/deploy/systemd/sensevoice.env.example" /etc/kunyu-engines/sensevoice.env
fi

systemctl daemon-reload
for timer in "${timers[@]}"; do
  systemctl enable --now "$timer"
  systemctl restart "$timer"
done
# 开机自启；18800 若仍有手工进程，enable 不冲突，下次开机由 systemd 接管。
if [ "$ENGINES" = 1 ]; then
  systemctl enable kunyu-sensevoice.service
  echo "sensevoice: enabled（开机自启；本次未 start，见 OPS-ENGINE-SUPERVISION）"
fi
# SQLite 备份没有路径配置时直接失败太吵：只在配置存在时启用。
if [ -f /etc/kunyu-backup/backup.env ]; then
  systemctl enable --now kunyu-backup-sqlite.timer
  sed -n 's/^KUNYU_BACKUP_SQLITE_LOCAL=//p; s/^KUNYU_BACKUP_SQLITE_MIRROR=//p' \
    /etc/kunyu-backup/backup.env | while read -r dir; do
      if [ -n "$dir" ] && [ ! -d "$dir" ]; then
        echo "WARN: $dir 不存在（先挂盘/建目录；脚本故意不代建，避免落到系统卷）"
      fi
    done
else
  systemctl disable --now kunyu-backup-sqlite.timer 2>/dev/null || true
  echo "SQLite timer 未启用：缺 /etc/kunyu-backup/backup.env（见 deploy/docs/OPS-BACKUP-SCHEDULE-20261214.md）"
fi

echo
systemctl --no-pager list-timers "${timers[@]}"
systemctl is-enabled kunyu-sensevoice.service 2>/dev/null || true
cat <<'EOF'

下一步（只读核对）：
  systemctl show kunyu-branch-watch.service -p ExecStart
  journalctl -u kunyu-branch-watch.service -n 20
  cat /var/lib/kunyu-restart/queue/*.json 2>/dev/null || true
  python3 -I /root/kunyu-app/scripts/restart_gate.py --report --hours 24
  ls -l /etc/kunyu-ops/storage.env /etc/kunyu-engines/engines.env /etc/kunyu-backup/backup.env 2>/dev/null || true
  journalctl -u kunyu-public-entry-check.service -n 5
  sed -n 's/^KUNYU_PUBLIC_PROBE_URL=//p' /etc/kunyu-ops/public-entry.env 2>/dev/null || true
回滚：bash scripts/install-ops-units.sh --disable
EOF
