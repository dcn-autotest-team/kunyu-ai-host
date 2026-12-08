#!/usr/bin/env bash
# ai-deploy.sh — 鲲语一键部署执行器（在目标机本机运行）
# 面向 agent：只读预检 → 计划 → 执行 → 验证门禁，失败即给出可执行的修复命令。
# 依据：deploy/docs/AI-DEPLOY-PLAYBOOK-20261208.md（w916 实测沉淀）
#
# 用法:
#   bash ai-deploy.sh --config targets/w916.conf --check        # 只预检
#   bash ai-deploy.sh --config targets/w916.conf --dry-run      # 打印计划
#   bash ai-deploy.sh --config targets/w916.conf                # 执行部署
#   bash ai-deploy.sh --config targets/w916.conf --verify-only  # 只跑验证
# 退出码: 0 ok / 2 预检缺失 / 3 环境漂移 / 4 启动失败 / 5 验证失败
set -u
MODE="deploy"; CONFIG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --config) CONFIG="${2:-}"; shift 2 ;;
    --check) MODE="check"; shift ;;
    --dry-run) MODE="dry-run"; shift ;;
    --verify-only) MODE="verify"; shift ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
[ -n "$CONFIG" ] || { echo "需要 --config FILE" >&2; exit 2; }
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "$CONFIG" in /*) ;; *) CONFIG="$HERE/$CONFIG" ;; esac
[ -f "$CONFIG" ] || { echo "找不到配置 $CONFIG" >&2; exit 2; }
# shellcheck disable=SC1090
. "$CONFIG"

FAIL=(); WARN=(); DRIFT=()
say()  { printf '%s\n' "$*"; }
ok()   { printf '  \033[32m[ok]\033[0m %s\n' "$*"; }
bad()  { printf '  \033[31m[FAIL]\033[0m %s\n' "$*"; FAIL+=("$*"); }
warn() { printf '  \033[33m[warn]\033[0m %s\n' "$*"; WARN+=("$*"); }
drift(){ printf '  \033[31m[DRIFT]\033[0m %s\n' "$*"; DRIFT+=("$*"); }
run()  { if [ "$MODE" = "dry-run" ]; then say "  + $*"; else eval "$@"; fi; }
code() { curl -s -k -o /dev/null -w '%{http_code}' --max-time "${2:-3}" "$1" 2>/dev/null; }

# ---------------- 预检 ----------------
preflight() {
  say "== 预检 ($CONFIG)"
  [ "$(uname -m)" = "aarch64" ] && ok "架构 aarch64" || bad "架构非 aarch64（模型/镜像不匹配）"

  local drv fw
  drv=$(head -1 /usr/local/Ascend/driver/version.info 2>/dev/null | cut -d= -f2)
  fw=$(head -1 /usr/local/Ascend/firmware/version.info 2>/dev/null | cut -d= -f2)
  [ "${drv:-}" = "${DRIVER_EXPECT:-26.2.rc1}" ] && ok "驱动 $drv" || drift "驱动 ${drv:-none} ≠ ${DRIVER_EXPECT:-26.2.rc1}（见 PLAYBOOK §1 升级命令）"
  [ "${fw:-}" = "${FIRMWARE_EXPECT:-9.2.0.2.200}" ] && ok "固件 $fw" || drift "固件 ${fw:-none} ≠ ${FIRMWARE_EXPECT:-9.2.0.2.200}"

  if [ "$(stat -c %d "$DATA_DIR" 2>/dev/null)" = "$(stat -c %d / 2>/dev/null)" ]; then
    bad "数据盘未独立挂载（$DATA_DIR 与 / 同一设备）：先 mount + 写 /etc/fstab，见 PLAYBOOK §3.3"
  else ok "数据盘已独立挂载 $DATA_DIR"; fi
  if awk -v d="$DATA_DIR" '!/^#/ && $2 != "/" && $2 != "" && index(d, $2) == 1 {found=1} END{exit !found}' /etc/fstab 2>/dev/null; then
    ok "/etc/fstab 已含 $DATA_DIR 所在挂载点"
  else warn "/etc/fstab 缺少 $DATA_DIR 所在挂载点（重启会丢权重）"; fi

  systemctl is-active docker >/dev/null 2>&1 && ok "docker 运行中" || warn "docker 未运行（部署时会 systemctl start docker）"

  local ncards; ncards=$(npu-smi info 2>/dev/null | grep -cE "910B")
  [ "${ncards:-0}" -ge "${REQUIRED_CARDS:-4}" ] && ok "NPU 卡数 $ncards ≥ ${REQUIRED_CARDS:-4}" || bad "NPU 卡数 ${ncards:-0} < ${REQUIRED_CARDS:-4}"

  local p owner ours
  for p in "$LLM_PORT" "$TTS_PORT" "$ASR_PORT" "$RENDER_PORT" "$APP_PORT"; do
    case "$p" in
      "$LLM_PORT") owner=kunyu-llm ;;
      "$TTS_PORT") owner=kunyu-tts ;;
      "$ASR_PORT") owner=kunyu-asr ;;
      "$RENDER_PORT") owner=kunyu-render ;;
      *) owner="" ;;
    esac
    if ss -ltn 2>/dev/null | grep -qE ":${p}\b"; then
      ours="no"
      [ -n "$owner" ] && [ "$(docker inspect -f '{{.State.Running}}' "$owner" 2>/dev/null)" = "true" ] && ours="container"
      [ -z "$owner" ] && [ "$p" = "$APP_PORT" ] && [ "$(systemctl is-active kunyu-app 2>/dev/null)" = "active" ] && ours="systemd"
      if [ "$ours" = "container" ]; then warn "端口 $p 由本机 $owner 占用（重建时会替换）"
      elif [ "$ours" = "systemd" ]; then warn "端口 $p 由 kunyu-app.service 占用（会重启替换）"
      else bad "端口 $p 被非本项目进程占用（ss -ltnp | grep $p）"; fi
    else ok "端口 $p 空闲"; fi
  done

  local img
  for img in "$LLM_IMAGE" "$TTS_IMAGE" "$ASR_IMAGE" "$RENDER_IMAGE"; do
    docker image inspect "$img" >/dev/null 2>&1 && ok "镜像存在 $img" || bad "缺镜像 $img（docker load 或从源机 save|load）"
  done

  [ -f "$LLM_MODEL/config.json" ] && ok "LLM 权重 $LLM_MODEL" || bad "缺 LLM 权重 $LLM_MODEL"
  [ -d "$TTS_WEIGHTS" ] && ok "TTS 权重 $TTS_WEIGHTS" || bad "缺 TTS 权重 $TTS_WEIGHTS"
  [ -d "$ASR_WEIGHTS" ] && ok "ASR 权重 $ASR_WEIGHTS" || bad "缺 ASR 权重 $ASR_WEIGHTS"
  [ -d "$MUSETALK_DIR/code" ] && ok "MuseTalk 目录 $MUSETALK_DIR" || bad "缺 MuseTalk 目录 $MUSETALK_DIR"
  [ -d "$APP_DIR" ] && [ -f "$APP_DIR/app.py" ] && ok "应用目录 $APP_DIR" || bad "缺应用 $APP_DIR（先同步代码）"
  [ -f "$APP_DIR/config.yaml" ] && ok "config.yaml" || bad "缺 $APP_DIR/config.yaml"
  [ -f "$APP_DIR/.env" ] && ok ".env" || warn "缺 $APP_DIR/.env（LLM/ASR/TTS 外部凭据不会生效）"

  if [ -f "$APP_DIR/certs/cert.pem" ]; then
    openssl x509 -in "$APP_DIR/certs/cert.pem" -noout -ext subjectAltName 2>/dev/null | grep -qi "$HOST_IP" \
      && ok "证书含 SAN $HOST_IP" || warn "证书缺 SAN $HOST_IP（浏览器会拒绝，见 PLAYBOOK §3.9）"
  else warn "缺证书（部署时会生成带 SAN 的自签证书）"; fi

  say ""
  if [ ${#FAIL[@]} -gt 0 ]; then say "预检失败 ${#FAIL[@]} 项，先修上面的 FAIL 再部署。"; return 2; fi
  if [ ${#DRIFT[@]} -gt 0 ]; then say "环境漂移 ${#DRIFT[@]} 项（驱动/固件需升级，见 PLAYBOOK §1）。"; return 3; fi
  say "预检通过。"; return 0
}

# ---------------- 证书 ----------------
ensure_cert() {
  [ -f "$APP_DIR/certs/cert.pem" ] && return 0
  say "== 生成自签证书（SAN=IP:$HOST_IP）"
  run "mkdir -p '$APP_DIR/certs'"
  run "openssl req -x509 -newkey rsa:2048 -nodes -days 1095 -subj '/CN=$HOST_IP' -addext 'subjectAltName=IP:$HOST_IP,DNS:localhost' -keyout '$APP_DIR/certs/key.pem' -out '$APP_DIR/certs/cert.pem' >/dev/null 2>&1"
}

# ---------------- 容器 ----------------
common_mounts() {
  echo "-v /usr/local/dcmi:/usr/local/dcmi -v /usr/local/bin/npu-smi:/usr/local/bin/npu-smi:ro -v /usr/local/Ascend/driver:/usr/local/Ascend/driver:ro -v /etc/ascend_install.info:/etc/ascend_install.info"
}
map="-v /usr/local/dcmi:/usr/local/dcmi -v /usr/local/bin/npu-smi:/usr/local/bin/npu-smi:ro -v /usr/local/Ascend/driver:/usr/local/Ascend/driver:ro -v /etc/ascend_install.info:/etc/ascend_install.info"
devargs() { echo "--device /dev/davinci$1 --device /dev/davinci_manager --device /dev/devmm_svm --device /dev/hisi_hdc --network host -e ASCEND_RT_VISIBLE_DEVICES=0"; }

deploy_services() {
  say "== 生成 LLM 启动脚本（避免 shell 引号吃掉 JSON）"
  run "mkdir -p '$DATA_DIR/cmd' '$DATA_DIR/logs/llm' '$DATA_DIR/state/llm_cache'"
  if [ "$MODE" != "dry-run" ]; then
    cat > "$DATA_DIR/cmd/llm.sh" <<LLMCMD
#!/usr/bin/env bash
exec vllm serve $LLM_MODEL_IN_CONTAINER --served-model-name qwen4-35b \\
  --host 127.0.0.1 --port $LLM_PORT --trust-remote-code --chat-template /chat_template.jinja \\
  --quantization ascend --tensor-parallel-size 1 --max-model-len ${LLM_MAX_LEN:-131072} \\
  --max-num-seqs ${LLM_MAX_SEQS:-32} --max-num-batched-tokens 8192 \\
  --gpu-memory-utilization ${LLM_UTIL:-0.90} --enable-prefix-caching \\
  --enable-auto-tool-choice --tool-call-parser qwen4 --reasoning-parser qwen4 \\
  --compilation-config '{"cudagraph_mode":"FULL_DECODE_ONLY"}' \\
  --speculative-config '{"method":"mtp","num_speculative_tokens":2}' \\
  --engram-config '{"cpu_offload":true,"dp_shared_memory":false}' \\
  --additional-config '{"enable_cpu_binding":true,"multistream_overlap_shared_expert":true}' \\
  --async-scheduling
LLMCMD
    chmod +x "$DATA_DIR/cmd/llm.sh"; ok "写 $DATA_DIR/cmd/llm.sh"
  fi

  say "== LLM (卡$LLM_CARD :$LLM_PORT)"
  run "docker rm -f kunyu-llm >/dev/null 2>&1 || true"
  run "docker run -d --name kunyu-llm --restart unless-stopped $(devargs $LLM_CARD) \
    -e HCCL_SOCKET_IFNAME=${HCCL_IFNAME:-lo} -e HCCL_BUFFSIZE=1024 -e HCCL_OP_EXPANSION_MODE=AIV \
    -e VLLM_WORKER_MULTIPROC_METHOD=spawn -e VLLM_EXECUTE_MODEL_TIMEOUT_SECONDS=3000 \
    -e PYTORCH_NPU_ALLOC_CONF=expandable_segments:True -e OMP_PROC_BIND=false -e OMP_NUM_THREADS=1 \
    -e OPENBLAS_NUM_THREADS=1 -e TASK_QUEUE_ENABLE=1 $map \
    -v $DATA_DIR/models:/models:ro -v ${CHAT_TEMPLATE:-$DATA_DIR/chat_template.jinja}:/chat_template.jinja:ro \
    -v $DATA_DIR/cmd/llm.sh:/cmd.sh:ro -v $DATA_DIR/logs/llm:/logs -v $DATA_DIR/state/llm_cache:/root/.cache \
    --entrypoint bash $LLM_IMAGE /cmd.sh >/dev/null"

  say "== TTS (卡$TTS_CARD :$TTS_PORT)"
  run "docker rm -f kunyu-tts >/dev/null 2>&1 || true"
  run "docker run -d --name kunyu-tts --restart unless-stopped $(devargs $TTS_CARD) \
    -e PYTORCH_NPU_ALLOC_CONF=expandable_segments:True -e TORCH_DEVICE_BACKEND_AUTOLOAD=1 \
    -e VLLM_WORKER_MULTIPROC_METHOD=spawn $map \
    -v $TTS_WEIGHTS:/work/weights:ro -v $TTS_REF_WAV:/work/ref_1.wav:ro \
    -v $DATA_DIR/state/tts_voices:/root/.cache/vllm-omni -v $DATA_DIR/logs:/work/out --shm-size 1g \
    --entrypoint bash $TTS_IMAGE -c 'source /usr/local/Ascend/ascend-toolkit/set_env.sh 2>/dev/null; exec vllm serve /work/weights/Qwen3-TTS-12Hz-1.7B-Base --omni --host 0.0.0.0 --port $TTS_PORT --served-model-name qwen3-tts --trust-remote-code' >/dev/null"

  say "== ASR (卡$ASR_CARD :$ASR_PORT)"
  run "docker rm -f kunyu-asr >/dev/null 2>&1 || true"
  run "docker run -d --name kunyu-asr --restart unless-stopped $(devargs $ASR_CARD) \
    -e PYTORCH_NPU_ALLOC_CONF=expandable_segments:True -e TORCH_DEVICE_BACKEND_AUTOLOAD=1 \
    -e VLLM_WORKER_MULTIPROC_METHOD=spawn $map \
    -v $ASR_WEIGHTS:/work/weights:ro -v $DATA_DIR/logs:/work/out --shm-size 1g \
    --entrypoint bash $ASR_IMAGE -c 'source /usr/local/Ascend/ascend-toolkit/set_env.sh 2>/dev/null; exec vllm serve /work/weights --host 0.0.0.0 --port $ASR_PORT --served-model-name qwen3-asr --max-num-seqs 16 --max-model-len 32768 --gpu-memory-utilization ${ASR_UTIL:-0.7} --allowed-local-media-path / --no-enable-prefix-caching --async-scheduling' >/dev/null"

  say "== render (卡$RENDER_CARD :$RENDER_PORT)"
  run "docker rm -f kunyu-render >/dev/null 2>&1 || true"
  run "docker run -d --name kunyu-render --restart unless-stopped $(devargs $RENDER_CARD) \
    -e PYTORCH_NPU_ALLOC_CONF=expandable_segments:True $map \
    -v $MUSETALK_DIR:/root/musetalk-poc:ro -v $DATA_DIR/state/render_kernel_meta:/root/musetalk-poc/code/kernel_meta:rw \
    -e MUSETALK_HOST=0.0.0.0 -e MUSETALK_PORT=$RENDER_PORT -e MUSETALK_BATCH=${MUSETALK_BATCH:-32} \
    -e MUSETALK_AVATAR_ID=$AVATAR_ID -e MUSETALK_FPS=${KUNYU_RENDER_FPS:-30} -e MUSETALK_SOURCE_FPS=25 \
    -e PYTHONUNBUFFERED=1 $RENDER_IMAGE >/dev/null"
}

deploy_app() {
  say "== 应用 systemd (:$APP_PORT)"
  if [ "$MODE" != "dry-run" ]; then
    cat > /etc/systemd/system/kunyu-app.service <<UNIT
[Unit]
Description=Kunyu AI host ($HOST_IP:$APP_PORT, WebRTC)
After=network.target docker.service

[Service]
Type=simple
WorkingDirectory=$APP_DIR
Environment=TORCH_DEVICE_BACKEND_AUTOLOAD=0
Environment=TZ=Asia/Shanghai
Environment=HOST_MINUTES_LLM_MAX_TOKENS=800
ExecStartPre=/bin/sh -c 'mkdir -p $APP_DIR/data/actions; [ -s $APP_DIR/data/actions/actions.json ] || printf "[]\n" > $APP_DIR/data/actions/actions.json'
ExecStart=$APP_DIR/venv/bin/python app.py --transport webrtc --model remote_m150 --avatar_id $AVATAR_ID --listenport $APP_PORT --config config.yaml
Restart=always
RestartSec=3
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
UNIT
    ok "写 /etc/systemd/system/kunyu-app.service（日志走 journal，SELinux 友好）"
  fi
  run "systemctl daemon-reload"
  run "systemctl enable kunyu-app >/dev/null 2>&1 || true"
  run "systemctl restart kunyu-app"
}

wait_health() {
  say "== 等健康（LLM 冷启可达 10-25 分钟）"
  local i l a t r max=${WAIT_MAX:-180}
  for i in $(seq 1 "$max"); do
    l=$(code "http://127.0.0.1:$LLM_PORT/v1/models")
    a=$(code "http://127.0.0.1:$ASR_PORT/health")
    t=$(code "http://127.0.0.1:$TTS_PORT/v1/audio/voices")
    r=$(code "http://127.0.0.1:$RENDER_PORT/health")
    [ "$((i % 6))" -eq 0 ] && say "  ${i}0s llm=$l asr=$a tts=$t render=$r"
    [ "$l" = 200 ] && [ "$a" = 200 ] && [ "$t" = 200 ] && [ "$r" = 200 ] && { say "  全部就绪（${i}0s）"; return 0; }
    sleep 10
  done
  say "  等待超时，容器日志：docker logs kunyu-llm | tail -50"
  return 4
}

verify() {
  say "== 验证门禁"
  local rc=0 p
  for p in "$APP_PORT:https://127.0.0.1:$APP_PORT/api/host/status" "$ASR_PORT:http://127.0.0.1:$ASR_PORT/health" \
           "$TTS_PORT:http://127.0.0.1:$TTS_PORT/v1/audio/voices" "$RENDER_PORT:http://127.0.0.1:$RENDER_PORT/health" \
           "$LLM_PORT:http://127.0.0.1:$LLM_PORT/v1/models"; do
    local url="${p#*:}"; local c; c=$(code "$url" 6)
    if [ "$c" = 200 ] || { [ "${url#https}" != "$url" ] && [ "$c" = 200 ]; }; then ok "端点 $url → $c"; else bad "端点 $url → $c"; rc=5; fi
  done

  local lat; lat=$(curl -s -o /dev/null -w '%{time_total}' --max-time 120 \
    -X POST "http://127.0.0.1:$LLM_PORT/v1/chat/completions" -H 'Content-Type: application/json' \
    -d '{"model":"qwen4-35b","messages":[{"role":"user","content":"你好"}],"max_tokens":16}' 2>/dev/null)
  [ -n "$lat" ] && ok "LLM 热态问答 ${lat}s" || { bad "LLM 问答失败"; rc=5; }

  curl -s -o /tmp/aideploy-tts.wav --max-time 180 -X POST "http://127.0.0.1:$TTS_PORT/v1/audio/speech" \
    -H 'Content-Type: application/json' \
    -d '{"input":"联调验收定在周三。","voice":"zh_meet_m01","response_format":"wav","speed":1.0,"language":"Chinese","task_type":"Base","stream":false}' >/dev/null 2>&1
  if [ -s /tmp/aideploy-tts.wav ]; then ok "TTS 合成 $(stat -c%s /tmp/aideploy-tts.wav)B"; else bad "TTS 合成失败"; rc=5; fi

  curl -s -D /tmp/aideploy-render.hdr -o /tmp/aideploy-render.mp4 --max-time 300 \
    -X POST "http://127.0.0.1:$RENDER_PORT/render" --data-binary @/tmp/aideploy-tts.wav >/dev/null 2>&1
  if grep -qi 'x-frames' /tmp/aideploy-render.hdr 2>/dev/null; then
    ok "render 出帧 $(grep -i x-frames /tmp/aideploy-render.hdr | tr -d '\r' | awk '{print $2}') 帧"
  else bad "render 失败"; rc=5; fi
  return $rc
}

summary() {
  say ""
  say "== 汇总"
  printf '  app %-5s %s（%s）\n' "$APP_PORT" "$(code "https://127.0.0.1:$APP_PORT/api/host/status" 6)" "$(systemctl is-active kunyu-app 2>/dev/null)"
  printf '  llm %-5s %s\n' "$LLM_PORT" "$(code "http://127.0.0.1:$LLM_PORT/v1/models")"
  printf '  asr %-5s %s\n' "$ASR_PORT" "$(code "http://127.0.0.1:$ASR_PORT/health")"
  printf '  tts %-5s %s\n' "$TTS_PORT" "$(code "http://127.0.0.1:$TTS_PORT/v1/audio/voices")"
  printf '  rnd %-5s %s\n' "$RENDER_PORT" "$(code "http://127.0.0.1:$RENDER_PORT/health")"
  npu-smi info 2>/dev/null | grep -E "65536" | head -4 | sed 's/^/  /'
  say "  访问 https://$HOST_IP:$APP_PORT/host.html （自签证书需信任；证书必须带 SAN）"
}

# ---------------- main ----------------
case "$MODE" in
  check)
    preflight; exit $? ;;
  verify)
    verify; rc=$?; summary; exit $rc ;;
  dry-run)
    preflight || { say "(预检有未通过项，dry-run 继续打印计划)"; }
    ensure_cert; deploy_services; deploy_app; summary; exit 0 ;;
  deploy)
    preflight || rc=$?
    if [ "${rc:-0}" -eq 2 ]; then exit 2; fi
    if [ "${rc:-0}" -eq 3 ]; then say "环境漂移，先升级驱动/固件（PLAYBOOK §1），或改配置放行"; exit 3; fi
    systemctl is-active docker >/dev/null 2>&1 || systemctl start docker
    ensure_cert; deploy_services; deploy_app
    wait_health || exit 4
    verify || exit 5
    summary; exit 0 ;;
esac
