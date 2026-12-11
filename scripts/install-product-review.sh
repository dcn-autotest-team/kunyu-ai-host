#!/usr/bin/env bash
# 安装/更新“产品/体验常驻巡检” systemd timer（每 3 小时唤醒常驻 PM 会话）。
#
# 用法：
#   bash scripts/install-product-review.sh --session sess_xxx   # 首次安装：绑定 PM 会话
#   bash scripts/install-product-review.sh                      # 更新 units（沿用已绑定会话）
#   bash scripts/install-product-review.sh --dry-run            # 只打印会做什么
#   bash scripts/install-product-review.sh --disable            # 停用
#   bash scripts/install-product-review.sh --list               # 看当前状态与下一轮指令
#
# 闸门：HOLD、会议进行中、PM 会话最近 15 分钟有活动 → 本轮跳过。
set -euo pipefail

UNIT_DIR=/etc/systemd/system
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR=/var/lib/kunyu-product-review
SESSION_FILE="$STATE_DIR/session_id"
TICK="$REPO_DIR/scripts/product_review_tick.py"

MODE=install
SESSION=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) MODE=dry ;;
    --disable) MODE=disable ;;
    --list) MODE=list ;;
    --session) shift; SESSION="${1:-}" ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

if [ "$MODE" = list ]; then
  exec /usr/bin/python3 -I "$TICK" --list
fi

if [ "$SESSION" ]; then
  mkdir -p "$STATE_DIR"
  printf '%s\n' "$SESSION" > "$SESSION_FILE"
  echo "session: $SESSION"
fi

if [ "$MODE" = disable ]; then
  systemctl disable --now kunyu-product-review.timer 2>/dev/null || true
  echo "disabled kunyu-product-review.timer"
  exit 0
fi

if [ ! -s "$SESSION_FILE" ]; then
  echo "缺少 PM 会话绑定：先运行 --session sess_xxx（或写入 $SESSION_FILE）" >&2
  exit 2
fi

echo "repo:    $REPO_DIR"
echo "session: $(cat "$SESSION_FILE")"
echo "units:   kunyu-product-review.service kunyu-product-review.timer"

if [ "$MODE" = dry ]; then
  diff -u /dev/null "$REPO_DIR/deploy/systemd/kunyu-product-review.service" || true
  diff -u /dev/null "$REPO_DIR/deploy/systemd/kunyu-product-review.timer" || true
  echo "(dry-run) 不写文件、不 systemctl"
  exit 0
fi

install -m 644 "$REPO_DIR/deploy/systemd/kunyu-product-review.service" "$UNIT_DIR/"
install -m 644 "$REPO_DIR/deploy/systemd/kunyu-product-review.timer" "$UNIT_DIR/"
mkdir -p "$STATE_DIR"

systemctl daemon-reload
systemctl enable --now kunyu-product-review.timer
systemctl restart kunyu-product-review.timer

echo
systemctl --no-pager list-timers kunyu-product-review.timer
cat <<'EOF'

产品/体验常驻巡检已启用。常用操作：

  systemctl list-timers kunyu-product-review.timer          # 下次唤醒
  journalctl -u kunyu-product-review.service -n 60          # 最近一轮
  /usr/bin/python3 -I scripts/product_review_tick.py --list # 当前状态与下一轮指令
  /usr/bin/python3 -I scripts/product_review_tick.py --dry-run
  cat /var/lib/kunyu-product-review/ticks.jsonl             # 每轮结果
  bash scripts/install-product-review.sh --disable          # 停用

产出：test-artifacts/pm/{REVIEW-<date>.md,IDEAS.md,DISPATCH-<date>.md}
EOF
