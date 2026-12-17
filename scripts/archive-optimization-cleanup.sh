#!/usr/bin/env bash
# 归档优化产物（#271 第二批）：默认 dry-run，只打印计划；--apply 才“复制 → 校验 → 删源”。
#
# 归档根（默认）：/mnt/data2/kunyu-archive-20261215/<组>/<运行时间戳>/
# 组：model_compile | deploy-packages | gates | tmp
#
# 设计取舍（为什么不是 mv 源到归档根）：
#   /root/kunyu-app 与 /mnt/data2 可能不在同一文件系统，跨盘 mv 会退化成
#   “再复制一遍 + 删源”，中断时源只剩一半。这里固定为：cp -a → 文件数 /
#   文件字节 / 逐文件 sha256 三项校验 → 通过后才删源；任何失败只删目标副本，
#   源不动（trap 自动回滚，不留半成品）。
#
# 依赖：bash 4+、GNU findutils（find -printf、sort -z）、GNU coreutils
# （sha256sum/cp/mv/rm/df/du/date）。无第三方工具、不连网络。
#
# 文档：deploy/docs/OPS-DISK-20261215.md（清单、回滚、验收）。
set -euo pipefail
set -E
shopt -s nullglob
export LC_ALL=C

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
ROOT=${KUNYU_ARCHIVE_REPO:-$(cd "$SCRIPT_DIR/.." && pwd -P)}
TARGET=${KUNYU_ARCHIVE_TARGET:-/mnt/data2/kunyu-archive-20261215}
BACKUP_DIR=${KUNYU_BACKUP_DIR:-/root/kunyu-backups}
KEEP_GATES=${KUNYU_ARCHIVE_KEEP_GATES:-3}
TMP_DAYS=${KUNYU_ARCHIVE_TMP_DAYS:-7}
MODE=dry                 # dry | apply | ref-check
VERBOSE=0
RUN_TS=$(date -u +%Y%m%dT%H%M%SZ)

PHASE=preflight          # preflight|copying|verify|publishing|deleting|done
STAGING=
WORK=
PUBLISHED=

# 组内候选：源路径与归档内相对路径成对出现（组 4 的源是单个文件）。
GSRC=()
GREL=()
GKEEP=()
REF_DIRTY=0
ARCHIVED_ANY=0

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
say() { printf '%s %s\n' "$(ts)" "$*"; }
warn() { printf '%s WARN %s\n' "$(ts)" "$*" >&2; }
pass() { printf '%s PASS %s\n' "$(ts)" "$*"; }
bad() { printf '%s FAIL %s\n' "$(ts)" "$*"; }
die() { printf '%s ERROR %s\n' "$(ts)" "$*" >&2; rollback_phase || true; exit 1; }
plan() { printf '%s DRY  + %s\n' "$(ts)" "$*"; }
vlog() { [ "$VERBOSE" = 1 ] && say "  · $*" || true; }

# ---------- 基础工具 ----------

usage() {
  cat <<'EOF'
用法：
  bash scripts/archive-optimization-cleanup.sh             # dry-run（默认）：只打印计划，不写任何文件
  bash scripts/archive-optimization-cleanup.sh --apply     # 执行：复制 → 校验 → 删源（维护窗口）
  bash scripts/archive-optimization-cleanup.sh --ref-check # 只跑组 1 的引用检查，输出后退出
  bash scripts/archive-optimization-cleanup.sh --help

参数：
  --apply            真正执行；不带时永远 dry-run（移动/删除量 0）
  --dry-run          显式 dry-run（与默认相同；写在 --apply 之后可覆盖回 dry-run）
  --target DIR       归档根（默认 /mnt/data2/kunyu-archive-20261215；环境变量 KUNYU_ARCHIVE_TARGET）
  --keep-gates N     组 3 保留最近 N 份，其余归档（默认 3；至少 1）
  --tmp-days N       组 4 只归档 mtime 超过 N 天的文件（默认 7）
  --verbose          每步多打印一行
  --ref-check        只做组 1 的只读引用检查并退出（0=无引用，1=有引用）
  -h, --help         本说明

组（每组的源都是仓库/机器上的“运行产物”，不进 git）：
  model_compile       optimization/model_compile/{render,asr}
                      归档前重新做一次只读引用检查（py/yaml/sh/service/timer/json + systemd Environment）；
                      有引用则拒绝归档（dry-run 打印 BLOCKED，--apply 跳过该组）。
  deploy-packages     /root/kunyu-backups/kunyu-deploy-package-20261204-*，
                      名字含 final 的（含 *offline-final*）保留，其余归档。
  gates               meeting_host/gates 下按 mtime 保留最近 N 份，其余归档；
                      meeting_host/baseline 是门禁基线，永不归档（只在输出里列出）。
  tmp                 meeting_host/tmp 下 mtime > N 天的普通文件。

归档目录结构（--apply 后）：
  <target>/<组>/<运行时间戳>/
      <归档内容>（model_compile 下是 render/ asr/；deploy-packages 下是包名目录；
                  gates 下是保留-3 份之外的时间戳目录；tmp 下按 tmp 内相对路径）
      MANIFEST.sha256   逐文件 sha256（相对路径，不含本文件与 INFO.txt）
      INFO.txt          组、源清单、文件数/字节、创建时间、df、恢复命令

校验（三项全过才删源）：
  1) 文件数一致；2) 普通文件字节数一致；3) sha256 逐文件清单一致（另比软链数量）。
  复制前打 marker，校验时发现源内有“比 marker 新”的文件即拒绝删源（防边写边归档）。

自动回滚：
  复制/校验阶段任何失败 → 删除 <target>/<组>/.staging-<时间戳>，源保持原样，退出码 1。
  发布（mv -T）之后的删源失败 → 已校验副本保留，按 INFO.txt 的恢复命令补回源。

测试用环境变量（生产不要设置）：
  KUNYU_ARCHIVE_REPO             覆盖仓库根（默认脚本上级目录）
  KUNYU_ARCHIVE_TARGET           覆盖归档根
  KUNYU_BACKUP_DIR               覆盖 /root/kunyu-backups
  KUNYU_ARCHIVE_KEEP_GATES / KUNYU_ARCHIVE_TMP_DAYS  同 --keep-gates / --tmp-days
  KUNYU_ARCHIVE_ALLOW_DIRTY=1    --apply 时允许 git status 非空
  KUNYU_ARCHIVE_ALLOW_CHANGED=1  允许源在复制后仍有写入（默认拒绝）
  KUNYU_ARCHIVE_TEST_FAULT=verify 故意从目标副本删一个文件（只用于验证回滚）

退出码：0 全部完成/无候选；1 失败（已自动回滚该组）。
EOF
}

human() {
  awk -v b="${1:-0}" 'BEGIN{split("B KiB MiB GiB TiB",u," "); i=1;
    while (b >= 1024 && i < 5) { b /= 1024; i++ }
    printf "%.2f %s", b, u[i]}'
}

tree_files() { find "$1" -type f 2>/dev/null | wc -l | tr -d ' '; }
tree_links() { find "$1" -type l 2>/dev/null | wc -l | tr -d ' '; }
tree_bytes() {
  find "$1" -type f -printf '%s\n' 2>/dev/null | awk '{s += $1} END {printf "%d\n", s + 0}'
}
du_bytes() { du -sb "$1" 2>/dev/null | cut -f1 || printf '0\n'; }
df_used_root() { df -B1 / | awk 'NR == 2 {print $3}'; }
dfs_used() { df -B1 "$1" 2>/dev/null | awk 'NR == 2 {print $3}'; }
avail_bytes() { df -P -B1 "$1" 2>/dev/null | awk 'NR == 2 {print $4}'; }
nearest_existing() {
  local p=$1
  while [ ! -e "$p" ] && [ "$p" != "/" ]; do p=$(dirname "$p"); done
  printf '%s\n' "$p"
}
mkdir_parent() { mkdir -p -- "$(dirname "$1")"; }

# 逐文件 sha256，输出 "<hash>  <相对路径>"（不含 ./）。
hash_tree() {
  ( cd "$1" && find . -type f -print0 | sort -z | xargs -0 -r sha256sum -- ) |
    sed 's#^\([0-9a-f]\{64\}\)  \./#\1  #'
}

# 多源合并：参数成对 <src> <归档内相对前缀>，输出全局同格式清单。
hash_pairs() {
  while [ $# -ge 2 ]; do
    local src=$1 rel=$2 f line
    shift 2
    if [ -d "$src" ]; then
      ( cd "$src" && find . -type f -print0 | sort -z | xargs -0 -r sha256sum -- ) |
        while IFS= read -r line; do
          f=${line#*  }
          f=${f#./}
          printf '%s  %s/%s\n' "${line%%  *}" "$rel" "$f"
        done
    elif [ -f "$src" ]; then
      line=$(sha256sum -- "$src")
      printf '%s  %s\n' "${line%%  *}" "$rel"
    else
      warn "源不存在或不是普通文件/目录：$src"
      return 1
    fi
  done
}

to_path_hash() {
  awk '{h = $1; sub(/^[0-9a-f]{64}  /, ""); print $0 "\t" h}'
}

# 清单比对（排序后逐行 diff）。
same_manifest() {
  local a=$1 b=$2 label=$3
  to_path_hash <"$a" | sort >"$WORK/cmp.a"
  to_path_hash <"$b" | sort >"$WORK/cmp.b"
  if ! diff -u "$WORK/cmp.a" "$WORK/cmp.b" >"$WORK/cmp.diff"; then
    bad "$label：sha256 清单不一致（差异前 20 行）"
    head -20 "$WORK/cmp.diff" | sed 's/^/    /' >&2 || true
    return 1
  fi
  pass "$label：sha256 清单一致（$(wc -l <"$WORK/cmp.a" | tr -d ' ') 个文件）"
}

reset_group() { GSRC=(); GREL=(); GKEEP=(); }
add_item() { GSRC+=("$1"); GREL+=("$2"); }

# ---------- 各组候选 ----------

list_model_compile() {
  local d="$ROOT/optimization/model_compile" n missing=()
  for n in render asr; do
    if [ -d "$d/$n" ]; then add_item "$d/$n" "$n"; else missing+=("$n"); fi
  done
  if [ ${#missing[@]} -gt 0 ]; then
    warn "optimization/model_compile 缺目录：${missing[*]}（这些名字不参与归档）"
  fi
}

# 只读扫描：在 root 下按扩展名找包含固定串的文件。
# 用 find + grep -qF 而不是 grep -r --include：git-bash 的 grep 与 GNU grep 对
# 递归包含/排除参数的处理不一致，这里只依赖 POSIX 行为。
ref_scan() { # $1=root $2=固定串，其余=扩展名（不带点）
  local root=$1 pat=$2 ext f first=1
  shift 2
  local -a expr=()
  for ext in "$@"; do
    [ "$first" = 1 ] || expr+=(-o)
    expr+=(-name "*.$ext")
    first=0
  done
  while IFS= read -r -d '' f; do
    if grep -qF -- "$pat" "$f" 2>/dev/null; then printf '%s\n' "$f"; fi
  done < <(find "$root" \( -name .git -o -name model_compile \) -prune -o -type f \
    \( "${expr[@]}" \) ! -name archive-optimization-cleanup.sh -print0 2>/dev/null)
}

# 组 1 的引用检查：仓库代码 + systemd Environment（只读）。
ref_check_model_compile() {
  local probe="$ROOT"
  say "[引用检查] 仓库代码扫描（py/yaml/yml/sh/service/timer/json；排除 .git、model_compile 目录本身与本脚本）"
  say "  cmd: find $probe \\( -name .git -o -name model_compile \\) -prune -o -type f \\( -name '*.py' -o -name '*.yaml' -o -name '*.yml' -o -name '*.sh' -o -name '*.service' -o -name '*.timer' -o -name '*.json' \\) ! -name archive-optimization-cleanup.sh -print0 | xargs -0 grep -lF 'optimization/model_compile'"
  local hits
  hits=$(ref_scan "$probe" 'optimization/model_compile' py yaml yml sh service timer json || true)
  if [ -z "$hits" ]; then
    pass "仓库代码引用：0 个文件"
  else
    bad "仓库代码引用：$(printf '%s\n' "$hits" | wc -l | tr -d ' ') 个文件（拒绝归档组 1）"
    printf '%s\n' "$hits" | sed 's/^/    /' >&2
    REF_DIRTY=1
  fi

  say "[引用检查] systemd Environment 扫描（systemctl cat kunyu-app musetalk-render）"
  if command -v systemctl >/dev/null 2>&1 && systemctl cat kunyu-app >/dev/null 2>&1; then
    local units
    units=$( { systemctl cat kunyu-app musetalk-render 2>/dev/null || true; } |
      grep -E 'model_compile' || true)
    if [ -z "$units" ]; then
      pass "systemd 单元：0 处 model_compile 引用"
    else
      bad "systemd 单元有 model_compile 引用（拒绝归档组 1）"
      printf '%s\n' "$units" | sed 's/^/    /' >&2
      REF_DIRTY=1
    fi
  else
    warn "systemd 不可用（非 150 或未装 systemctl）：未检查 Environment；在 150 上 --apply 会重新检查"
  fi

  say "[引用检查] 文档引用（*.md，仅提示、不阻塞）"
  local md
  md=$(ref_scan "$probe" 'optimization/model_compile' md | head -20 || true)
  if [ -z "$md" ]; then
    say "  md 引用：0 个文件"
  else
    say "  md 引用：$(printf '%s\n' "$md" | wc -l | tr -d ' ') 个文件（历史报告，只说明来源）"
    printf '%s\n' "$md" | sed 's/^/    /'
  fi

  [ "$REF_DIRTY" = 0 ]
}


list_deploy_packages() {
  local d="$BACKUP_DIR" p base
  if [ ! -d "$d" ]; then
    warn "备份目录不存在：$d（组 2 跳过）"
    return 0
  fi
  for p in "$d"/kunyu-deploy-package-20261204-*; do
    [ -e "$p" ] || continue
    base=${p##*/}
    case "$base" in
      *final*) GKEEP+=("$base"); continue ;;
    esac
    if [ -d "$p" ]; then add_item "$p" "$base"; else warn "不是目录，跳过：$p"; fi
  done
}

list_gates() {
  local d="$ROOT/meeting_host/gates" i n p
  if [ -d "$ROOT/meeting_host/baseline" ]; then
    GKEEP+=("meeting_host/baseline（门禁基线，永不归档）")
  fi
  if [ ! -d "$d" ]; then
    warn "门禁目录不存在：$d（组 3 跳过）"
    return 0
  fi
  local -a entries=("$d"/*)
  n=${#entries[@]}
  if [ "$n" = 0 ]; then
    warn "门禁目录为空：$d（组 3 无候选）"
    return 0
  fi
  local -a sorted=()
  mapfile -t sorted < <(ls -1dt -- "${entries[@]}" 2>/dev/null || true)
  n=${#sorted[@]}
  for ((i = 0; i < n; i++)); do
    p=${sorted[$i]}
    if [ "$i" -lt "$KEEP_GATES" ]; then
      GKEEP+=("${p#"$d"/}（最近 $((i + 1)) 份，保留）")
      continue
    fi
    add_item "$p" "${p#"$d"/}"
  done
}

list_tmp() {
  local d="$ROOT/meeting_host/tmp" p rel
  if [ ! -d "$d" ]; then
    warn "临时目录不存在：$d（组 4 跳过）"
    return 0
  fi
  while IFS= read -r -d '' p; do
    rel=${p#"$d"/}
    add_item "$p" "$rel"
  done < <(find "$d" -type f -mmin +$((TMP_DAYS * 1440)) -print0 2>/dev/null | sort -z)
}

# ---------- 前置检查 ----------

preflight() {
  local expect=$1 fail=0 out c
  say "== 前置检查（$expect）：ROOT=$ROOT TARGET=$TARGET RUN=$RUN_TS KEEP_GATES=$KEEP_GATES TMP_DAYS=$TMP_DAYS =="

  for c in find sort sha256sum cp mv rm df du awk sed date; do
    if ! command -v "$c" >/dev/null 2>&1; then
      bad "缺少命令：$c"
      fail=1
    fi
  done
  if ! find "$ROOT" -maxdepth 0 -printf '' >/dev/null 2>&1; then
    bad "find 不支持 -printf（需要 GNU findutils；macOS 需 gfind）"
    fail=1
  fi
  if ! printf '' | sort -z >/dev/null 2>&1; then
    bad "sort 不支持 -z（需要 GNU coreutils）"
    fail=1
  fi

  if git -C "$ROOT" rev-parse --git-dir >/dev/null 2>&1; then
    out=$(git -C "$ROOT" status --porcelain 2>/dev/null || true)
    if [ -z "$out" ]; then
      pass "git status --porcelain 为空"
    elif [ "${KUNYU_ARCHIVE_ALLOW_DIRTY:-}" = 1 ]; then
      warn "git status --porcelain 非空（$(printf '%s\n' "$out" | wc -l | tr -d ' ') 项）：KUNYU_ARCHIVE_ALLOW_DIRTY=1 放行"
      printf '%s\n' "$out" | sed 's/^/    /' >&2
    else
      bad "git status --porcelain 非空（$(printf '%s\n' "$out" | wc -l | tr -d ' ') 项）：执行前需工作区干净"
      printf '%s\n' "$out" | sed 's/^/    /' >&2
      fail=1
    fi
  else
    warn "ROOT 不是 git 仓库（$ROOT）：跳过 git 检查（仅测试覆盖会出现）"
  fi

  case "$TARGET" in
    /mnt/data | /mnt/data/*)
      die "目标 $TARGET 在 /mnt/data 下：它不是独立挂载，拒绝执行（目标盘是 /mnt/data2）" ;;
  esac
  case "$TARGET/" in
    "$ROOT"/*) die "目标 $TARGET 在仓库内（$ROOT）：拒绝执行" ;;
  esac

  local probe
  probe=$(nearest_existing "$TARGET")
  if [ "$probe" = "$TARGET" ]; then
    pass "目标根已存在：$TARGET（可用 $(avail_bytes "$TARGET") 字节）"
  elif [ -d "$probe" ]; then
    say "目标根未创建：$TARGET（最近存在路径 $probe，可用 $(avail_bytes "$probe") 字节）"
  else
    bad "目标路径不可达：$probe"
    fail=1
  fi
  say "df -B1 / 当前：$(df -B1 / | awk 'NR == 2 {print "total=" $2 " used=" $3 " avail=" $4}')"

  if [ "$fail" = 1 ]; then
    if [ "$expect" = enforce ]; then
      die "前置检查未通过：未做任何写操作"
    fi
    warn "前置检查有 FAIL：dry-run 仍以 0 退出；--apply 会拒绝执行"
  fi
}

# ---------- 计划输出 ----------

print_group_plan() {
  local group=$1 n=${#GSRC[@]} i src rel files bytes tf=0 tb=0
  for ((i = 0; i < n; i++)); do
    src=${GSRC[$i]}
    rel=${GREL[$i]}
    files=$(tree_files "$src")
    bytes=$(tree_bytes "$src")
    tf=$((tf + files))
    tb=$((tb + bytes))
    say "  - $src"
    say "      文件 $files 个（软链 $(tree_links "$src") 个），普通文件 $bytes 字节（$(human "$bytes")），mtime $(date -u -r "$src" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || printf '?')"
    say "      du -sb $(du_bytes "$src")（目录项元数据，只作参考）"
  done
  say "  合计：文件 $tf 个，普通文件 $tb 字节（$(human "$tb")）；估算释放 $(human "$tb")（实际以 df 差值为准）"
  if [ ${#GKEEP[@]} -gt 0 ]; then
    say "  保留（不归档）："
    for i in "${GKEEP[@]}"; do say "    · $i"; done
  fi
  if [ "$MODE" = dry ]; then
    say "  动作（dry-run，未写任何文件）："
    for ((i = 0; i < n; i++)); do
      plan "cp -a -- ${GSRC[$i]} $TARGET/$group/$RUN_TS/${GREL[$i]}"
    done
    plan "sha256sum 逐文件清单 + 文件数 + 普通文件字节 三项校验（源 vs 目标）"
    plan "校验通过后发布：mv -T -- $TARGET/$group/.staging-$RUN_TS $TARGET/$group/$RUN_TS"
    for ((i = 0; i < n; i++)); do
      plan "rm -rf -- ${GSRC[$i]}（仅在发布后；校验失败只删目标副本）"
    done
    plan "打印 df -B1 / 删前/删后 与差值"
  fi
}

# ---------- 执行 ----------

# 每组的回滚动作：复制/校验/发布阶段失败 → 删目标副本；源在任何阶段都不动。
rollback_phase() {
  case "$PHASE" in
    copying | verify | publishing)
      if [ -n "$STAGING" ] && [ -d "$STAGING" ]; then
        rm -rf -- "$STAGING" && warn "已回滚：删除目标副本 $STAGING（源未改动）"
      fi
      if [ -n "$WORK" ] && [ -d "$WORK" ]; then
        rm -rf -- "$WORK"
      fi
      STAGING=
      ;;
    deleting)
      warn "校验通过的副本已发布在 $PUBLISHED；源删除中断，按 $PUBLISHED/INFO.txt 的恢复命令补回"
      ;;
  esac
}

on_error() {
  local rc=$?
  trap - ERR INT TERM
  rollback_phase
  exit "$rc"
}

apply_group() {
  local group=$1 n=${#GSRC[@]} i src rel tf=0 tb=0
  local stage_root="$TARGET/$group"
  local run_dir="$stage_root/$RUN_TS"
  STAGING="$stage_root/.staging-$RUN_TS"
  WORK="$stage_root/.work-$RUN_TS"

  for ((i = 0; i < n; i++)); do
    tf=$((tf + $(tree_files "${GSRC[$i]}")))
    tb=$((tb + $(tree_bytes "${GSRC[$i]}")))
  done

  mkdir -p -- "$stage_root"
  [ -w "$stage_root" ] || die "归档目录不可写：$stage_root"
  local avail
  avail=$(avail_bytes "$stage_root")
  if [ -z "$avail" ]; then die "df -P -B1 $stage_root 无可用空间读数"; fi
  if [ "$avail" -lt $((tb + tb / 100 + 33554432)) ]; then
    die "归档盘空间不足：需要约 $tb 字节（+1%），可用 $avail 字节（未做任何复制）"
  fi
  pass "空间足够：需要约 $tb 字节，归档盘可用 $avail 字节"

  if [ -e "$run_dir" ] || [ -e "$STAGING" ]; then
    die "目标已存在（同一时间戳的残留）：$run_dir / $STAGING（人工核对后删除再重跑）"
  fi
  mkdir -p -- "$STAGING" "$WORK"
  : >"$WORK/marker"

  PHASE=copying
  trap on_error ERR INT TERM

  for ((i = 0; i < n; i++)); do
    src=${GSRC[$i]}
    rel=${GREL[$i]}
    mkdir_parent "$STAGING/$rel"
    say "+ cp -a -- $src $STAGING/$rel"
    cp -a -- "$src" "$STAGING/$rel"
    vlog "copied $(basename "$src") -> $rel"
  done

  if [ "${KUNYU_ARCHIVE_TEST_FAULT:-}" = verify ]; then
    local victim
    victim=$(find "$STAGING" -type f -print -quit 2>/dev/null || true)
    if [ -n "$victim" ]; then
      rm -f -- "$victim"
      warn "TEST-FAULT：已从目标副本删除 $victim（模拟校验失败）"
    fi
  fi

  PHASE=verify
  say "+ 校验：文件数、普通文件字节、sha256 逐文件清单、软链数量"
  local -a pairs=()
  for ((i = 0; i < n; i++)); do
    pairs+=("${GSRC[$i]}" "${GREL[$i]}")
  done
  hash_pairs "${pairs[@]}" >"$WORK/expected.sha256"
  hash_tree "$STAGING" >"$WORK/actual.sha256"
  same_manifest "$WORK/expected.sha256" "$WORK/actual.sha256" "sha256" || die "校验失败：目标副本与源不一致（已删目标副本，源未改动）"

  local sf=0 sb=0 df=0 db=0 sl=0 dl=0
  for ((i = 0; i < n; i++)); do
    sf=$((sf + $(tree_files "${GSRC[$i]}")))
    sb=$((sb + $(tree_bytes "${GSRC[$i]}")))
    sl=$((sl + $(tree_links "${GSRC[$i]}")))
  done
  df=$(tree_files "$STAGING")
  db=$(tree_bytes "$STAGING")
  dl=$(tree_links "$STAGING")
  if [ "$sf" != "$df" ] || [ "$sb" != "$db" ] || [ "$sl" != "$dl" ]; then
    die "校验失败：文件数 $sf/$df，字节 $sb/$db，软链 $sl/$dl（已删目标副本，源未改动）"
  fi
  pass "文件数 $sf 一致；普通文件字节 $sb 一致；软链 $sl 一致"

  local newer
  newer=$(find "${GSRC[@]}" -type f -newer "$WORK/marker" -print -quit 2>/dev/null || true)
  if [ -n "$newer" ]; then
    if [ "${KUNYU_ARCHIVE_ALLOW_CHANGED:-}" = 1 ]; then
      warn "源在复制后仍有写入（KUNYU_ARCHIVE_ALLOW_CHANGED=1 放行）：$newer"
    else
      die "源在复制后仍有写入：$newer（拒绝删源；确认无写入后重跑）"
    fi
  fi

  cp -- "$WORK/actual.sha256" "$STAGING/MANIFEST.sha256"
  {
    printf 'group: %s\n' "$group"
    printf 'run: %s\n' "$RUN_TS"
    printf 'repo: %s\n' "$ROOT"
    printf 'archive: %s\n' "$run_dir"
    printf 'created: %s\n' "$(ts)"
    printf 'files: %s\nfile_bytes: %s\nsymlinks: %s\n' "$sf" "$sb" "$sl"
    printf 'sha256: MANIFEST.sha256（逐文件，相对路径；不含 MANIFEST 与 INFO 本身）\n'
    printf 'verified: 文件数 / 普通文件字节 / sha256 清单 / 软链数量 四项，通过后才删源\n'
    printf 'sources:\n'
    for ((i = 0; i < n; i++)); do printf '  %s\n' "${GSRC[$i]}"; done
    printf 'restore:\n'
    for ((i = 0; i < n; i++)); do
      printf '  cp -a %s %s\n' "$run_dir/${GREL[$i]}" "$(dirname "${GSRC[$i]}")"
    done
  } >"$STAGING/INFO.txt"

  PHASE=publishing
  say "+ mv -T -- $STAGING $run_dir"
  mv -T -- "$STAGING" "$run_dir"
  PUBLISHED=$run_dir
  pass "已发布：$run_dir"
  ARCHIVED_ANY=1

  PHASE=deleting
  local before after
  before=$(df_used_root)
  for ((i = 0; i < n; i++)); do
    src=${GSRC[$i]}
    say "+ rm -rf -- $src"
    rm -rf -- "$src"
    if [ -e "$src" ] || [ -L "$src" ]; then
      die "源删除不完整：$src（副本在 $run_dir，按 INFO.txt 恢复）"
    fi
  done
  after=$(df_used_root)
  say "df -B1 / 删前已用 $before 字节 → 删后 $after 字节，差值 $((before - after)) 字节（$(human $((before - after)))）"
  say "df -B1 $stage_root：$(dfs_used "$stage_root") 字节已用（归档写入侧）"
  {
    printf 'deleted_at: %s\n' "$(ts)"
    printf 'df_root_used_before: %s\ndf_root_used_after: %s\ndf_root_delta: %s\n' \
      "$before" "$after" "$((before - after))"
    printf 'status: done（源已删除；恢复命令见上）\n'
  } >>"$PUBLISHED/INFO.txt"

  trap - ERR INT TERM
  PHASE=done
  rm -rf -- "$WORK"
  STAGING=
}

run_group() {
  local group=$1 list_fn=$2 n
  reset_group
  "$list_fn"
  say ""
  say "== 组 $group =="
  n=${#GSRC[@]}
  if [ "$n" = 0 ]; then
    say "  无候选条目（跳过）"
    for i in "${GKEEP[@]}"; do say "  保留：$i"; done
    return 0
  fi
  if [ "$group" = model_compile ] && [ "$REF_DIRTY" = 1 ]; then
    if [ "$MODE" = apply ]; then
      warn "组 model_compile 有代码/systemd 引用：跳过，不归档"
      return 0
    fi
    say "  BLOCKED：有代码/systemd 引用；--apply 将跳过该组（dry-run 只展示计划）"
  fi
  print_group_plan "$group"
  if [ "$MODE" = apply ]; then
    apply_group "$group"
    say "组 $group 完成"
  fi
}

# ---------- 入口 ----------

while [ $# -gt 0 ]; do
  case "$1" in
    --apply) MODE=apply; shift ;;
    --dry-run) MODE=dry; shift ;;
    --target) [ $# -ge 2 ] || die "--target 需要目录参数"; TARGET=$2; shift 2 ;;
    --keep-gates) [ $# -ge 2 ] || die "--keep-gates 需要数字参数"; KEEP_GATES=$2; shift 2 ;;
    --tmp-days) [ $# -ge 2 ] || die "--tmp-days 需要数字参数"; TMP_DAYS=$2; shift 2 ;;
    --verbose | -v) VERBOSE=1; shift ;;
    --ref-check) MODE=ref-check; shift ;;
    -h | --help) usage; exit 0 ;;
    *) die "未知参数：$1（--help 看用法）" ;;
  esac
done

case "$KEEP_GATES" in '' | *[!0-9]*) die "--keep-gates 必须是正整数（当前=$KEEP_GATES）" ;; esac
case "$TMP_DAYS" in '' | *[!0-9]*) die "--tmp-days 必须是正整数（当前=$TMP_DAYS）" ;; esac
[ "$KEEP_GATES" -ge 1 ] || die "--keep-gates 至少 1（0 会把门禁产物全归档，拒绝）"
[ "$TMP_DAYS" -ge 1 ] || die "--tmp-days 至少 1（0 会把 tmp 里的新文件也归档，拒绝）"
case "$TARGET" in /*) ;; *) die "--target 必须是绝对路径（当前=$TARGET）" ;; esac

say "归档运行：mode=$MODE root=$ROOT target=$TARGET run=$RUN_TS"

if [ "$MODE" = ref-check ]; then
  if ref_check_model_compile; then
    say "引用检查：无代码/systemd 引用（0）"
    exit 0
  fi
  say "引用检查：有代码/systemd 引用（见上）"
  exit 1
fi

preflight "$([ "$MODE" = apply ] && printf enforce || printf report)"

ref_check_model_compile || true
say "引用检查结论：REF_DIRTY=$REF_DIRTY（1 = 组 1 在 --apply 时会被跳过）"
if [ "$REF_DIRTY" = 1 ]; then
  warn "组 model_compile 在 --apply 时会被跳过（引用检查未通过）"
fi

run_group model_compile list_model_compile
run_group deploy-packages list_deploy_packages
run_group gates list_gates
run_group tmp list_tmp

say ""
if [ "$MODE" = dry ]; then
  say "dry-run 结束：未写任何文件、未删任何源"
elif [ "$ARCHIVED_ANY" = 1 ]; then
  say "apply 结束：各组已按 INFO.txt 落盘（详见 $TARGET/<组>/$RUN_TS/）"
else
  say "apply 结束：没有需要归档的条目（未删除任何文件）"
fi
