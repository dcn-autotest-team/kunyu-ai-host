#!/bin/bash
# DEPRECATED (2026-12-09): 150 的代码同步不再走这个脚本；
# 直接跑会覆盖 150 工作树里他人的未提交改动。保留仅为历史参考。
# 新流程见 AGENTS.md 与 deploy/docs/RUNBOOK.md。
# 把本地仓库当前提交同步到 150 的 /root/kunyu-app，并重启应用。
#
# 用法（在 Git Bash 下执行）：
#   scripts/sync-150.sh --check     # 只检查本地 HEAD 与 150 VERSION 是否一致
#   scripts/sync-150.sh             # 同步（若已一致则跳过）；自动重启并健康检查
#   scripts/sync-150.sh --force     # 版本号一致也强制覆盖
#   scripts/sync-150.sh --no-restart
#
# 约定：
# - 同步的是 git HEAD（已提交内容），不是工作区未提交改动；有未提交改动会拒绝，
#   避免“本地能跑、服务器没这行”的错位。先 commit，再同步。
# - 150 的部署专属文件不会被覆盖：config.yaml、.env、certs/、data/、meeting_host/、
#   venv/、logs/。
# - 150 不是 git 仓库，用 /root/kunyu-app/VERSION 记录当前提交号。
set -euo pipefail

SERVER="${KUNYU_150_HOST:-kuntai}"
APP_DIR="/root/kunyu-app"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

MODE="sync"
FORCE=0
RESTART=1
for arg in "$@"; do
  case "$arg" in
    --check) MODE="check" ;;
    --force) FORCE=1 ;;
    --no-restart) RESTART=0 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

cd "$REPO_DIR"
HASH="$(git rev-parse HEAD)"
SHORT="$(git rev-parse --short HEAD)"

dirty="$(git status --porcelain --untracked-files=no)"
if [ -n "$dirty" ]; then
  echo "!! 本地有未提交的受控改动，先 commit 再同步："
  echo "$dirty" | sed 's/^/   /'
  exit 1
fi

remote_version="$(ssh -o BatchMode=yes -o ConnectTimeout=8 "$SERVER" "cat $APP_DIR/VERSION 2>/dev/null || true" | tr -d '[:space:]')"

if [ "$MODE" = "check" ]; then
  echo "local  HEAD: $HASH"
  echo "server VERSION: ${remote_version:-<none>}"
  if [ "$remote_version" = "$HASH" ]; then
    echo "IN SYNC"
    exit 0
  fi
  echo "OUT OF SYNC"
  exit 1
fi

if [ "$remote_version" = "$HASH" ] && [ "$FORCE" -eq 0 ]; then
  echo "已一致：local HEAD = server VERSION = $SHORT（用 --force 可强制覆盖）"
  exit 0
fi

echo "同步 $SHORT -> $SERVER:$APP_DIR ..."
# 只覆盖代码；部署专属文件从解包中排除，避免把 150 的 config/证书/数据冲掉
git archive HEAD | ssh -o BatchMode=yes -o ConnectTimeout=8 "$SERVER" \
  "tar -x -C $APP_DIR \
     --exclude=config.yaml --exclude=.env --exclude=certs --exclude=data \
     --exclude=meeting_host --exclude=venv --exclude=logs \
     && echo $HASH > $APP_DIR/VERSION && echo $HASH > $APP_DIR/web/VERSION"

if [ "$RESTART" -eq 1 ]; then
  echo "重启 kunyu-app ..."
  ssh -o BatchMode=yes -o ConnectTimeout=8 "$SERVER" "systemctl restart kunyu-app"
  # 单次 SSH 内轮询，避免每秒钟建一条连接；启动到监听通常 5-10s
  if ! ssh -o BatchMode=yes -o ConnectTimeout=8 "$SERVER" '
      for i in $(seq 1 25); do
        curl -k -fsS --max-time 3 https://127.0.0.1:8010/api/host/status >/dev/null 2>&1 && exit 0
        sleep 1
      done
      exit 1'; then
    echo "!! 重启后健康检查失败，查看 $APP_DIR/logs/app.log" >&2
    exit 1
  fi
  ssh -o BatchMode=yes -o ConnectTimeout=8 "$SERVER" "systemctl is-active kunyu-app"
fi

echo "完成：server VERSION = $(ssh -o BatchMode=yes -o ConnectTimeout=8 "$SERVER" "cat $APP_DIR/VERSION")"
