#!/usr/bin/env bash
# 安装 Docker Compose v2/v5 CLI 插件。
# 优先使用本包自带的 aarch64 二进制（离线、不现场下载）；没有匹配架构时
# 再按国内镜像源 -> GitHub 顺序下载。
set -euo pipefail
VER="${COMPOSE_VERSION:-v5.8.1}"
ARCH="$(uname -m)"
case "$ARCH" in
  aarch64|arm64) SUFFIX="aarch64" ;;
  x86_64|amd64)  SUFFIX="x86_64" ;;
  *) echo "unsupported arch: $ARCH" >&2; exit 2 ;;
esac
DEST="${DEST:-$HOME/.docker/cli-plugins}"
mkdir -p "$DEST"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCAL="$HERE/../bin/docker-compose-linux-$SUFFIX"
if [ -x "$LOCAL" ]; then
  echo "install bundled compose: $LOCAL"
  cp -f "$LOCAL" "$DEST/docker-compose"
  chmod +x "$DEST/docker-compose"
  if docker compose version >/dev/null 2>&1 || "$DEST/docker-compose" version >/dev/null 2>&1; then
    echo "compose ready (bundled)"; exit 0
  fi
fi

URLS=(
  "https://ghfast.top/https://github.com/docker/compose/releases/download/${VER}/docker-compose-linux-${SUFFIX}"
  "https://ghproxy.net/https://github.com/docker/compose/releases/download/${VER}/docker-compose-linux-${SUFFIX}"
  "https://mirror.ghproxy.com/https://github.com/docker/compose/releases/download/${VER}/docker-compose-linux-${SUFFIX}"
  "https://github.com/docker/compose/releases/download/${VER}/docker-compose-linux-${SUFFIX}"
)
for URL in "${URLS[@]}"; do
  echo "try $URL"
  if curl -fL --retry 2 --retry-delay 2 --connect-timeout 10 --max-time 300 "$URL" -o "$DEST/docker-compose.tmp"; then
    chmod +x "$DEST/docker-compose.tmp"
    if "$DEST/docker-compose.tmp" version >/dev/null 2>&1; then
      mv -f "$DEST/docker-compose.tmp" "$DEST/docker-compose"
      echo "compose ready: $("$DEST/docker-compose" version)"
      exit 0
    fi
    rm -f "$DEST/docker-compose.tmp"
  fi
done
echo "FATAL: all compose sources failed; put deploy/bin/docker-compose-linux-$SUFFIX into $DEST/docker-compose" >&2
exit 3
