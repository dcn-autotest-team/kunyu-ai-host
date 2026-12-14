#!/usr/bin/env bash
# 备份保留清理（#271 第二阶段）：默认 dry-run，--apply 才删。
#
# 按「文件名时间戳」识别备份代次（不假设任何子目录命名），按 mtime 排序后：
#   * 每个系列保留最新 --daily-keep 个代次；
#   * 其余代次里，每个 ISO 周保留 1 个，最多再保留 --weekly-keep 个周；
#   * 仍超出的删除；目录型代次（如 sqlite-<stamp>/、tts-speakers/<stamp>/）按整目录删。
#
# 用法：
#   bash scripts/prune-backups.sh                       # dry-run：只打印将删/将留清单与合计字节
#   bash scripts/prune-backups.sh --daily-keep 14 --weekly-keep 4
#   bash scripts/prune-backups.sh --apply               # 真删（必须先 review 过 dry-run 输出）
#   bash scripts/prune-backups.sh --root /root/kunyu-backups --help
#
# 环境变量：KUNYU_BACKUP_ROOT（默认 /root/kunyu-backups）、
#           KUNYU_BACKUP_DAILY_KEEP（默认 14）、KUNYU_BACKUP_WEEKLY_KEEP（默认 4）。
# 14/4 是建议默认值，需主人授权时确认；命令行参数可覆盖。
#
# 安全边界：
#   * 默认 dry-run；无 --apply 不删任何文件。
#   * 匹配不到任何时间戳代次 -> 退出 2，绝不显示“清理完成”。
#   * 隐藏/临时条目（.staging-*、.pending-*）不匹配，不参与删除。
#   * 只处理 --root 下的直接代次；不跟随软链（-type d/-type f）。
set -euo pipefail
export LC_ALL=C

ROOT=${KUNYU_BACKUP_ROOT:-/root/kunyu-backups}
DAILY_KEEP=${KUNYU_BACKUP_DAILY_KEEP:-14}
WEEKLY_KEEP=${KUNYU_BACKUP_WEEKLY_KEEP:-4}
MODE=dry

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
say() { printf '%s %s\n' "$(ts)" "$*"; }
die() { printf '%s ERROR %s\n' "$(ts)" "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
用法：
  bash scripts/prune-backups.sh [--root DIR] [--daily-keep N] [--weekly-keep N] [--apply]

默认 dry-run：打印每个系列将保留/将删除的代次、文件数与合计字节，不写任何文件。
--apply 才真正删除；删除前请先保存一份 dry-run 输出供核对。

保留策略（可参数化，默认值为建议默认、待主人授权确认）：
  --daily-keep N   每个系列保留最新 N 个代次（默认 14）
  --weekly-keep N  其余代次里每个 ISO 周保留 1 个，最多 N 个周（默认 4）

匹配规则（不假设目录命名）：
  代次 = 文件名或目录名里带时间戳的条目，支持：
    20261214-033000 / 20261214T033000123456Z / 20261214 / 2026-12-14
  同一父目录 + 同一时间戳的多个文件（如 .bundle 与 .bundle.sha256）算一个代次；
  目录型代次（sqlite-<stamp>/、tts-speakers/<stamp>/）整目录算一个代次。
  隐藏/临时条目（以 . 开头）不匹配。

退出码：0 正常（含“无需删除”）；1 运行错误；2 未匹配到任何代次（先核对布局）。
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --apply) MODE=apply; shift ;;
    --root) [ $# -ge 2 ] || die "--root 需要目录参数"; ROOT=$2; shift 2 ;;
    --daily-keep) [ $# -ge 2 ] || die "--daily-keep 需要数字"; DAILY_KEEP=$2; shift 2 ;;
    --weekly-keep) [ $# -ge 2 ] || die "--weekly-keep 需要数字"; WEEKLY_KEEP=$2; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数：$1（--help 看用法）" ;;
  esac
done

case "$ROOT" in /*) ;; *) die "--root 必须是绝对路径（当前=$ROOT）";; esac
[ "$ROOT" != "/" ] || die "--root 不能是 /"

# 规范化：去掉末尾斜杠，避免 find 输出与比较用的 ROOT 不一致。
while [ "${ROOT%/}" != "$ROOT" ]; do ROOT=${ROOT%/}; done
[ -d "$ROOT" ] || die "备份根目录不存在：$ROOT"
[[ $DAILY_KEEP =~ ^[0-9]+$ ]] || die "--daily-keep 必须是非负整数"
[[ $WEEKLY_KEEP =~ ^[0-9]+$ ]] || die "--weekly-keep 必须是非负整数"
[ $((DAILY_KEEP + WEEKLY_KEEP)) -ge 1 ] || die "daily/weekly 不能同时为 0（会删掉全部匹配代次）"

token_of() {
  local b=$1
  if [[ $b =~ ([0-9]{8}[T-][0-9]{6}[0-9]{0,6}Z?) ]]; then printf '%s\n' "${BASH_REMATCH[1]}"; return 0; fi
  if [[ $b =~ ([0-9]{8}) ]]; then printf '%s\n' "${BASH_REMATCH[1]}"; return 0; fi
  if [[ $b =~ ([0-9]{4}-[0-9]{2}-[0-9]{2}) ]]; then printf '%s\n' "${BASH_REMATCH[1]}"; return 0; fi
  return 1
}

size_of() {
  if [ -d "$1" ]; then
    find "$1" -type f -printf '%s\n' 2>/dev/null | awk '{s+=$1} END{printf "%d\n", s+0}'
  else
    stat -c %s -- "$1" 2>/dev/null || wc -c < "$1" | tr -d ' '
  fi
}

mtime_of() { stat -c %Y -- "$1" 2>/dev/null || stat -f %m -- "$1"; }

iso_week() {
  local m=$1
  date -u -d "@$m" +%G-%V 2>/dev/null || date -u -r "$m" +%G-%V 2>/dev/null || die "无法把 mtime $m 转成 ISO 周"
}

hidden_or_staging() { case "$(basename "$1")" in .*) return 0 ;; *) return 1 ;; esac; }
ancestor_matched() {
  local p
  p=$(dirname "$1")
  while [ "$p" != "$ROOT" ] && [ "$p" != "/" ] && [ "$p" != "." ]; do
    [ -n "${DIR_MATCHED[$p]:-}" ] && return 0
    p=$(dirname "$p")
  done
  return 1
}

declare -A DIR_MATCHED=()
say "备份根目录：$ROOT（策略：daily-keep=$DAILY_KEEP，weekly-keep=$WEEKLY_KEEP，模式=$MODE）"

# 第一遍：目录型代次（整目录算一个代次），记录后用于跳过其内部文件。
while IFS= read -r p; do
  [ -n "$p" ] || continue
  hidden_or_staging "$p" && continue
  token_of "$(basename "$p")" >/dev/null || continue
  DIR_MATCHED[$p]=1
done < <(find "$ROOT" -mindepth 1 -type d -print 2>/dev/null)

declare -A UNIT_SERIES=() UNIT_TOKEN=() UNIT_MTIME=() UNIT_BYTES=() UNIT_FILES=() UNIT_SEEN=()
declare -a SERIES_ORDER=()
declare -A SERIES_SEEN=() SERIES_UNITS=()
matched=0

while IFS=$'\t' read -r mt p; do
  [ -n "${p:-}" ] || continue
  hidden_or_staging "$p" && continue
  ancestor_matched "$p" && continue
  base=$(basename "$p")
  token=$(token_of "$base") || continue
  series_base=${base%.sha256}
  series="$(dirname "$p")/${series_base/$token/@}"
  uid="$series|$token"
  if [ -z "${UNIT_SEEN[$uid]:-}" ]; then
    UNIT_SEEN[$uid]=1
    UNIT_SERIES[$uid]=$series
    UNIT_TOKEN[$uid]=$token
    UNIT_MTIME[$uid]=$mt
    UNIT_BYTES[$uid]=0
    UNIT_FILES[$uid]=
    if [ -z "${SERIES_SEEN[$series]:-}" ]; then
      SERIES_SEEN[$series]=1
      SERIES_ORDER+=("$series")
      SERIES_UNITS[$series]=
    fi
    SERIES_UNITS[$series]+="$uid"$'\n'
  fi
  sz=$(size_of "$p")
  UNIT_BYTES[$uid]=$(( ${UNIT_BYTES[$uid]} + sz ))
  UNIT_FILES[$uid]+="$p"$'\n'
  matched=$((matched + 1))
done < <(find "$ROOT" -mindepth 1 \( -type d -o -type f \) -printf '%T@\t%p\n' 2>/dev/null | sort -t $'\t' -k1,1 -rn)

if [ "$matched" -eq 0 ]; then
  printf '%s ERROR 未匹配到任何备份代次（时间戳命名）：%s —— 先核对布局，未删除任何文件\n' "$(ts)" "$ROOT" >&2
  exit 2
fi

declare -a KEEP_UNITS=() DELETE_UNITS=()
keep_bytes=0 delete_bytes=0 keep_files=0 delete_files=0

for series in "${SERIES_ORDER[@]}"; do
  declare -a uids=()
  while IFS= read -r u; do [ -n "$u" ] && uids+=("$u"); done < <(printf '%s' "${SERIES_UNITS[$series]}")
  total=${#uids[@]}
  printf '\nSERIES %s（%d 个代次）\n' "$series" "$total"
  weekly_seen=0
  declare -A weeks=()
  for ((i = 0; i < total; i++)); do
    u=${uids[$i]}
    nfiles=$(printf '%s' "${UNIT_FILES[$u]}" | awk 'NF{n++} END{print n+0}')
    stamp=$(date -u -d "@${UNIT_MTIME[$u]}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -r "${UNIT_MTIME[$u]}" +%Y-%m-%dT%H:%M:%SZ)
    if [ "$i" -lt "$DAILY_KEEP" ]; then
      KEEP_UNITS+=("$u"); keep_bytes=$((keep_bytes + UNIT_BYTES[$u])); keep_files=$((keep_files + nfiles))
      printf '  KEEP   %s @%s  %s B / %s 文件\n' "$(basename "$series")" "${UNIT_TOKEN[$u]}" "${UNIT_BYTES[$u]}" "$nfiles"
    else
      week=$(iso_week "${UNIT_MTIME[$u]}")
      if [ -z "${weeks[$week]:-}" ] && [ "$weekly_seen" -lt "$WEEKLY_KEEP" ]; then
        weeks[$week]=1
        weekly_seen=$((weekly_seen + 1))
        KEEP_UNITS+=("$u"); keep_bytes=$((keep_bytes + UNIT_BYTES[$u])); keep_files=$((keep_files + nfiles))
        printf '  KEEP   %s @%s  周 %s  %s B / %s 文件\n' "$(basename "$series")" "${UNIT_TOKEN[$u]}" "$week" "${UNIT_BYTES[$u]}" "$nfiles"
      else
        DELETE_UNITS+=("$u"); delete_bytes=$((delete_bytes + UNIT_BYTES[$u])); delete_files=$((delete_files + nfiles))
        printf '  DELETE %s @%s  %s B / %s 文件\n' "$(basename "$series")" "${UNIT_TOKEN[$u]}" "${UNIT_BYTES[$u]}" "$nfiles"
      fi
    fi
  done
  unset weeks
done

printf '\n合计：匹配 %d 个条目；保留 %d 个文件 / %d B；删除 %d 个文件 / %d B\n' \
  "$matched" "$keep_files" "$keep_bytes" "$delete_files" "$delete_bytes"

if [ "${#DELETE_UNITS[@]}" -eq 0 ]; then
  say "无需删除（全部在保留窗口内）"
  exit 0
fi

if [ "$MODE" = dry ]; then
  say "dry-run：以上 DELETE 条目未删除；核对命名/层级无误后加 --apply"
  printf '将删除明细：\n'
  for u in "${DELETE_UNITS[@]}"; do
    while IFS= read -r p; do [ -n "$p" ] && printf '  rm %s\n' "$p"; done < <(printf '%s' "${UNIT_FILES[$u]}")
  done
  exit 0
fi

say "--apply：开始删除 ${#DELETE_UNITS[@]} 个代次"
for u in "${DELETE_UNITS[@]}"; do
  while IFS= read -r p; do
    [ -n "$p" ] || continue
    if [ -d "$p" ]; then rm -rf -- "$p"; else rm -f -- "$p"; fi
    say "已删除 $p"
  done < <(printf '%s' "${UNIT_FILES[$u]}")
done
say "清理完成：删除 $delete_files 个文件 / $delete_bytes B；保留 $keep_files 个文件 / $keep_bytes B"
