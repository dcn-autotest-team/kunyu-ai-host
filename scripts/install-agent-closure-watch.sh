#!/usr/bin/env bash
# 安装/更新“并行会话收口看板” systemd timer（每 2 分钟扫描 ZCode 会话，
# 对“说了但没做完”的会话回推一条继续指令）。
#
# 用法：
#   bash scripts/install-agent-closure-watch.sh            # 安装并启用
#   bash scripts/install-agent-closure-watch.sh --dry-run  # 只打印会做什么
#   bash scripts/install-agent-closure-watch.sh --disable  # 停用（保留 unit 与状态）
#   bash scripts/install-agent-closure-watch.sh --list     # 只跑一次只读扫描
#
# 安全闸门：发布 HOLD、会议进行中、会话正在跑、冷却/日限都会让路（见脚本头注释）。
set -euo pipefail

UNIT_DIR=/etc/systemd/system
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WATCH="$REPO_DIR/scripts/agent_closure_watch.py"

MODE=install
for arg in "$@"; do
  case "$arg" in
    --dry-run) MODE=dry ;;
    --disable) MODE=disable ;;
    --list) MODE=list ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ "$MODE" = list ]; then
  exec /usr/bin/python3 -I "$WATCH" --list --window-hours 24
fi

units=(kunyu-agent-watch.service kunyu-agent-watch.timer)

if [ "$MODE" = disable ]; then
  systemctl disable --now kunyu-agent-watch.timer 2>/dev/null || true
  echo "disabled kunyu-agent-watch.timer"
  exit 0
fi

echo "repo:  $REPO_DIR"
echo "units: ${units[*]}"

if [ "$MODE" = dry ]; then
  diff -u /dev/null "$REPO_DIR/deploy/systemd/kunyu-agent-watch.service" || true
  diff -u /dev/null "$REPO_DIR/deploy/systemd/kunyu-agent-watch.timer" || true
  echo "(dry-run) 不写文件、不 systemctl"
  exit 0
fi

install -m 644 "$REPO_DIR/deploy/systemd/kunyu-agent-watch.service" "$UNIT_DIR/"
install -m 644 "$REPO_DIR/deploy/systemd/kunyu-agent-watch.timer" "$UNIT_DIR/"
mkdir -p /var/lib/kunyu-agent-watch

systemctl daemon-reload
systemctl enable --now kunyu-agent-watch.timer
systemctl restart kunyu-agent-watch.timer

echo
systemctl --no-pager list-timers kunyu-agent-watch.timer
cat <<'EOF'

并行会话收口看板已启用。常用操作：

  systemctl list-timers kunyu-agent-watch.timer                 # 下次运行时间
  journalctl -u kunyu-agent-watch.service -n 80                # 最近一轮判定/发送
  /usr/bin/python3 -I /root/kunyu-app/scripts/agent_closure_watch.py --list     # 只读扫描
  /usr/bin/python3 -I /root/kunyu-app/scripts/agent_closure_watch.py --dry-run  # 看将要发什么
  cat /var/lib/kunyu-agent-watch/decisions.jsonl                # 每轮判定记录
  touch /root/kunyu-release/HOLD                                # 暂停回推
  bash scripts/install-agent-closure-watch.sh --disable          # 停用定时器

判定口径：会话空闲 ≥10 分钟、且仍有未完成待办 / 最后回复明确“等你确认”类措辞 /
有受理未消费的输入；同会话 30 分钟冷却、每天最多 3 次、每轮最多 1 条。
EOF
