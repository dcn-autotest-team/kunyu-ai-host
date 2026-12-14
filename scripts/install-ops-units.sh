#!/usr/bin/env bash
# 安装/更新 #176/#190/#192/#193 的运维单元（不安装服务、不重启任何东西）。
#
# 用法：
#   bash scripts/install-ops-units.sh --dry-run
#   bash scripts/install-ops-units.sh                 # 备份/水位/清理/branch-watch
#   bash scripts/install-ops-units.sh --engines       # 另装 SenseVoice + 开机引擎核对
#   bash scripts/install-ops-units.sh --disable       # 停用本脚本新增的 timer
#
# 只写 /etc/systemd/system，不触碰 kunyu-app/8010、不启停容器。安装后先
# `systemctl list-timers` 与 `journalctl -u <unit>` 核对，再按文档执行验证。
set -euo pipefail

UNIT_DIR=/etc/systemd/system
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

MODE=install
ENGINES=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) MODE=dry ;;
    --disable) MODE=disable ;;
    --engines) ENGINES=1 ;;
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
)
engine_units=(kunyu-sensevoice.service kunyu-engines.service kunyu-engines.timer)

timers=(
  kunyu-branch-watch.timer kunyu-storage-alert.timer kunyu-record-cleanup.timer
  kunyu-backup.timer kunyu-backup-check.timer kunyu-backup-sqlite.timer
)
[ "$ENGINES" = 1 ] && timers+=(kunyu-engines.timer)

if [ "$MODE" = disable ]; then
  for timer in "${timers[@]}"; do
    systemctl disable --now "$timer" 2>/dev/null || true
  done
  echo "disabled: ${timers[*]}"
  echo "units 文件保留，--engines 装的 service 未停"
  exit 0
fi

units=("${core_units[@]}")
[ "$ENGINES" = 1 ] && units+=("${engine_units[@]}")

echo "repo:  $REPO_DIR"
echo "units: ${units[*]}"
echo "timers to enable: ${timers[*]}"

if [ "$MODE" = dry ]; then
  for unit in "${units[@]}"; do
    echo "----- $unit"
    sed -n '1,80p' "$REPO_DIR/deploy/systemd/$unit"
  done
  echo "(dry-run) 不写文件、不 systemctl"
  exit 0
fi

for unit in "${units[@]}"; do
  test -f "$REPO_DIR/deploy/systemd/$unit"
  install -m 644 "$REPO_DIR/deploy/systemd/$unit" "$UNIT_DIR/"
done
mkdir -p /var/lib/kunyu-restart/queue /var/lib/kunyu-ops /var/lib/kunyu-branch-watch

systemctl daemon-reload
for timer in "${timers[@]}"; do
  systemctl enable --now "$timer"
  systemctl restart "$timer"
done
# SQLite 备份没有路径配置时直接失败太吵：只在配置存在时启用。
if [ -f /etc/kunyu-backup/backup.env ]; then
  systemctl enable --now kunyu-backup-sqlite.timer
else
  systemctl disable --now kunyu-backup-sqlite.timer 2>/dev/null || true
  echo "SQLite timer 未启用：缺 /etc/kunyu-backup/backup.env（见 deploy/docs/OPS-BACKUP-SCHEDULE-20261214.md）"
fi

echo
systemctl --no-pager list-timers "${timers[@]}"
cat <<'EOF'

下一步（只读核对）：
  systemctl show kunyu-branch-watch.service -p ExecStart
  journalctl -u kunyu-branch-watch.service -n 20
  cat /var/lib/kunyu-restart/queue/*.json 2>/dev/null || true
  python3 -I /root/kunyu-app/scripts/restart_gate.py --report --hours 24
回滚：bash scripts/install-ops-units.sh --disable
EOF
