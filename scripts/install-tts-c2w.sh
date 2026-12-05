#!/usr/bin/env bash
# 安装/卸载 code2wav TTS 的 systemd unit。默认只安装，不 enable/不 start。
# 用法：
#   scripts/install-tts-c2w.sh            # 安装 unit，不启动
#   scripts/install-tts-c2w.sh --start    # 安装并启动（预热约 3-5 分钟）
#   scripts/install-tts-c2w.sh --enable   # 额外开机自启（会长期占卡 3，慎用）
#   scripts/install-tts-c2w.sh --uninstall
set -euo pipefail
ROOT="${KUNYU_ROOT:-/root/kunyu-app}"
UNIT_SRC="$ROOT/deploy/profiles/c2w/kunyu-tts-c2w.service"
UNIT_DST="/etc/systemd/system/kunyu-tts-c2w.service"
SERVICE=kunyu-tts-c2w

[ "$(id -u)" = "0" ] || { echo "must run as root" >&2; exit 1; }
[ -f "$UNIT_SRC" ] || { echo "missing $UNIT_SRC" >&2; exit 1; }

case "${1:-}" in
  --uninstall)
    systemctl stop "$SERVICE" 2>/dev/null || true
    systemctl disable "$SERVICE" 2>/dev/null || true
    rm -f "$UNIT_DST"
    systemctl daemon-reload
    echo "uninstalled $SERVICE"
    exit 0
    ;;
esac

install -m 0644 "$UNIT_SRC" "$UNIT_DST"
systemctl daemon-reload
echo "installed: $UNIT_DST"
if [ "${1:-}" = "--enable" ]; then systemctl enable "$SERVICE"; echo "enabled at boot (card 3 will be held)"; fi
if [ "${1:-}" = "--start" ] || [ "${1:-}" = "--enable" ]; then
  systemctl start "$SERVICE"
  echo "started $SERVICE; wait for /tmp/kunyu-tts-c2w-ready"
fi
echo "next: scripts/switch-profile.sh c2w"
