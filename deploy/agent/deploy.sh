#!/usr/bin/env bash
# 鲲语 150 一键部署/运维 CLI（Agent 客户端入口）。
# 契约：deploy/agent/contract.json
# 用法：deploy/agent/deploy.sh <preflight|init|up|down|status|verify|logs|backup|rollback|seed-voices> [--json]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DOCKER_DIR="$ROOT/deploy/docker"
ENV_FILE="$DOCKER_DIR/.env"
EXAMPLE_ENV="$DOCKER_DIR/.env.example"
PROFILE="${KUNYU_PROFILE:-full}"
COMPOSE=""

log() { printf '%s\n' "$*" >&2; }
die() { log "ERROR: $*"; exit "${2:-1}"; }

load_env() {
  [ -f "$ENV_FILE" ] || die "缺少 $ENV_FILE；先运行: $0 init" 2
  set -a; . "$ENV_FILE"; set +a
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
check_line() { printf '%s|%s|%s\n' "$1" "$2" "$3" >> "${CHECK_FILE:-/dev/stdout}"; }

preflight() {
  local json="${1:-}"
  STATE_DIR="${KUNYU_STATE_DIR:-/srv/kunyu}"
  MODELS_DIR="${KUNYU_MODELS_DIR:-/srv/kunyu/models}"
  LLM_MODELS_DIR="${KUNYU_LLM_MODELS_DIR:-/mnt/data1/models}"
  if [ -f "$ENV_FILE" ]; then set -a; . "$ENV_FILE"; set +a; fi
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

  for f in \
    "$MODELS_DIR/render/code/models/musetalkV15/unet.pth" \
    "$MODELS_DIR/render/code/models/whisper/pytorch_model.bin" \
    "$MODELS_DIR/render/avatar_a36/latents.pt" \
    "$MODELS_DIR/asr/sensevoice/model.int8.onnx" \
    "$MODELS_DIR/tts/Qwen3-TTS-12Hz-1.7B-Base" \
    "$MODELS_DIR/tts/ref_1.wav" \
    "$LLM_MODELS_DIR/Qwen3.6-35B-A3B-w8a8"
  do
    [ -e "$f" ] && check_line "model:$(basename "$f")" ok "$f" || check_line "model:$(basename "$f")" fail "缺 $f"
  done

  local df_path="$STATE_DIR"; [ -d "$df_path" ] || df_path="$ROOT"
  local df_avail; df_avail=$(df -Pk "$df_path" 2>/dev/null | awk 'NR==2{print $4}' || echo 0)
  if [ "${df_avail:-0}" -ge 157286400 ]; then
    check_line disk ok "$((df_avail/1024/1024))GB available"
  else
    check_line disk fail "$((df_avail/1024/1024))GB available, need >=150GB"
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
sys.exit(0 if not missing else 2)
PY
    rc=$?
    return "$rc"
  else
    awk -F'|' '{printf "%-42s %-4s %s\n",$1,$2,$3}' "$out"
  fi
}

init() {
  [ -f "$ENV_FILE" ] || cp "$EXAMPLE_ENV" "$ENV_FILE"
  load_env
  mkdir -p "$STATE_DIR"/{data,meeting_host,logs,certs} "$STATE_DIR"/{tts_voices,llm-cache,backups}
  [ -f "$STATE_DIR/config.yaml" ] || cp "$ROOT/config.yaml" "$STATE_DIR/config.yaml"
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
  verify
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
  local names=(kunyu-app kunyu-asr kunyu-render kunyu-tts kunyu-llm)
  local containers=""
  for n in "${names[@]}"; do
    local st; st=$(docker inspect -f '{{.State.Status}}' "$n" 2>/dev/null | tr -d '\n' || true); [ -n "$st" ] || st=missing
    containers+="${containers:+,}{\"name\":\"$n\",\"status\":\"$st\"}"
  done
  local endpoints=""
  add_ep() { local name="$1" url="$2"; shift 2; local code; code=$(http_code "$url" "$@"); endpoints+="${endpoints:+,}{\"name\":\"$name\",\"http\":$code}"; }
  add_ep app "https://127.0.0.1:8010/api/host/status" -k
  add_ep asr "http://127.0.0.1:18800/healthz"
  add_ep render "http://127.0.0.1:18830/health"
  add_ep tts "http://127.0.0.1:8002/v1/audio/voices"
  add_ep llm "http://127.0.0.1:18010/v1/models"
  printf '{"containers":[%s],"endpoints":[%s]}\n' "$containers" "$endpoints"
}

verify() {
  local failures=0 out=""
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
  check_ep app "https://127.0.0.1:8010/api/host/status" -k
  check_ep asr "http://127.0.0.1:18800/healthz"
  check_ep render "http://127.0.0.1:18830/health"
  check_ep tts "http://127.0.0.1:8002/v1/audio/voices"
  check_ep llm "http://127.0.0.1:18010/v1/models"
  printf '{"ok":%s,"endpoints":[%s]}\n' "$([ "$failures" -eq 0 ] && echo true || echo false)" "$out"
  [ "$failures" -eq 0 ] || return 1
}

backup() {
  load_env
  mkdir -p "$STATE_DIR/backups"
  local f="$STATE_DIR/backups/kunyu-state-$(date +%Y%m%d-%H%M%S).tar.gz"
  tar czf "$f" -C "$STATE_DIR" config.yaml certs data meeting_host 2>/dev/null || true
  echo "$f"
}

rollback() {
  local f="${1:?usage: deploy.sh rollback <tarball>}"
  [ -f "$f" ] || die "找不到 $f"
  load_env
  tar xzf "$f" -C "$STATE_DIR"
  detect_compose && compose_down || true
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
    python3 "$ROOT/scripts/seed_voices_8002.py" \
      --api-url "$base" --config "$cfg" \
      --data-dir "$ROOT/data/voice-seeds" "$@"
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
  seed-voices) seed_voices ;;
  prewarm-render) prewarm_render ;;
  *) die "usage: $0 {preflight|init|up|down|status|verify|logs|backup|rollback|seed-voices}" 1 ;;
esac
