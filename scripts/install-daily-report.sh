#!/usr/bin/env bash
# 安装/更新“每日汇总” systemd timer（服务器 UTC 01:00 = 北京 09:00）。
#
# 用法：
#   bash scripts/install-daily-report.sh            # 安装并启用
#   bash scripts/install-daily-report.sh --dry-run  # 只打印
#   bash scripts/install-daily-report.sh --disable  # 停用
#   bash scripts/install-daily-report.sh --now      # 立即跑一次
set -euo pipefail

UNIT_DIR=/etc/systemd/system
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

MODE=install
for arg in "$@"; do
  case "$arg" in
    --dry-run) MODE=dry ;;
    --disable) MODE=disable ;;
    --now) MODE=now ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ "$MODE" = disable ]; then
  systemctl disable --now kunyu-daily-report.timer 2>/dev/null || true
  echo "disabled kunyu-daily-report.timer"
  exit 0
fi

if [ "$MODE" = now ]; then
  exec /usr/bin/python3 -I "$REPO_DIR/scripts/daily_digest.py" --apply
fi

if [ "$MODE" = dry ]; then
  diff -u /dev/null "$REPO_DIR/deploy/systemd/kunyu-daily-report.service" || true
  diff -u /dev/null "$REPO_DIR/deploy/systemd/kunyu-daily-report.timer" || true
  echo "(dry-run) 不写文件、不 systemctl"
  exit 0
fi

install -m 644 "$REPO_DIR/deploy/systemd/kunyu-daily-report.service" "$UNIT_DIR/"
install -m 644 "$REPO_DIR/deploy/systemd/kunyu-daily-report.timer" "$UNIT_DIR/"
mkdir -p /var/lib/kunyu-daily-report

systemctl daemon-reload
systemctl enable --now kunyu-daily-report.timer
systemctl restart kunyu-daily-report.timer

systemctl --no-pager list-timers kunyu-daily-report.timer
cat <<'EOF'

每日汇总已启用（服务器 UTC 01:00 = 北京 09:00）。常用操作：

  systemctl list-timers kunyu-daily-report.timer
  systemctl start kunyu-daily-report.service
  /usr/bin/python3 -I scripts/daily_digest.py --dry-run
  cat /var/lib/kunyu-daily-report/last.md
  bash scripts/install-daily-report.sh --disable

内容：验收问题总数、修复轮结果、工单状态、未收口 IMPOSSABLE、
会话待办、看板 24h 回推/告警/收口汇报，推给主控会话。
EOF
