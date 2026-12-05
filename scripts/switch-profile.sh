#!/usr/bin/env bash
# 切换 150 的两套主持 Profile（stable / c2w），带备份、校验、失败自动回滚。
#
# 用法：
#   scripts/switch-profile.sh --status
#   scripts/switch-profile.sh --check
#   scripts/switch-profile.sh stable [--no-restart]
#   scripts/switch-profile.sh c2w [--no-restart]
#   scripts/switch-profile.sh --capture-current
#   scripts/switch-profile.sh --dry-run c2w
#   scripts/switch-profile.sh --rollback /root/kunyu-backups/profile-switch/<ts>
#
# 只改 config.yaml / .env 中 profile 涉及的键；不动数据、缓存、证书、其他密钥。
set -euo pipefail

ROOT="${KUNYU_ROOT:-/root/kunyu-app}"
PROFILE_DIR="${KUNYU_PROFILE_DIR:-$ROOT/deploy/profiles}"
SERVICE="${KUNYU_SERVICE:-kunyu-app}"
HEALTH_URL="${KUNYU_HEALTH_URL:-https://127.0.0.1:8010/api/host/status}"
C2W_HEALTH="${KUNYU_C2W_HEALTH:-http://127.0.0.1:18817/health}"
C2W_READY="${KUNYU_C2W_READY:-/tmp/kunyu-tts-c2w-ready}"
C2W_SERVICE="${KUNYU_C2W_SERVICE:-kunyu-tts-c2w}"
BACKUP_ROOT="${KUNYU_BACKUP_ROOT:-/root/kunyu-backups/profile-switch}"
CONFIG="$ROOT/config.yaml"
ENVFILE="$ROOT/.env"
ACTIVE="$ROOT/data/.active_profile"
CURRENT_PROFILE="$ROOT/data/profiles/current.json"

log() { printf '[profile] %s\n' "$*"; }
die() { printf '[profile] ERROR: %s\n' "$*" >&2; exit 1; }

usage() {
  sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
}

need_file() { [ -f "$1" ] || die "missing $1"; }

profile_json() {
  local name="$1"
  local path="$PROFILE_DIR/$name.json"
  if [ "$name" = "current" ] && [ -f "$CURRENT_PROFILE" ]; then
    printf '%s\n' "$CURRENT_PROFILE"
    return
  fi
  [ -f "$path" ] || die "unknown profile '$name' (no $path)"
  printf '%s\n' "$path"
}

# 读当前 config.yaml / .env 中 profile 涉及的键（只打印，不修改）
show_current() {
  local keys_config keys_env
  keys_config=$(python3 - "$PROFILE_DIR" <<'PY'
import json,glob,os,sys
keys=set()
for p in glob.glob(os.path.join(sys.argv[1],'*.json')):
    try: d=json.load(open(p))
    except Exception: continue
    keys.update((d.get('config') or {}).keys())
print(' '.join(sorted(keys)))
PY
)
  keys_env=$(python3 - "$PROFILE_DIR" <<'PY'
import json,glob,os,sys
keys=set()
for p in glob.glob(os.path.join(sys.argv[1],'*.json')):
    try: d=json.load(open(p))
    except Exception: continue
    keys.update((d.get('env') or {}).keys())
print(' '.join(sorted(keys)))
PY
)
  echo "=== config.yaml ==="
  for k in $keys_config; do
    grep -E "^[[:space:]]*${k}:" "$CONFIG" | tail -1 || true
  done
  echo "=== .env ==="
  for k in $keys_env; do
    grep -E "^${k}=" "$ENVFILE" | tail -1 || true
  done
}

# 生成合并后的临时文件：$1=源文件 $2=profile json $3=config|env $4=输出
merge_file() {
  local src="$1" spec="$2" kind="$3" out="$4"
  python3 - "$src" "$spec" "$kind" "$out" <<'PY'
import json, re, sys
src, spec, kind, out = sys.argv[1:5]
d = json.load(open(spec))
values = d.get(kind) or {}
if not values:
    open(out, 'w').write(open(src).read())
    sys.exit(0)
raw = open(src, 'rb').read().decode('utf-8')
newline = '\r\n' if raw.count('\r\n') > raw.count('\n') / 2 else '\n'
seen = set()
res = []
if kind == 'config':
    pat = re.compile(r'^(\s*)([A-Za-z0-9_]+):(.*)$')
else:
    pat = re.compile(r'^(\s*)([A-Za-z0-9_]+)=(.*)$')
for line in raw.splitlines(keepends=True):
    ending = '\r\n' if line.endswith('\r\n') else ('\n' if line.endswith('\n') else '')
    body = line[:-len(ending)] if ending else line
    m = pat.match(body)
    if m and m.group(2) in values:
        key = m.group(2)
        seen.add(key)
        if kind == 'config':
            res.append(f"{m.group(1)}{key}: {values[key]}{ending}")
        else:
            res.append(f"{m.group(1)}{key}={values[key]}{ending}")
    else:
        res.append(line)
for key, val in values.items():
    if key in seen:
        continue
    if kind == 'config':
        res.append(f"{key}: {val}{newline}")
    else:
        res.append(f"{key}={val}{newline}")
text = ''.join(res)
if text and not text.endswith(('\n', '\r')):
    text += newline
open(out, 'w').write(text)
PY
}

capture_current() {
  need_file "$CONFIG"; need_file "$ENVFILE"
  mkdir -p "$(dirname "$CURRENT_PROFILE")"
  python3 - "$PROFILE_DIR" "$CONFIG" "$ENVFILE" "$CURRENT_PROFILE" <<'PY'
import json, glob, os, re, sys
pdir, config, envfile, out = sys.argv[1:5]
values_c, values_e = {}, {}
for p in glob.glob(os.path.join(pdir, '*.json')):
    try: d = json.load(open(p))
    except Exception: continue
    for k in (d.get('config') or {}):
        m = [l for l in open(config) if re.match(rf'^\s*{re.escape(k)}:', l)]
        if m:
            raw = m[-1].split(':',1)[1].strip()
            values_c[k] = raw
    for k in (d.get('env') or {}):
        m = [l.strip() for l in open(envfile) if l.startswith(k+'=')]
        if m:
            values_e[k] = m[-1].split('=',1)[1].strip()
json.dump({'name': 'current', 'description': 'captured current config',
           'config': values_c, 'env': values_e}, open(out,'w'),
          ensure_ascii=False, indent=1)
print(out)
PY
}

service_active() { systemctl is-active --quiet "$SERVICE" 2>/dev/null; }

stop_c2w_if_started() {
  if [ "${C2W_STARTED:-0}" = "1" ]; then
    systemctl stop "$C2W_SERVICE" 2>/dev/null || true
    C2W_STARTED=0
    log "stopped $C2W_SERVICE (started by this aborted switch)"
  fi
}

# 会议中禁止切换：0=会议中，1=空闲，2=无法确认（app 未响应/JSON 异常）
meeting_busy() {
  local body parsed
  body=$(curl -k -sS --max-time 3 "$HEALTH_URL" 2>/dev/null) || return 2
  parsed=$(python3 -c '
import json,sys
try:
    d=json.load(sys.stdin).get("data")
    # /api/host/status 必须带 running；缺失/错误响应按“无法确认”处理，不能当空闲。
    if not isinstance(d, dict) or "running" not in d:
        print("2"); sys.exit(0)
    b=d.get("brain") or {}
    st=b.get("state")
    print("1" if d.get("running") or st in ("discussing","closing") else "0")
except Exception:
    print("2")
' <<<"$body" 2>/dev/null) || return 2
  [ "$parsed" = "1" ] && return 0
  [ "$parsed" = "2" ] && return 2
  return 1
}

# 真实切换/回滚门禁；dry-run 和 --force 不拦。
# rollback 允许 app 未响应（rc=2），否则无法回滚；但会议中仍禁止。
guard_meeting() {
  [ "$DRY" = "1" ] && return 0
  [ "$FORCE" = "1" ] && return 0
  { [ -n "$TARGET" ] || [ -n "$ROLLBACK" ]; } || return 0
  local rc=0
  if meeting_busy; then rc=0; else rc=$?; fi
  if [ "$rc" = "0" ]; then
    stop_c2w_if_started
    die "会议进行中，禁止切换 Profile；确认无会议后加 --force"
  elif [ "$rc" = "2" ] && [ -z "$ROLLBACK" ]; then
    stop_c2w_if_started
    die "无法确认会议状态（8010 未响应）；确认无会议后加 --force"
  fi
}

# 文件已写入但 app 还没重启：若此时会议开始，恢复备份，绝不带着新配置重启。
guard_after_write() {
  local bk="$1" rc=0
  [ "$FORCE" = "1" ] && return 0
  if meeting_busy; then rc=0; else rc=$?; fi
  if [ "$rc" = "0" ] || [ "$rc" = "2" ]; then
    log "meeting state changed after write; restoring backup"
    restore_backup "$bk"
    stop_c2w_if_started
    die "会议已开始/状态无法确认，切换取消；配置已还原（$bk）"
  fi
}

wait_app() {
  local i
  for i in $(seq 1 40); do
    sleep 2
    if curl -k -sS -o /dev/null --max-time 2 "$HEALTH_URL" 2>/dev/null; then
      return 0
    fi
  done
  return 1
}

wait_c2w() {
  local i
  for i in $(seq 1 200); do
    if [ -f "$C2W_READY" ] && curl -sS -m 3 -o /dev/null "$C2W_HEALTH" 2>/dev/null; then
      return 0
    fi
    if systemctl is-failed --quiet "$C2W_SERVICE" 2>/dev/null; then
      return 1
    fi
    sleep 2
  done
  return 1
}

backup_dir() {
  local ts="$1"
  mkdir -p "$BACKUP_ROOT/$ts"
  cp -p "$CONFIG" "$BACKUP_ROOT/$ts/config.yaml"
  cp -p "$ENVFILE" "$BACKUP_ROOT/$ts/.env"
  if [ -f "$ACTIVE" ]; then cp -p "$ACTIVE" "$BACKUP_ROOT/$ts/.active_profile"; fi
  printf '%s\n' "$BACKUP_ROOT/$ts"
}

restore_backup() {
  local dir="$1"
  [ -f "$dir/config.yaml" ] && cp -p "$dir/config.yaml" "$CONFIG"
  [ -f "$dir/.env" ] && cp -p "$dir/.env" "$ENVFILE"
  if [ -f "$dir/.active_profile" ]; then
    cp -p "$dir/.active_profile" "$ACTIVE"
  else
    rm -f "$ACTIVE"
  fi
}

rollback_to() {
  local dir="$1"
  [ -d "$dir" ] || die "backup dir not found: $dir"
  log "rollback from $dir"
  restore_backup "$dir"
  if [ "${NO_RESTART:-0}" = "1" ]; then log "files restored (no restart)"; return 0; fi
  systemctl restart "$SERVICE"
  wait_app || die "rollback restored files but app health failed; inspect systemctl status $SERVICE"
  log "rollback complete"
}

STATUS=0; CHECK=0; DRY=0; NO_RESTART=0; CAPTURE=0; FORCE=0; TARGET=""; ROLLBACK=""; C2W_STARTED=0
while [ $# -gt 0 ]; do
  case "$1" in
    --status) STATUS=1 ;;
    --check) CHECK=1 ;;
    --dry-run) DRY=1 ;;
    --no-restart) NO_RESTART=1 ;;
    --capture-current) CAPTURE=1 ;;
    --force) FORCE=1 ;;
    --rollback) shift; ROLLBACK="${1:-}"; [ -n "$ROLLBACK" ] || die "--rollback needs a dir" ;;
    -h|--help) usage; exit 0 ;;
    stable|c2w|current) TARGET="$1" ;;
    *) die "unknown argument: $1" ;;
  esac
  shift
done

need_file "$CONFIG"; need_file "$ENVFILE"

# 真正切换/回滚前检查会议；预览(dry-run)和只读命令不拦。
guard_meeting

if [ "$CAPTURE" = "1" ]; then
  capture_current
  exit 0
fi

if [ -n "$ROLLBACK" ]; then
  rollback_to "$ROLLBACK"
  exit $?
fi

if [ "$STATUS" = "1" ]; then
  echo "root: $ROOT"
  echo "active: $(cat "$ACTIVE" 2>/dev/null || echo '(unset)')"
  echo "app service: $SERVICE -> $(systemctl is-active "$SERVICE" 2>/dev/null || true)"
  echo "c2w service: $C2W_SERVICE -> $(systemctl is-active "$C2W_SERVICE" 2>/dev/null || true)"
  echo "current profile: $CURRENT_PROFILE"
  show_current
  exit 0
fi

if [ "$CHECK" = "1" ]; then
  echo "active: $(cat "$ACTIVE" 2>/dev/null || echo '(unset)')"
  show_current
  echo
  for f in "$PROFILE_DIR"/*.json; do
    echo "--- $(basename "$f" .json) ---"
    python3 - "$f" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
print(d.get('description',''))
for k,v in (d.get('config') or {}).items(): print(f"config {k}: {v}")
for k,v in (d.get('env') or {}).items(): print(f"env    {k}={v}")
PY
  done
  exit 0
fi

[ -n "$TARGET" ] || { usage; exit 2; }

# current profile 是可选的精确现场快照；第一次真正切换前先 capture 一份。
# --dry-run 必须保持只读，不写 current.json。
if [ ! -f "$CURRENT_PROFILE" ] && [ "$DRY" = "0" ] && [ "$TARGET" != "current" ]; then
  capture_current >/dev/null
  log "captured current state -> $CURRENT_PROFILE"
fi

SPEC=$(profile_json "$TARGET")
REQUIRES=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("requires_service") or "")' "$SPEC")

if [ "$TARGET" = "c2w" ] && { [ "$DRY" = "1" ] || [ "${KUNYU_SKIP_SERVICE_CHECK:-0}" = "1" ]; }; then
  log "skip service check for $C2W_SERVICE"
elif [ "$TARGET" = "c2w" ]; then
  if ! systemctl cat "$C2W_SERVICE" >/dev/null 2>&1; then
    die "c2w service '$C2W_SERVICE' not installed; run scripts/install-tts-c2w.sh first"
  fi
  if ! systemctl is-active --quiet "$C2W_SERVICE"; then
    log "starting $C2W_SERVICE ..."
    systemctl start "$C2W_SERVICE" || die "failed to start $C2W_SERVICE"
    C2W_STARTED=1
  fi
  log "waiting for code2wav health ..."
  wait_c2w || { stop_c2w_if_started; die "code2wav health failed; not touching app config"; }
  log "code2wav healthy"
  # 预热可能耗时数分钟；期间可能有人开始会议，写配置前必须二次确认。
  guard_meeting
fi

TMPC=$(mktemp); TMPE=$(mktemp); trap 'rm -f "$TMPC" "$TMPE"' EXIT
merge_file "$CONFIG" "$SPEC" config "$TMPC"
merge_file "$ENVFILE" "$SPEC" env "$TMPE"

if [ "$DRY" = "1" ]; then
  echo "--- config.yaml diff ---"
  diff -u "$CONFIG" "$TMPC" || true
  echo "--- .env diff ---"
  diff -u "$ENVFILE" "$TMPE" || true
  exit 0
fi

# 写文件前最后一道：c2w 预热/merge 期间可能已进入会议。
guard_meeting

TS=$(date +%Y%m%d-%H%M%S)
BK=$(backup_dir "$TS")
log "backup: $BK"

cp -p "$TMPC" "$CONFIG"
cp -p "$TMPE" "$ENVFILE"
printf '%s\n' "$TARGET" > "$ACTIVE"

# 写入后、重启前再确认；若会议开始则还原，避免重启打断会议。
guard_after_write "$BK"

if [ "$NO_RESTART" = "1" ]; then
  log "profile '$TARGET' written (no restart requested)"
  exit 0
fi

log "restarting $SERVICE ..."
# 重启前的最后确认；此刻进入会议则还原配置，绝不打断会议。
guard_after_write "$BK"
if ! systemctl restart "$SERVICE"; then
  log "restart failed; rolling back"
  restore_backup "$BK"
  systemctl restart "$SERVICE" || true
  die "restart failed; files restored from $BK"
fi
if ! wait_app; then
  log "app health failed; rolling back"
  restore_backup "$BK"
  systemctl restart "$SERVICE" || true
  die "app health failed; files restored from $BK"
fi

# 切回 stable 后，释放 code2wav 服务；失败不影响 app
if [ "$TARGET" = "stable" ] && systemctl is-active --quiet "$C2W_SERVICE" 2>/dev/null; then
  log "stopping $C2W_SERVICE (stable profile doesn't need it)"
  systemctl stop "$C2W_SERVICE" || log "warn: stop $C2W_SERVICE failed"
fi

log "profile '$TARGET' active"
