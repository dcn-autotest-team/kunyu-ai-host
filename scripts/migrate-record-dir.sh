#!/usr/bin/env bash
# 迁移目录（#271）：录像（默认 /root/kunyu-app/data/record）或备份（/root/kunyu-backups）
# 到 /mnt/data2，原位留软链。两阶段共用同一套校验/切换/回滚逻辑。
#
# 用法：
#   bash scripts/migrate-record-dir.sh                # dry-run（默认）：只打印计划 + 只读检查，不写任何文件
#   bash scripts/migrate-record-dir.sh --apply        # 真迁移（维护窗口；无会议/录制/转码）
#   bash scripts/migrate-record-dir.sh --rollback     # 校验目标完整 -> 删软链 -> 数据迁回原目录
#   bash scripts/migrate-record-dir.sh --help
#   bash scripts/migrate-record-dir.sh --src /root/kunyu-backups --dest /mnt/data2/kunyu-backups
#
# 环境变量（等价于 --src/--dest，供测试/自动化；生产保持默认）：
#   KUNYU_RECORD_SRC    默认 /root/kunyu-app/data/record
#   KUNYU_RECORD_DEST   默认 /mnt/data2/kunyu-record
#   KUNYU_RECORD_BAK    --rollback 的校验基准（默认自动找最新的 <SRC>.bak-*）
#
# 设计要点见 deploy/docs/OPS-INSTALL-271-20261214.md：
# * /mnt/data 不是独立挂载，命中前缀即拒绝；目标盘只有 /mnt/data2。
# * 迁移 = rsync -a 到目标盘隐藏暂存目录 -> 文件数/文件字节/顶层清单三项校验 ->
#   mv -T 发布目标 -> 临时软链 + mv -T 原子换链 -> 源目录改名 <SRC>.bak-<时间>（不删除）。
# * 中途失败源目录保持原样；切换阶段失败自动把 <SRC>.bak-* 改回 <SRC>。
set -euo pipefail
export LC_ALL=C

SRC=${KUNYU_RECORD_SRC:-/root/kunyu-app/data/record}
DEST=${KUNYU_RECORD_DEST:-/mnt/data2/kunyu-record}
MODE=dry          # dry | apply | rollback
PHASE=preflight   # preflight|copying|publishing|switching|switched|rollback-copying|rollback-switched|done
STAGE=
LINK_TMP=
BAK=
DEST_MOUNT=
SRC_BYTES=
BAKE=${KUNYU_RECORD_BAK:-}
RTMP=

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
say() { printf '%s %s\n' "$(ts)" "$*"; }
warn() { printf '%s WARN %s\n' "$(ts)" "$*" >&2; }
pass() { printf '%s PASS %s\n' "$(ts)" "$*"; }
bad() { printf '%s FAIL %s\n' "$(ts)" "$*"; }
die() { printf '%s ERROR %s\n' "$(ts)" "$*" >&2; exit 1; }
plan() { printf '%s DRY  + %s\n' "$(ts)" "$*"; }

cleanup_link_tmp() { [ -n "$LINK_TMP" ] && rm -f -- "$LINK_TMP" 2>/dev/null || true; }
trap cleanup_link_tmp EXIT

usage() {
  cat <<'EOF'
用法：
  bash scripts/migrate-record-dir.sh                # dry-run（默认，退出码 0，不做任何写操作）
  bash scripts/migrate-record-dir.sh --apply        # 真正迁移
  bash scripts/migrate-record-dir.sh --rollback     # 校验后迁回原目录
  bash scripts/migrate-record-dir.sh --help

前置条件（--apply 全部通过才动手）：
  1. /mnt/data2 是独立挂载：findmnt -T 有输出，且挂载点不是 / 或 /mnt/data；
  2. 源目录存在、非空、且不是软链（源已是软链说明已迁移，脚本打"已迁移"并退出 0）；
  3. 空间足够：源文件字节数 x1.1 <= 目标盘 df 可用字节；
  4. 目标路径不在 /mnt/data 前缀下（/mnt/data 不是独立挂载，命中即拒绝，dry-run 也拒绝）；
  5. 目标不存在，或已存在且与源逐项一致（失败重跑复用）；目标非空且不一致时拒绝覆盖。

参数：
  --src DIR      源目录（覆盖 KUNYU_RECORD_SRC；备份阶段用 /root/kunyu-backups）
  --dest DIR     目标目录（覆盖 KUNYU_RECORD_DEST；备份阶段用 /mnt/data2/kunyu-backups）
  --apply        执行迁移（不带时永远 dry-run）
  --rollback     回滚：先校验 DEST 与最新 <SRC>.bak-* 的文件数/文件字节/顶层清单，
                 缺一项或不等就拒绝并打印差异；通过后删链（删前再核对指向）→ rsync 到临时目录
                 → mv -T 原子迁回 → 复核源是真目录且与基线一致；DEST 数据保留
  -h, --help     打印本说明

环境变量（仅为本地测试覆盖路径；生产不要设置）：
  KUNYU_RECORD_SRC   默认 /root/kunyu-app/data/record
  KUNYU_RECORD_DEST  默认 /mnt/data2/kunyu-record
  KUNYU_RECORD_BAK   --rollback 的校验基准（默认自动找最新 <SRC>.bak-*）

风险：
  * 迁移期间会有一次极短窗口源路径不存在（两次 mv -T 之间），必须在无会议/无录制时执行；
  * 换盘后 inode/设备号变化，已打开的写句柄仍指旧目录；执行前先停应用写入（见 runbook）；
  * 脚本默认保留源数据为 <SRC>.bak-<时间>，不会删除；确认后才可人工清理，脚本不代删。
  * 迁移 /root/kunyu-backups 前先停 kunyu-backup*.timer，并确认没有 bundle/rsync 进程在写；
  * 目标盘只有 /mnt/data2；/mnt/data 不是独立挂载，命中前缀即拒绝（dry-run 也拒绝）。

回滚：
  bash scripts/migrate-record-dir.sh --rollback     # 目标校验不通过会拒绝，不会盲迁
EOF
}

require_abs() { case "$1" in /*) ;; *) die "$2 必须是绝对路径（当前=$1）";; esac; }

dir_abs() {
  local p=$1
  if [ -d "$p" ]; then (cd "$p" && pwd -P)
  elif [ -d "$(dirname "$p")" ]; then
    printf '%s/%s\n' "$(cd "$(dirname "$p")" && pwd -P)" "$(basename "$p")"
  else printf '%s\n' "$p"; fi
}

nearest_existing() {
  local p=$1
  while [ ! -e "$p" ] && [ "$p" != "/" ]; do p=$(dirname "$p"); done
  printf '%s\n' "$p"
}

mount_target() { findmnt -n -o TARGET -T "$1" 2>/dev/null || true; }

tree_files() { find "$1" -type f 2>/dev/null | wc -l | tr -d ' '; }
tree_bytes() {
  find "$1" -type f -printf '%s\n' 2>/dev/null | awk '{s+=$1} END{printf "%d\n", s+0}'
}
du_bytes() {
  du -sb "$1" 2>/dev/null | cut -f1 || du -sk "$1" 2>/dev/null | awk '{printf "%d\n", $1*1024}'
}
top_level() { find "$1" -mindepth 1 -maxdepth 1 -printf '%f\n' 2>/dev/null | sort; }

# 文件数 + 文件字节 + 顶层清单三项必须一致；du -sb 只作参考（目录项元数据可跨文件系统有差异）。
verify_trees() {
  local a=$1 b=$2 label=$3 fa fb sa sb ta tb
  fa=$(tree_files "$a"); fb=$(tree_files "$b")
  sa=$(tree_bytes "$a"); sb=$(tree_bytes "$b")
  ta=$(top_level "$a"); tb=$(top_level "$b")
  if [ "$fa" != "$fb" ] || [ "$sa" != "$sb" ] || [ "$ta" != "$tb" ]; then
    bad "$label：文件数 $fa/$fb，文件字节 $sa/$sb"
    if [ "$ta" != "$tb" ]; then
      diff <(printf '%s\n' "$ta") <(printf '%s\n' "$tb") | sed 's/^/    /' >&2 || true
    fi
    return 1
  fi
  say "$label：文件数 $fa，文件字节 $sa，顶层条目 $(printf '%s\n' "$ta" | awk 'NF{n++} END{print n+0}') 一致"
  say "du -sb 参考：$a=$(du_bytes "$a") $b=$(du_bytes "$b")（目录项元数据跨文件系统可不同，不作硬判据）"
}

space_free() {
  local target=${1:-$DEST} probe avail_kb avail
  probe=$(nearest_existing "$target")
  avail_kb=$(df -P -k "$probe" 2>/dev/null | awk 'NR==2{print $4}')
  [ -n "$avail_kb" ] || return 3
  avail=$((avail_kb * 1024))
  [ "$avail" -ge $(( SRCEXPECT_BYTES * 11 / 10 )) ]
}

already_migrated() {
  [ -L "$SRC" ] || return 1
  local t d
  t=$(readlink -f "$SRC" 2>/dev/null || true)
  d=$(dir_abs "$DEST")
  [ -n "$t" ] && [ "$t" = "$d" ] && [ -d "$DEST" ]
}

on_error() {
  local rc=$?
  trap - ERR INT TERM
  case "$PHASE" in
    copying|publishing)
      if [ -n "$STAGE" ] && [ -d "$STAGE" ]; then
        rm -rf -- "$STAGE" && warn "已清理未完成的临时副本 $STAGE（源目录未改动）"
      fi
      if [ "$PHASE" = publishing ] && [ -d "$DEST" ]; then
        warn "目标 $DEST 已就位但尚未切换；源目录保持原样，修复后重跑会复用"
      fi
      warn "拷贝阶段失败：源目录未改动（当前目录侧）"
      ;;
    switching|switched)
      if [ -L "$SRC" ]; then rm -f -- "$SRC" && warn "已移除临时软链 $SRC"; fi
      if [ -n "$BAK" ] && [ -d "$BAK" ] && [ ! -e "$SRC" ]; then
        mv -T -- "$BAK" "$SRC" && warn "已回退：$BAK -> $SRC（源目录恢复原样）"
      fi
      warn "切换失败；目标副本保留在 $DEST，可重跑或 --rollback（若软链已就位）"
      ;;
  esac
  exit "$rc"
}

on_rollback_error() {
  local rc=$?
  trap - ERR INT TERM
  if [ -n "$RTMP" ] && [ -d "$RTMP" ]; then
    rm -rf -- "$RTMP" 2>/dev/null || true
    warn "已清理未完成的迁回临时目录 $RTMP"
  fi
  if [ ! -e "$SRC" ] && [ ! -L "$SRC" ]; then
    if [ -d "$DEST" ]; then
      if ln -s -- "$DEST" "$SRC" 2>/dev/null; then
        warn "迁回失败：源路径恢复为软链 $SRC -> $DEST（当前在链侧，$DEST 未动）"
      else
        warn "迁回失败且恢复软链失败：$SRC 缺失（当前无源路径），需人工处理；$DEST 未动"
      fi
    else
      warn "迁回失败且源路径缺失、$DEST 不存在：无法自动恢复，需人工处理"
    fi
  elif [ -L "$SRC" ]; then
    warn "迁回失败：源路径仍是软链 $SRC（当前在链侧，$DEST 未动）"
  else
    warn "迁回失败：源路径已是真目录 $SRC（当前在目录侧，可能不完整）；$DEST 与 $BAKE 保留，需人工核对"
  fi
  exit "$rc"
}

preflight() {
  local expect=$1 fail=0 probe
  probe=$(nearest_existing "$DEST")
  say "== 前置检查（$expect）：SRC=$SRC DEST=$DEST =="

  DEST_MOUNT=$(mount_target "$probe")
  if [ -z "$DEST_MOUNT" ]; then
    bad "findmnt -T $probe 无输出（findmnt 缺失或未挂载）"; fail=1
  elif [ "$DEST_MOUNT" = "/" ]; then
    bad "目标挂载点是 /（$probe 落在系统盘，不是独立挂载）"; fail=1
  else
    case "$DEST_MOUNT" in
      /mnt/data|/mnt/data/*) bad "目标挂载点 $DEST_MOUNT 在 /mnt/data 下（非独立挂载）"; fail=1 ;;
      *) pass "目标真实挂载：$probe -> $DEST_MOUNT" ;;
    esac
  fi

  if [ ! -d "$SRC" ]; then bad "源目录不存在：$SRC"; fail=1
  elif [ -L "$SRC" ]; then bad "源是软链（应走幂等分支）：$SRC"; fail=1
  fi
  if [ -d "$SRC" ] && [ ! -L "$SRC" ] && [ -z "$(find "$SRC" -mindepth 1 -print -quit 2>/dev/null)" ]; then
    bad "源目录为空：$SRC"; fail=1
  fi

  if [ -d "$SRC" ] && [ ! -L "$SRC" ]; then
    SRC_BYTES=$(tree_bytes "$SRC")
    SRCEXPECT_BYTES=$SRC_BYTES
    if space_free; then
      pass "空间足够：源文件 $SRC_BYTES 字节，目标盘可用 $(df -P -k "$probe" 2>/dev/null | awk 'NR==2{printf "%d", $4*1024}') 字节"
    else
      case $? in
        3) bad "df -P -k $probe 无可用空间读数"; fail=1 ;;
        *) bad "目标盘空间不足：源 $SRC_BYTES 字节（需 x1.1）"; fail=1 ;;
      esac
    fi
  fi

  if ! command -v rsync >/dev/null 2>&1; then bad "缺 rsync（apt install rsync）"; fail=1; fi
  if [ ! -d "$(dirname "$DEST")" ]; then bad "目标父目录不存在：$(dirname "$DEST")（先挂 /mnt/data2 并建目录）"; fail=1; fi

  if [ "$fail" = 1 ]; then
    [ "$expect" = enforce ] && die "前置检查未通过：未做任何写操作"
    warn "前置检查有 FAIL：dry-run 仍以 0 退出；--apply 会拒绝执行"
  fi
}

# ---------- 迁移 ----------

apply_migrate() {
  preflight enforce
  plan_paths
  if [ -e "$STAGE" ] && [ -n "$(find "$STAGE" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ]; then
    die "临时目录残留：$STAGE（人工核对后删除再重跑，脚本不覆盖）"
  fi
  local reuse=0
  if [ -d "$DEST" ] && [ -n "$(find "$DEST" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ]; then
    say "目标已存在：先逐项校验是否就是完整副本"
    reuse=1
    verify_trees "$SRC" "$DEST" "已在位目标" || die "目标 $DEST 非空且与源不一致：拒绝覆盖，先人工核对"
  elif [ -e "$DEST" ]; then
    die "目标路径已存在但不是空目录：$DEST（人工处理）"
  fi

  if [ "$reuse" = 0 ]; then
    PHASE=copying
    trap on_error ERR INT TERM
    say "+ rsync -a -- $SRC/ $STAGE/"
    rsync -a -- "$SRC/" "$STAGE/"
    verify_trees "$SRC" "$STAGE" "暂存副本 vs 源" || die "暂存副本校验失败，源目录未改动"
    PHASE=publishing
    say "+ mv -T -- $STAGE $DEST"
    mv -T -- "$STAGE" "$DEST"
  else
    say "复用已校验的目标副本，跳过 rsync"
  fi

  PHASE=switching
  trap on_error ERR INT TERM
  BAK="$SRC.bak-$(date -u +%Y%m%d-%H%M%S)"
  while [ -e "$BAK" ]; do BAK="$BAK.$$"; done
  LINK_TMP="$(dirname "$SRC")/.$(basename "$SRC").link.$$"
  say "+ ln -s -- $DEST $LINK_TMP"
  ln -s -- "$DEST" "$LINK_TMP"
  say "+ mv -T -- $SRC $BAK"
  mv -T -- "$SRC" "$BAK"
  say "+ mv -T -- $LINK_TMP $SRC"
  mv -T -- "$LINK_TMP" "$SRC"
  PHASE=switched
  [ -L "$SRC" ] || die "切换后 $SRC 不是软链"
  [ "$(readlink -f "$SRC")" = "$(dir_abs "$DEST")" ] || die "软链指向 $(readlink -f "$SRC")，不是 $DEST"
  # 软链是起点时 find 默认不跟随，故用 DEST/BAK 校验；链接指向已单独核对。
  verify_trees "$DEST" "$BAK" "目标 vs 保留的源数据"
  trap - ERR INT TERM
  PHASE=done
  say "迁移完成：$SRC -> $DEST；源数据保留在 $BAK（确认后人工清理）"
}

plan_paths() {
  STAGE="$(dirname "$DEST")/.$(basename "$DEST").migrating"
  BAK="$SRC.bak-$(date -u +%Y%m%d-%H%M%S)"
  LINK_TMP="$(dirname "$SRC")/.$(basename "$SRC").link.<pid>"
}

dry_migrate() {
  preflight report
  plan_paths
  say "== 将执行（dry-run，未写任何文件） =="
  plan "rsync -a -- $SRC/ $STAGE/"
  plan "校验：文件数、文件字节、顶层清单（源 vs 暂存）"
  plan "mv -T -- $STAGE $DEST"
  plan "ln -s -- $DEST $LINK_TMP"
  plan "mv -T -- $SRC $BAK"
  plan "mv -T -- $LINK_TMP $SRC"
  plan "复校验：链接指向 $DEST + $DEST vs $BAK（软链起点不参与 find）"
  say "保持源数据：改名 $BAK（不删除）；失败自动回退源目录"
}

# ---------- 回滚 ----------

rollback() {
  [ -L "$SRC" ] || die "未迁移状态：$SRC 不是软链，无需回滚"
  local t d
  t=$(readlink -f "$SRC" 2>/dev/null || true)
  d=$(dir_abs "$DEST")
  [ "$t" = "$d" ] || die "软链指向 $t，不是 $DEST：先人工确认"
  [ -d "$DEST" ] || die "目标目录不存在：$DEST（数据可能已丢失，拒绝回滚）"

  if [ -n "$BAKE" ]; then BAKE=$(dir_abs "$BAKE"); fi
  if [ -z "$BAKE" ]; then
    BAKE=$(ls -d "$SRC".bak-* 2>/dev/null | sort | tail -1 || true)
    [ -n "$BAKE" ] && BAKE=$(dir_abs "$BAKE")
  fi
  [ -n "$BAKE" ] && [ -d "$BAKE" ] || die "找不到可校验的源数据副本（$SRC.bak-*）：拒绝回滚"

  verify_trees "$DEST" "$BAKE" "目标 vs 原数据副本" || die "目标数据不完整，拒绝回滚（差异见上，未改任何文件）"
  SRC_BYTES=$(tree_bytes "$DEST"); SRCEXPECT_BYTES=$SRC_BYTES
  space_free "$(dirname "$SRC")" || die "原目录所在盘空间不足，拒绝回滚（需 $SRC_BYTES x1.1）"

  RTMP="$(dirname "$SRC")/.$(basename "$SRC").rollback.$$"
  if [ "$MODE" = dry ]; then
    say "== 回滚计划（dry-run，未写任何文件） =="
    plan "复核链接：readlink $SRC == $DEST"
    plan "rm -f -- $SRC（先删链，删前再确认指向）"
    plan "rsync -a -- $DEST/ $RTMP/"
    plan "校验：$RTMP vs $BAKE（迁移前基线，文件数/文件字节/顶层清单）"
    plan "mv -T -- $RTMP $SRC"
    plan "复核：$SRC 是真目录（非软链）且与 $BAKE 一致"
    say "目标 $DEST 保留；失败恢复为链侧或目录侧的确定状态"
    return 0
  fi

  PHASE=rollback-copying
  trap on_rollback_error ERR INT TERM
  # 删链前最后一次确认：指向不符就拒绝，不进入任何写操作。
  [ -L "$SRC" ] || die "删链前复核：$SRC 不是软链（未改任何文件）"
  [ "$(readlink -f "$SRC")" = "$(dir_abs "$DEST")" ] || die "删链前复核：指向 $(readlink -f "$SRC")，不是 $DEST（未改任何文件）"
  say "+ rm -f -- $SRC（删链，数据在 $DEST）"
  rm -f -- "$SRC"
  say "+ rsync -a -- $DEST/ $RTMP/"
  rsync -a -- "$DEST/" "$RTMP/"
  verify_trees "$RTMP" "$BAKE" "迁回暂存 vs 迁移前基线"
  PHASE=rollback-switched
  say "+ mv -T -- $RTMP $SRC"
  mv -T -- "$RTMP" "$SRC"
  [ -d "$SRC" ] && [ ! -L "$SRC" ] || die "迁回后 $SRC 不是真目录"
  verify_trees "$SRC" "$BAKE" "迁回结果 vs 迁移前基线"
  trap - ERR INT TERM
  PHASE=done
  say "回滚完成：$SRC 是真目录（非软链）；$DEST 数据保留（确认后另行清理）；$BAKE 保留"
}

# ---------- 入口 ----------

while [ $# -gt 0 ]; do
  case "$1" in
    --apply) MODE=apply; shift ;;
    --rollback) MODE=rollback; shift ;;
    --src) [ $# -ge 2 ] || die "--src 需要目录参数"; SRC=$2; shift 2 ;;
    --dest) [ $# -ge 2 ] || die "--dest 需要目录参数"; DEST=$2; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数：$1（--help 看用法）" ;;
  esac
done

require_abs "$SRC" "KUNYU_RECORD_SRC"
require_abs "$DEST" "KUNYU_RECORD_DEST"
[ "$SRC" = "$DEST" ] && die "SRC 与 DEST 相同：$SRC"

# /mnt/data 不是独立挂载：命中即拒绝（dry-run 也拒绝，避免打印指向系统盘的计划）。
case "$DEST" in
  /mnt/data|/mnt/data/*)
    die "目标 $DEST 在 /mnt/data 下：它不是独立挂载，拒绝执行（目标盘是 /mnt/data2）" ;;
esac
case "$DEST/" in
  "$SRC"/*) die "DEST 在 SRC 之内（$DEST）：会自我递归，拒绝执行" ;;
esac

if [ -L "$SRC" ] && [ "$MODE" != rollback ]; then
  if already_migrated; then
    say "已迁移：$SRC -> $DEST（no-op，退出 0）"
    say "文件数 $(tree_files "$DEST")，文件字节 $(tree_bytes "$DEST")，du -sb $(du_bytes "$DEST")"
    exit 0
  fi
  die "源已是软链但指向 $(readlink -f "$SRC" 2>/dev/null || readlink "$SRC")，不是 $DEST：先人工确认"
fi

case "$MODE" in
  apply) apply_migrate ;;
  rollback) rollback ;;
  *) dry_migrate ;;
esac
