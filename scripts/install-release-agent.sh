#!/usr/bin/env bash
# 安装/更新“发布代理” systemd timer（每 10 分钟扫描，夜间发布）。
#
# 用法：
#   bash scripts/install-release-agent.sh            # 安装并启用
#   bash scripts/install-release-agent.sh --dry-run  # 只打印会做什么
#   bash scripts/install-release-agent.sh --disable  # 停用（保留 unit 与状态）
#
set -euo pipefail

UNIT_DIR=/etc/systemd/system
STATE_DIR=${KUNYU_RELEASE_STATE_DIR:-/root/kunyu-release}
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

MODE=install
for arg in "$@"; do
  case "$arg" in
    --dry-run) MODE=dry ;;
    --disable) MODE=disable ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

units=(kunyu-release-agent.service kunyu-release-agent.timer)

if [ "$MODE" = disable ]; then
  systemctl disable --now kunyu-release-agent.timer 2>/dev/null || true
  echo "disabled kunyu-release-agent.timer"
  exit 0
fi

echo "repo:  $REPO_DIR"
echo "state: $STATE_DIR"
echo "units: ${units[*]}"

if [ "$MODE" = dry ]; then
  diff -u /dev/null "$REPO_DIR/deploy/systemd/kunyu-release-agent.service" || true
  diff -u /dev/null "$REPO_DIR/deploy/systemd/kunyu-release-agent.timer" || true
  echo "(dry-run) 不写文件、不 systemctl"
  exit 0
fi

install -m 644 "$REPO_DIR/deploy/systemd/kunyu-release-agent.service" "$UNIT_DIR/"
install -m 644 "$REPO_DIR/deploy/systemd/kunyu-release-agent.timer" "$UNIT_DIR/"
mkdir -p "$STATE_DIR"/{logs,reports,gates}
chmod 755 "$STATE_DIR"

systemctl daemon-reload
systemctl enable --now kunyu-release-agent.timer
# 已启用时 enable --now 不会重载新 unit，显式 restart 一次让 OnActiveSec 生效。
systemctl restart kunyu-release-agent.timer

echo
systemctl --no-pager list-timers kunyu-release-agent.timer
cat <<'EOF'

发布代理已启用。常用操作：

  systemctl list-timers kunyu-release-agent.timer      # 下次运行时间
  journalctl -u kunyu-release-agent.service -n 80      # 最近一次运行
  /root/kunyu-app/venv/bin/python /root/kunyu-app/scripts/release_agent.py status
  /root/kunyu-app/venv/bin/python /root/kunyu-app/scripts/release_agent.py scan
  touch /root/kunyu-release/HOLD                        # 暂停全部合并/发布
  rm /root/kunyu-release/HOLD                           # 恢复

报告：/root/kunyu-release/latest.md　日志：/root/kunyu-release/logs/agent.log
EOF
