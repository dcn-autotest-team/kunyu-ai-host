#!/usr/bin/env bash
# 鲲语 150 一键部署/运维 CLI（Agent 客户端入口）。
# 契约：deploy/agent/contract.json
# 用法：deploy/agent/deploy.sh <bootstrap|preflight|init|up|down|status|verify|logs|backup|rollback|seed-voices|prebuild-cache> [--json]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DOCKER_DIR="$ROOT/deploy/docker"
ENV_FILE="$DOCKER_DIR/.env"
EXAMPLE_ENV="$DOCKER_DIR/.env.example"
PROFILE="${KUNYU_PROFILE:-full}"
COMPOSE=""

log() { printf '%s\n' "$*" >&2; }
die() { log "ERROR: $*"; exit "${2:-1}"; }

parse_env_file() {
  # Parse KEY=VALUE without executing shell metacharacters from .env.
  # Values are treated as plain data (never executed as shell code) and the
  # shell-control variable names below are ignored so a config file cannot
  # hijack later commands.
  local file="$1" line key val
  [ -f "$file" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    line="${line#"${line%%[![:space:]]*}"}"
    [[ -z "$line" || "$line" == \#* ]] && continue
    if [[ "$line" =~ ^export[[:space:]]+(.*)$ ]]; then
      line="${BASH_REMATCH[1]}"
    fi
    [[ "$line" == *=* ]] || continue
    key="${line%%=*}"
    val="${line#*=}"
    key="${key#"${key%%[![:space:]]*}"}"
    key="${key%"${key##*[![:space:]]}"}"
    [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    case "$key" in
      BASH_ENV|ENV|BASHOPTS|SHELLOPTS|IFS|PATH|CDPATH|GLOBIGNORE|PS4|PROMPT_COMMAND|LD_PRELOAD|LD_LIBRARY_PATH|PYTHONPATH|PYTHONHOME|PYTHONSTARTUP|PERL5OPT|RUBYOPT|NODE_OPTIONS)
        printf 'WARN: 忽略 .env 中的 shell 控制变量名: %s\n' "$key" >&2
        continue ;;
    esac
    val="${val#"${val%%[![:space:]]*}"}"
    if [[ "$val" =~ ^\"(.*)\"[[:space:]]*(#.*)?$ ]]; then
      val="${BASH_REMATCH[1]}"
    elif [[ "$val" =~ ^\'(.*)\'[[:space:]]*(#.*)?$ ]]; then
      val="${BASH_REMATCH[1]}"
    else
      # Strip an unquoted trailing comment only when preceded by whitespace.
      if [[ "$val" =~ ^(.*[^[:space:]])[[:space:]]+#.*$ ]]; then
        val="${BASH_REMATCH[1]}"
      fi
      val="${val%"${val##*[![:space:]]}"}"
    fi
    if [[ "$val" == *[[:cntrl:]]* ]]; then
      printf 'WARN: 忽略 .env 中含控制字符的值: %s\n' "$key" >&2
      continue
    fi
    export "$key=$val"
  done < "$file"
}

load_env() {
  [ -f "$ENV_FILE" ] || die "缺少 $ENV_FILE；先运行: $0 init" 2
  parse_env_file "$ENV_FILE"
  STATE_DIR="${KUNYU_STATE_DIR:-/srv/kunyu}"
  MODELS_DIR="${KUNYU_MODELS_DIR:-/srv/kunyu/models}"
  LLM_MODELS_DIR="${KUNYU_LLM_MODELS_DIR:-/mnt/data1/models}"
}

detect_compose() {
  if docker compose version >/dev/null 2>&1; then COMPOSE="docker compose"; return 0; fi
  if command -v docker-compose >/dev/null 2>&1; then COMPOSE="docker-compose"; return 0; fi
  COMPOSE=""
  return 1
}

port_busy() { ss -ltn 2>/dev/null | awk '{print $4}' | grep -q ":$1$"; }

http_code() { # $1=url, $2=extra curl args
  curl -sS -o /dev/null -w '%{http_code}' --max-time 5 "${@:2}" "$1" 2>/dev/null || echo 000
}

CHECK_FILE=""
check_line() {
  local name status detail
  name=$(printf '%s' "$1" | tr -d '\r')
  status=$(printf '%s' "$2" | tr -d '\r')
  detail=$(printf '%s' "$3" | tr -d '\r')
  printf '%s|%s|%s\n' "$name" "$status" "$detail" >> "${CHECK_FILE:-/dev/stdout}"
}

preflight() {
  local json="${1:-}"
  STATE_DIR="${KUNYU_STATE_DIR:-/srv/kunyu}"
  MODELS_DIR="${KUNYU_MODELS_DIR:-/srv/kunyu/models}"
  LLM_MODELS_DIR="${KUNYU_LLM_MODELS_DIR:-/mnt/data1/models}"
  if [ -f "$ENV_FILE" ]; then parse_env_file "$ENV_FILE"; fi
  STATE_DIR="${KUNYU_STATE_DIR:-$STATE_DIR}"
  MODELS_DIR="${KUNYU_MODELS_DIR:-$MODELS_DIR}"
  LLM_MODELS_DIR="${KUNYU_LLM_MODELS_DIR:-$LLM_MODELS_DIR}"
  detect_compose || true
  local out; out="$(mktemp)"
  CHECK_FILE="$out"
  trap 'rm -f "$out"' RETURN

  check_line arch "$([ "$(uname -m)" = aarch64 ] && echo ok || echo fail)" "$(uname -m)"
  if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    check_line docker ok "Docker $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo '?')"
  else
    check_line docker fail "docker 不可用"
  fi
  if [ -n "$COMPOSE" ]; then check_line compose ok "$COMPOSE"; else check_line compose fail "缺 docker compose v2 插件（或 docker-compose）"; fi
  [ -f "$ENV_FILE" ] && check_line env ok "$ENV_FILE" || check_line env fail "缺 $ENV_FILE；先 deploy.sh init"
  if command -v npu-smi >/dev/null 2>&1 && [ -e /dev/davinci0 ]; then
    check_line npu ok "$(npu-smi info 2>/dev/null | grep -c '910B4' || true) 张 910B4 可见"
  else
    check_line npu fail "npu-smi 或 /dev/davinci0 缺失"
  fi

  for f in config.yaml certs/cert.pem certs/key.pem; do
    [ -e "$STATE_DIR/$f" ] && check_line "state:$f" ok "$STATE_DIR/$f" || check_line "state:$f" fail "缺 $STATE_DIR/$f"
  done

  local avatar="${KUNYU_AVATAR_ID:-wave_stage_man}"
  for f in \
    "$MODELS_DIR/render/code/models/musetalkV15/unet.pth" \
    "$MODELS_DIR/render/code/models/whisper/pytorch_model.bin" \
    "$MODELS_DIR/render/code/data/avatars/$avatar/latents.pt" \
    "$MODELS_DIR/asr/sensevoice/model.int8.onnx" \
    "$MODELS_DIR/tts/Qwen3-TTS-12Hz-1.7B-Base" \
    "$LLM_MODELS_DIR/Qwen3.6-35B-A3B-w8a8"
  do
    [ -e "$f" ] && check_line "model:$(basename "$f")" ok "$f" || check_line "model:$(basename "$f")" fail "缺 $f"
  done

  # 句尾判定（2026-12-21）：两个都可选——缺了只 warn，不阻断（各自 fail-open）。
  local smart="$MODELS_DIR/smart-turn/smart-turn-v3.2-cpu.onnx"
  [ -f "$smart" ] && check_line "model:smart-turn" ok "$smart" || \
    check_line "model:smart-turn" warn "缺 $smart；Smart Turn 默认开会 fail-open（等同旧静音切句）"
  if [ -f "$MODELS_DIR/jev/jev-tiny/config.json" ] && [ -d "$MODELS_DIR/jev/sdk/qwen_audio_jev" ]; then
    check_line "model:jev-tiny" ok "$MODELS_DIR/jev"
  else
    check_line "model:jev-tiny" warn "缺 $MODELS_DIR/jev/{jev-tiny,sdk}；首页句尾判定 fail-open（不影响对话）"
  fi

  # 音色种子：默认 m01；目标机也可通过 config.yaml 的 REF_FILE 指定。
  local voice_dir="$STATE_DIR/data/voice-seeds"
  [ -d "$voice_dir" ] || voice_dir="$ROOT/data/voice-seeds"
  local ref="zh_meet_m01"
  if [ -f "$STATE_DIR/config.yaml" ]; then
    ref=$(awk -F': *' '/^REF_FILE:/{gsub(/[ '\''\"]/,"",$2); print $2; exit}' "$STATE_DIR/config.yaml" 2>/dev/null | tr -d '\r' || true)
    [ -n "$ref" ] || ref="zh_meet_m01"
  fi
  if [ -f "$voice_dir/aishell/refs/$ref.wav" ] || [ -f "$voice_dir/refs/$ref.wav" ]; then
    check_line "voice:$ref" ok "$voice_dir"
  else
    check_line "voice:$ref" fail "缺 $voice_dir 中 $ref 的参考音；见 deploy/models/manifest.json"
  fi

  # 固定话术缓存可以为空；prebuild-cache 会按 seed 重建，不阻塞 preflight。
  local cache_dir="$STATE_DIR/meeting_host/cache/clips/$avatar"
  local clips=0
  [ -d "$cache_dir" ] && clips=$(find -L "$cache_dir" -name meta.json 2>/dev/null | wc -l | tr -d ' ')
  if [ "${clips:-0}" -ge 1 ]; then
    check_line "cache:$avatar" ok "$clips clips"
  else
    check_line "cache:$avatar" warn "0 clips；bootstrap 会运行 prebuild-cache"
  fi

  if grep -qE '^omni_tts_prebuffer_sec: +1\.9[0-9]' "$STATE_DIR/config.yaml" 2>/dev/null; then
    check_line playback:prebuffer ok "1.92s"
  else
    check_line playback:prebuffer warn "config.yaml prebuffer 不是 1.92；长句可能仍有 >80ms 空洞"
  fi
  if [ "${KUNYU_RENDER_FPS:-30}" = "30" ]; then
    check_line playback:fps ok "30fps（render 必须同为 MUSETALK_FPS=30）"
  else
    check_line playback:fps warn "KUNYU_RENDER_FPS=${KUNYU_RENDER_FPS:-unset}；与 render 的 MUSETALK_FPS 必须一致"
  fi

  local df_path="$STATE_DIR"; [ -d "$df_path" ] || df_path="$ROOT"
  local min_disk_gb="${KUNYU_MIN_DISK_GB:-150}"
  local min_disk_kb=$(( min_disk_gb * 1024 * 1024 ))
  local df_avail; df_avail=$(df -Pk "$df_path" 2>/dev/null | awk 'NR==2{print $4}' || echo 0)
  if [ "${df_avail:-0}" -ge "$min_disk_kb" ]; then
    check_line disk ok "$((df_avail/1024/1024))GB available"
  else
    check_line disk fail "$((df_avail/1024/1024))GB available, need >=${min_disk_gb}GB"
  fi

  for p in 8010 8002 18010 18800 18830; do
    if port_busy "$p"; then
      check_line "port:$p" warn "已被 host 上的旧栈占用；up 前需停 systemd/旧进程"
    else
      check_line "port:$p" ok "free"
    fi
  done

  for img in "${VLLM_OMNI_IMAGE:-quay.io/ascend/vllm-omni:v0.20.0}" \
             "${VLLM_ASCEND_IMAGE:-quay.nju.edu.cn/ascend/vllm-ascend:nightly-main-openeuler}"; do
    if docker image inspect "$img" >/dev/null 2>&1; then
      check_line "image:$img" ok "loaded"
    else
      check_line "image:$img" fail "image not loaded; use deploy/images/save-images.sh on source or pull"
    fi
  done

  if [ "$json" = "--json" ]; then
    python3 - "$out" <<'PY'
import json,sys
checks=[]
for line in open(sys.argv[1], encoding='utf-8'):
    line=line.rstrip('\n')
    if not line: continue
    name,status,detail=line.split('|',2)
    checks.append({"name":name,"status":status,"detail":detail})
missing=[c["name"] for c in checks if c["status"]=="fail"]
warnings=[c["name"] for c in checks if c["status"]=="warn"]
print(json.dumps({"ok":not missing,"checks":checks,"missing":missing,"warnings":warnings},ensure_ascii=False))
if missing:
    sys.exit(3 if "docker" in missing else 2)
if any(w.startswith("port:") for w in warnings):
    sys.exit(4)
sys.exit(0)
PY
    rc=$?
    return "$rc"
  else
    awk -F'|' '{printf "%-42s %-4s %s\n",$1,$2,$3}' "$out"
    # Human mode must fail closed too; otherwise bootstrap would continue
    # after missing models/certs/images.
    if grep -q '|fail|' "$out"; then return 2; fi
    if grep -qE '^port:[^|]*\|warn\|' "$out"; then return 4; fi
    return 0
  fi
}

init() {
  [ -f "$ENV_FILE" ] || cp "$EXAMPLE_ENV" "$ENV_FILE"
  load_env
  mkdir -p "$STATE_DIR"/{data,meeting_host,logs,certs} "$STATE_DIR"/{tts_voices,llm-cache,backups}
  mkdir -p "$STATE_DIR/cache/render_kernel_meta"
  if [ ! -f "$STATE_DIR/config.yaml" ]; then
    local cfg_src="${KUNYU_CONFIG_SRC:-$DOCKER_DIR/config.example.yaml}"
    [ -f "$cfg_src" ] || cfg_src="$ROOT/config.yaml"
    cp "$cfg_src" "$STATE_DIR/config.yaml"
  fi
  if [ ! -f "$STATE_DIR/certs/cert.pem" ] || [ ! -f "$STATE_DIR/certs/key.pem" ]; then
    openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
      -keyout "$STATE_DIR/certs/key.pem" -out "$STATE_DIR/certs/cert.pem" \
      -subj "/CN=kunyu-demo" >/dev/null 2>&1 || die "openssl 生成证书失败"
  fi
  log "init 完成：$ENV_FILE；state=$STATE_DIR"
  log "下一步：把模型放进 $MODELS_DIR（见 deploy/models/export-current.sh），再 preflight/up。"
}

compose_up() {
  detect_compose || die "缺 docker compose v2 插件；安装后重试（见 deploy/docs/AGENT-DEPLOY.md）" 3
  load_env
  if [ "${NO_BUILD:-0}" = "1" ]; then
    ( cd "$DOCKER_DIR" && $COMPOSE --env-file .env --profile "$PROFILE" up -d )
  else
    ( cd "$DOCKER_DIR" && $COMPOSE --env-file .env --profile "$PROFILE" up -d --build )
  fi
  prewarm_render || true
  [ "${NO_VERIFY:-0}" = "1" ] || verify
}

prewarm_render() {
  local base="${RENDER_URL:-http://127.0.0.1:18830}"
  local wav="$ROOT/deploy/docker/render/warm.wav"
  [ -f "$wav" ] || { log "WARN: 缺 $wav，跳过 render 预热"; return 1; }
  log "预热 render（首次 CANN 编译约 30–60s）: $base"
  local code
  code=$(curl -sS -o /tmp/kunyu-render-warm.mp4 -w '%{http_code}' --max-time 120     -X POST "$base/render" --data-binary "@$wav" 2>/dev/null || echo 000)
  if [ "$code" = "200" ]; then
    log "render 预热完成"
    return 0
  fi
  log "WARN: render 预热 HTTP $code；首次真实请求可能仍慢"
  return 1
}

compose_down() {
  detect_compose || die "缺 docker compose v2" 3
  ( cd "$DOCKER_DIR" && $COMPOSE --env-file .env down )
}

status_json() {
  local names=(kunyu-app kunyu-asr kunyu-render kunyu-jev kunyu-tts kunyu-llm)
  local containers=""
  for n in "${names[@]}"; do
    local st; st=$(docker inspect -f '{{.State.Status}}' "$n" 2>/dev/null | tr -d '\n' || true); [ -n "$st" ] || st=missing
    containers+="${containers:+,}{\"name\":\"$n\",\"status\":\"$st\"}"
  done
  local endpoints=""
  add_ep() { local name="$1" url="$2"; shift 2; local code; code=$(http_code "$url" "$@"); endpoints+="${endpoints:+,}{\"name\":\"$name\",\"http\":$code}"; }
  add_ep app "https://127.0.0.1:${APP_PORT:-8010}/api/host/status" -k
  add_ep asr "http://127.0.0.1:${ASR_PORT:-18800}/healthz"
  add_ep render "http://127.0.0.1:${RENDER_PORT:-18830}/health"
  add_ep tts "http://127.0.0.1:${TTS_PORT:-8002}/v1/audio/voices"
  add_ep llm "http://127.0.0.1:${LLM_PORT:-18010}/v1/models"
  add_ep jev "http://127.0.0.1:${JEV_PORT:-18022}/health"
  printf '{"containers":[%s],"endpoints":[%s]}\n' "$containers" "$endpoints"
}

verify() {
  load_env
  local failures=0 out="" checks=""
  check_ep() {
    local name="$1" url="$2"
    shift 2
    local code
    code=$(http_code "$url" "$@")
    if [ "$code" = "200" ]; then
      out+="${out:+,}{\"name\":\"$name\",\"http\":200,\"ok\":true}"
    else
      out+="${out:+,}{\"name\":\"$name\",\"http\":$code,\"ok\":false}"
      failures=$((failures+1))
    fi
  }
  check_ep app "https://127.0.0.1:${APP_PORT:-8010}/api/host/status" -k
  check_ep asr "http://127.0.0.1:${ASR_PORT:-18800}/healthz"
  check_ep render "http://127.0.0.1:${RENDER_PORT:-18830}/health"
  check_ep tts "http://127.0.0.1:${TTS_PORT:-8002}/v1/audio/voices"
  check_ep llm "http://127.0.0.1:${LLM_PORT:-18010}/v1/models"
  # 首页句尾判定（可选）：没起 jev 只记 warn，不算验证失败
  if curl -sS --max-time 5 "http://127.0.0.1:${JEV_PORT:-18022}/health" >/dev/null 2>&1; then
    checks+="${checks:+,}{\"name\":\"jev\",\"ok\":true}"
  else
    checks+="${checks:+,}{\"name\":\"jev\",\"ok\":false,\"hint\":\"optional: jev profile not running; home-chat endpoint judge is fail-open\"}"
  fi

  local voice="${KUNYU_TTS_VOICE:-zh_meet_m01}"
  if curl -sS --max-time 5 "http://127.0.0.1:${TTS_PORT:-8002}/v1/audio/voices" 2>/dev/null | grep -q "$voice"; then
    checks+="${checks:+,}{\"name\":\"voice\",\"voice\":\"$voice\",\"ok\":true}"
  else
    # 不把 voice 缺失算作端点失败：up 之后先 seed-voices 再 verify 是正常顺序。
    checks+="${checks:+,}{\"name\":\"voice\",\"voice\":\"$voice\",\"ok\":false,\"hint\":\"run seed-voices\"}"
    failures=$((failures+1))
  fi

  # 音色库审计（只读）：种子期望 vs 8002 实际，缺哪个、还剩多少。
  local py="$ROOT/venv/bin/python"
  [ -x "$py" ] || py=python3
  local audit=""
  if [ -f "$ROOT/scripts/seed_voices_8002.py" ]; then
    audit=$(cd "$ROOT" && "$py" scripts/seed_voices_8002.py --dry-run --json 2>/dev/null | tail -1)
  fi
  if [ -n "$audit" ] && printf '%s' "$audit" | grep -q '"status": "ok"'; then
    checks+="${checks:+,}{\"name\":\"voice_library\",\"ok\":true,\"audit\":$audit}"
  else
    checks+="${checks:+,}{\"name\":\"voice_library\",\"ok\":false,\"hint\":\"run deploy.sh seed-voices\"}"
    failures=$((failures+1))
  fi

  local avatar="${KUNYU_AVATAR_ID:-wave_stage_man}"
  local cache_dir="$STATE_DIR/meeting_host/cache/clips/$avatar"
  local clips=0
  [ -d "$cache_dir" ] && clips=$(find -L "$cache_dir" -name meta.json 2>/dev/null | wc -l | tr -d ' ')
  checks+="${checks:+,}{\"name\":\"cache\",\"avatar\":\"$avatar\",\"clips\":${clips:-0},\"ok\":$([ "${clips:-0}" -ge 1 ] && echo true || echo false)}"
  if [ "${clips:-0}" -lt 1 ]; then failures=$((failures+1)); fi

  local want_fps="${KUNYU_RENDER_FPS:-30}"
  local render_fps
  render_fps=$(curl -sS --max-time 5 "http://127.0.0.1:${RENDER_PORT:-18830}/health" 2>/dev/null \
    | sed -n 's/.*"fps": *\([0-9][0-9]*\).*/\1/p' | head -1)
  if [ "${render_fps:-0}" = "$want_fps" ]; then
    checks+="${checks:+,}{\"name\":\"render_fps\",\"expected\":${want_fps},\"actual\":${render_fps},\"ok\":true}"
  else
    checks+="${checks:+,}{\"name\":\"render_fps\",\"expected\":${want_fps},\"actual\":${render_fps:-0},\"ok\":false,\"hint\":\"render MUSETALK_FPS 必须与 KUNYU_RENDER_FPS 一致\"}"
    failures=$((failures+1))
  fi

  printf '{"ok":%s,"endpoints":[%s],"checks":[%s]}\n' "$([ "$failures" -eq 0 ] && echo true || echo false)" "$out" "$checks"
  [ "$failures" -eq 0 ] || return 1
}

backup() {
  load_env
  mkdir -p "$STATE_DIR/backups"
  local f="$STATE_DIR/backups/kunyu-state-$(date +%Y%m%d-%H%M%S).tar.gz"
  if ! ( umask 077; tar czf "$f" -C "$STATE_DIR" config.yaml certs data meeting_host ); then
    rm -f "$f"
    die "备份失败（tar 返回非零）" 1
  fi
  chmod 600 "$f"
  echo "$f"
}

rollback() {
  local f="${1:?usage: deploy.sh rollback <tarball>}"
  [ -f "$f" ] || die "找不到 $f"
  load_env
  # Validate archive before extracting: only state entries, no traversal/symlinks.
  python3 - "$f" <<'PY' || die "归档校验失败，拒绝解包" 1
import sys, tarfile
allowed = {"config.yaml", "certs", "data", "meeting_host"}
with tarfile.open(sys.argv[1], "r:gz") as tf:
    for m in tf.getmembers():
        name = m.name
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if name.startswith("/") or any(p == ".." for p in parts):
            raise SystemExit(f"invalid archive member: {name}")
        if not parts or parts[0] not in allowed:
            raise SystemExit(f"unexpected archive member: {name}")
        if m.issym() or m.islnk() or m.isdev():
            raise SystemExit(f"unsupported archive member: {name}")
PY
  local tmp
  tmp="$(mktemp -d "$STATE_DIR/.rollback.XXXXXX")" || die "无法创建回滚临时目录" 1
  local cleanup_tmp="rm -rf '$tmp'"
  trap "$cleanup_tmp" RETURN
  tar xzf "$f" -C "$tmp" || die "解包失败" 1
  detect_compose && compose_down || true
  for item in config.yaml certs data meeting_host; do
    if [ -e "$tmp/$item" ]; then
      rm -rf "$STATE_DIR/$item"
      mv "$tmp/$item" "$STATE_DIR/$item"
    fi
  done
  compose_up
}

seed_voices() {
  load_env
  local base="${TTS_SERVER:-http://127.0.0.1:8002}"
  local cfg="${STATE_DIR}/config.yaml"
  [ -f "$cfg" ] || cfg="$ROOT/config.yaml"
  # The single repair path reads data/voice-seeds and verifies config REF_FILE.
  # It never re-posts existing voices and never resurrects retired defaults.
  if [ -f "$ROOT/scripts/seed_voices_8002.py" ]; then
    local voices="$STATE_DIR/data/voice-seeds"
    [ -d "$voices" ] || voices="$ROOT/data/voice-seeds"
    python3 "$ROOT/scripts/seed_voices_8002.py" \
      --api-url "$base" --config "$cfg" \
      --data-dir "$voices" "$@"
    return
  fi
  # Legacy fallback for very old bundles; prefer seed_voices_8002.py.
  local wav="$MODELS_DIR/tts/ref_1.wav"
  [ -f "$wav" ] || die "缺参考音 $wav" 2
  curl -sS -m 5 "$base/v1/audio/voices" >/dev/null || die "TTS 不可达 $base" 3
  curl -sS -X POST "$base/v1/audio/voices" \
    -F "audio_sample=@$wav;type=audio/wav" \
    -F "name=${TTS_VOICE:-zh_female_ref1}" \
    -F "consent=consent_seed_$(date +%s)" \
    -F "ref_text=${TTS_REF_TEXT:-然而在这方面申根区有点像一个国家}" \
    -F "speaker_description=${TTS_VOICE_DESC:-种子女声·纯中文}" >/dev/null
  echo "seed voice ok: ${TTS_VOICE:-zh_female_ref1}"
}

copy_assets() {
  local src="${1:?usage: copy_assets <bundle-dir>}"
  [ -d "$src" ] || die "assets 目录不存在：$src" 2
  load_env
  log "拷贝资产：$src -> models=$MODELS_DIR state=$STATE_DIR"
  if [ -d "$src/models" ]; then
    mkdir -p "$MODELS_DIR"
    cp -a "$src/models/." "$MODELS_DIR/"
  fi
  if [ -d "$src/state/data/voice-seeds" ]; then
    mkdir -p "$STATE_DIR/data/voice-seeds"
    cp -a "$src/state/data/voice-seeds/." "$STATE_DIR/data/voice-seeds/"
  elif [ -d "$src/voice-seeds" ]; then
    mkdir -p "$STATE_DIR/data/voice-seeds"
    cp -a "$src/voice-seeds/." "$STATE_DIR/data/voice-seeds/"
  fi
  if [ -d "$src/state/meeting_host/cache/clips" ]; then
    mkdir -p "$STATE_DIR/meeting_host/cache/clips"
    cp -a "$src/state/meeting_host/cache/clips/." "$STATE_DIR/meeting_host/cache/clips/"
  elif [ -d "$src/cache/clips" ]; then
    mkdir -p "$STATE_DIR/meeting_host/cache/clips"
    cp -a "$src/cache/clips/." "$STATE_DIR/meeting_host/cache/clips/"
  fi
  if [ -f "$src/state/config.yaml" ] && [ ! -f "$STATE_DIR/config.yaml" ]; then
    cp -a "$src/state/config.yaml" "$STATE_DIR/config.yaml"
  fi
  log "资产拷贝完成"
}

prebuild_cache() {
  load_env
  local avatar="${KUNYU_AVATAR_ID:-wave_stage_man}"
  local voice="${KUNYU_TTS_VOICE:-zh_meet_m01}"
  local seed="$ROOT/deploy/cache/seed_wave_m01.json"
  local extra=()
  local dry=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --dry-run) dry=1; shift ;;
      --force) extra+=(--force); shift ;;
      --no-idle-guard) extra+=(--no-idle-guard); shift ;;
      --voice) voice="$2"; shift 2 ;;
      --avatar) avatar="$2"; shift 2 ;;
      --seed-file) seed="$2"; shift 2 ;;
      *) die "unknown prebuild-cache arg: $1" 1 ;;
    esac
  done
  [ -f "$seed" ] || die "缺少缓存种子 $seed" 2
  local tag="${voice#zh_meet_}"
  if [ "$voice" != "zh_meet_m01" ] && [ "$seed" = "$ROOT/deploy/cache/seed_wave_m01.json" ]; then
    seed="$ROOT/deploy/cache/seed_wave_${tag}.json"
    [ -f "$seed" ] || die "缺少缓存种子 $seed" 2
  fi
  local app_url="https://127.0.0.1:${APP_PORT:-8010}"
  local tts_url="http://127.0.0.1:${TTS_PORT:-8002}"
  local render_url="http://127.0.0.1:${RENDER_PORT:-18830}"
  # ClipStore 在 cache root 下再拼 clips/<avatar>/<key>；这里必须传 cache root。
  local host_cache="$STATE_DIR/meeting_host/cache"
  local common=(--avatar "$avatar" --voice "$voice" --tts-server "$tts_url"
                --render-url "$render_url" --app-url "$app_url")
  [ "$dry" = "1" ] && common+=(--dry-run)

  if docker inspect -f '{{.State.Status}}' kunyu-app 2>/dev/null | grep -q running && \
     docker exec kunyu-app test -f "/app/deploy/cache/$(basename "$seed")" 2>/dev/null; then
    docker exec kunyu-app python -m avatars.fixed_cache_prebuild \
      --from seed --seed-file "/app/deploy/cache/$(basename "$seed")" \
      --cache-dir "/app/meeting_host/cache" \
      "${common[@]}" ${extra[@]}
    return
  fi
  if [ -x "$ROOT/venv/bin/python" ]; then
    ( cd "$ROOT" && venv/bin/python -m avatars.fixed_cache_prebuild \
      --from seed --seed-file "$seed" --cache-dir "$host_cache" \
      "${common[@]}" ${extra[@]} )
    return
  fi
  die "prebuild-cache 需要 kunyu-app 容器或 $ROOT/venv/bin/python" 3
}

bootstrap() {
  local assets="" dry=0 allow=0
  PROFILE="${KUNYU_PROFILE:-full}"
  while [ $# -gt 0 ]; do
    case "$1" in
      --assets) assets="$2"; shift 2 ;;
      --profile) PROFILE="$2"; shift 2 ;;
      --dry-run) dry=1; shift ;;
      --allow-busy-ports) allow=1; shift ;;
      *) die "unknown bootstrap arg: $1" 1 ;;
    esac
  done
  if [ "$dry" = "1" ]; then
    log "bootstrap dry-run：profile=$PROFILE assets=${assets:-<none>}"
    log "步骤：init -> copy assets -> preflight -> up -> seed-voices -> prebuild-cache -> verify"
    log "不会写文件、不会启动容器。"
    return 0
  fi
  init
  [ -n "$assets" ] && copy_assets "$assets"
  load_env
  local pcode=0
  preflight --json || pcode=$?
  if [ "$pcode" -ne 0 ]; then
    if [ "$pcode" -ne 4 ] || [ "$allow" != "1" ]; then
      die "preflight 未通过 (exit $pcode)；先补 missing 项" "$pcode"
    fi
  fi
  if [ "$allow" != "1" ]; then
    local busy=""
    for p in "${APP_PORT:-8010}" "${TTS_PORT:-8002}" "${LLM_PORT:-18010}" "${ASR_PORT:-18800}" "${RENDER_PORT:-18830}"; do
      port_busy "$p" && busy+=" $p"
    done
    [ -z "$busy" ] || die "端口被占用：$busy；先停旧栈，确认后可用 --allow-busy-ports 跳过本检查" 4
  fi
  NO_VERIFY=1 compose_up
  seed_voices
  prebuild_cache
  verify
}

cmd="${1:-}"; shift || true
case "$cmd" in
  preflight) preflight "${1:-}" ;;
  init) init ;;
  up)
    while [ $# -gt 0 ]; do
      case "$1" in
        --profile) PROFILE="${2:?profile value}"; shift 2 ;;
        --no-build) NO_BUILD=1; shift ;;
        *) die "unknown up arg: $1" 1 ;;
      esac
    done
    compose_up
    ;;
  down)
    compose_down
    ;;
  status) if [ "${1:-}" = "--json" ]; then status_json; else status_json; fi ;;
  verify) verify ;;
  logs) svc="${1:?usage: deploy.sh logs <service>}"; docker logs -f --tail=200 "kunyu-$svc" ;;
  backup) backup ;;
  rollback) rollback "${1:-}" ;;
  seed-voices) seed_voices "$@" ;;
  prebuild-cache) prebuild_cache "$@" ;;
  bootstrap) bootstrap "$@" ;;
  prewarm-render) prewarm_render ;;
  *) die "usage: $0 {preflight|init|up|down|status|verify|logs|backup|rollback|seed-voices|prebuild-cache|bootstrap}" 1 ;;
esac
