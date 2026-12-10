#!/usr/bin/env bash
# 关闭“已合入 main、但 GitHub 仍显示 open”的 PR，以及经复核确认不再合入的 PR。
#
# 背景：本项目的 PR 是通过 150 本地 merge + push 进 main 的，GitHub 不会自动把
# PR 标成 merged，所以它们一直显示 open。2026-12-11 已核对：#1–#28、#30–#60
# 的 head 全部是 main 的祖先（确实已合入）；#29 经复核不需要合入。
#
# 需要：gh CLI 且已登录（gh auth login），或 GitHub PAT（repo 权限）：
#   GH_TOKEN=ghp_xxx bash scripts/close-merged-prs.sh --apply
#
# 用法：
#   bash scripts/close-merged-prs.sh --dry-run   # 只打印要关哪些（默认）
#   bash scripts/close-merged-prs.sh --apply     # 真正关闭
#   bash scripts/close-merged-prs.sh --apply --check   # 关完复查 open 列表
#
# 不动：#61（已合好待推送后关闭）、#62（新 PR，未合，保留）。若之后要关 #61，
# 把 61 加进 MERGED 列表并重新执行。
set -euo pipefail

REPO="${REPO:-dcn-autotest-team/kunyu-ai-host}"
MODE=dry
CHECK=0
for arg in "$@"; do
  case "$arg" in
    --apply) MODE=apply ;;
    --dry-run) MODE=dry ;;
    --check) CHECK=1 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

# #1–#28、#30–#60 已合入；#29 复核后确认不再合入（意图已被 ca7b4ef/1584516 覆盖）
MERGED=($(seq 1 28) $(seq 30 60))
NOT_NEEDED=(29)

COMMENT_MERGED="已通过本地 merge + push 合入 main（GitHub 未自动标记 merged），统一关闭。"
COMMENT_29="双主题 logo 已由 ca7b4ef 以更正确形式落地（保留 data-logo-fixed；本 PR 版本丢失该标记，会被 theme.js 的 swapLogos 在初始化时改回同图，深色下红字标仍失效），relay 前缀测试由 1584516 覆盖。且页头品牌已从 <a> 改为「进入大屏模式」按钮，本 PR 的 link 定位在新 HEAD 失效。故关闭，不再合入。"

if ! command -v gh >/dev/null 2>&1; then
  cat >&2 <<'EOF'
缺少 gh CLI。两种办法：
  1) 装并登录：apt install gh && gh auth login
  2) 用 API（PAT 需 repo 权限）：
     TOKEN=ghp_xxx
     for n in $(seq 1 28) $(seq 30 60) 29; do
       curl -s -X PATCH -H "Authorization: Bearer $TOKEN" \
         -H "Accept: application/vnd.github+json" \
         "https://api.github.com/repos/dcn-autotest-team/kunyu-ai-host/pulls/$n" \
         -d '{"state":"closed"}' -o /dev/null -w "PR#$n %{http_code}\n"
     done
EOF
  exit 1
fi

echo "repo=$REPO  mode=$MODE"
echo "将关闭 ${#MERGED[@]} 个已合入 PR + ${#NOT_NEEDED[@]} 个不再合入 PR = $(( ${#MERGED[@]} + ${#NOT_NEEDED[@]} )) 个"
printf '  merged: %s..%s, %s..%s\n' "${MERGED[0]}" "${MERGED[27]}" "${MERGED[28]}" "${MERGED[-1]}"
printf '  not needed: %s\n' "${NOT_NEEDED[*]}"

if [ "$MODE" = dry ]; then
  echo "(dry-run) 不实际关闭；加 --apply 执行"
  exit 0
fi

fail=0
for n in "${MERGED[@]}"; do
  if gh pr close "$n" -R "$REPO" -c "$COMMENT_MERGED" >/dev/null 2>&1; then
    echo "closed  #$n"
  else
    echo "skip/failed #$n（可能已关或权限不足）"; fail=$((fail+1))
  fi
done
for n in "${NOT_NEEDED[@]}"; do
  if gh pr close "$n" -R "$REPO" -c "$COMMENT_29" >/dev/null 2>&1; then
    echo "closed  #$n (not needed)"
  else
    echo "skip/failed #$n"; fail=$((fail+1))
  fi
done

echo "完成：失败/跳过 $fail 个"
if [ "$CHECK" = 1 ]; then
  echo "--- 复查 open PR:"
  gh pr list -R "$REPO" --state open --limit 100
fi
