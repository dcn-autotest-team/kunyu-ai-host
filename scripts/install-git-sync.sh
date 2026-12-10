#!/usr/bin/env bash
# 安装/更新“GitHub 自动拉取” systemd timer（每 5 分钟检查 main，有新提交则重启 8010）。
#
# 用法：
#   bash scripts/install-git-sync.sh            # 安装并启用
#   bash scripts/install-git-sync.sh --dry-run  # 只打印会做什么
#   bash scripts/install-git-sync.sh --disable  # 停用（保留 unit 与状态）
#
# 与发布代理共用 /root/kunyu-release/lock 与 HOLD：任意一方持锁或 HOLD 时都会让路。
set -euo pipefail

UNIT_DIR=/etc/systemd/system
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

units=(kunyu-git-sync.service kunyu-git-sync.timer)

if [ "$MODE" = disable ]; then
  systemctl disable --now kunyu-git-sync.timer 2>/dev/null || true
  echo "disabled kunyu-git-sync.timer"
  exit 0
fi

echo "repo:  $REPO_DIR"
echo "units: ${units[*]}"

if [ "$MODE" = dry ]; then
  diff -u /dev/null "$REPO_DIR/deploy/systemd/kunyu-git-sync.service" || true
  diff -u /dev/null "$REPO_DIR/deploy/systemd/kunyu-git-sync.timer" || true
  echo "(dry-run) 不写文件、不 systemctl"
  exit 0
fi

install -m 644 "$REPO_DIR/deploy/systemd/kunyu-git-sync.service" "$UNIT_DIR/"
install -m 644 "$REPO_DIR/deploy/systemd/kunyu-git-sync.timer" "$UNIT_DIR/"
mkdir -p /var/lib/kunyu-git-sync

systemctl daemon-reload
systemctl enable --now kunyu-git-sync.timer
# 已启用时 enable --now 不会重载新 unit，显式 restart 一次让 OnActiveSec 生效。
systemctl restart kunyu-git-sync.timer

echo
systemctl --no-pager list-timers kunyu-git-sync.timer
cat <<'EOF'

GitHub 自动拉取已启用。常用操作：

  systemctl list-timers kunyu-git-sync.timer           # 下次运行时间
  journalctl -u kunyu-git-sync.service -n 80           # 最近一次运行
  /usr/bin/python3 -I /root/kunyu-app/scripts/git_sync.py --dry-run   # 只检查不部署
  cat /var/lib/kunyu-git-sync/last.json                 # 上次结果
  touch /root/kunyu-release/HOLD                        # 暂停拉取/重启
  rm /root/kunyu-release/HOLD                           # 恢复

行为：仅当远端 main 前进、工作树干净、本地无未推送提交、
无会议/门禁/有人在看画面时才 ff 拉取并重启 kunyu-app；健康检查失败自动回滚。
EOF
