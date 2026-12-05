#!/usr/bin/env bash
# systemd ExecStart：卡 3 / 18817，流式 code2wav hybrid 25:15。
# 由 kunyu-tts-c2w.service 管理；生产默认不 enable，切换 profile c2w 时启动。
set -euo pipefail

ROOT="${KUNYU_ROOT:-/root/kunyu-app}"
NPU="${TTS_C2W_NPU:-3}"
PORT="${TTS_C2W_PORT:-18817}"
NAME="${TTS_C2W_NAME:-kunyu-tts-c2w}"
MODEL="${TTS_C2W_MODEL:-/root/qwen3tts-vllm/weights/Qwen3-TTS-12Hz-1.7B-Base}"
REF="${TTS_C2W_REF:-/root/qwen3tts-vllm/ref_1.wav}"
REF_TEXT="${TTS_C2W_REF_TEXT:-然而在这方面申根区有点像一个国家}"
IMG="${TTS_C2W_IMAGE:-quay.io/ascend/vllm-omni:v0.20.0}"
WORK="${TTS_C2W_WORK:-/root/tts_c2w}"
HOME_DIR="${TTS_C2W_HOME:-$WORK/home-prod}"
OUT="${TTS_C2W_OUT:-$WORK/out}"
PATCH="$ROOT/optimization/tts_code2wav/patch"
READY="${TTS_C2W_READY:-/tmp/kunyu-tts-c2w-ready}"
CODEC_HYBRID="${TTS_C2W_CODEC_HYBRID:-25:15}"

log() { printf '[tts-c2w] %s\n' "$*"; }
die() { printf '[tts-c2w] ERROR: %s\n' "$*" >&2; exit 1; }

cleanup() {
  local rc=$?
  log "cleanup (rc=$rc)"
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  rm -f "$READY"
}
trap cleanup EXIT INT TERM

npu_mb=$(npu-smi info -t proc-mem -i "$NPU" 2>/dev/null | awk -F'Process memory\(MB\):' '/Process memory\(MB\):/ {gsub(/[^0-9]/,"",$2); s+=$2} END{print s+0}')
log "NPU$NPU proc mem = ${npu_mb}MB"
if [ "${npu_mb}" -ge 1000 ]; then die "NPU$NPU busy (${npu_mb}MB); refusing to start"; fi
if ss -lnt 2>/dev/null | grep -q ":$PORT "; then die "port $PORT busy"; fi

mkdir -p "$HOME_DIR" "$OUT"
rm -f "$READY"
docker rm -f "$NAME" >/dev/null 2>&1 || true

log "starting container $NAME on NPU$NPU port $PORT (KT_CODEC_CHUNK_HYBRID=$CODEC_HYBRID)"
docker run -d --name "$NAME" --privileged --network host \
  -e ASCEND_RT_VISIBLE_DEVICES="$NPU" -e HOME=/work/home \
  -e PYTORCH_NPU_ALLOC_CONF=expandable_segments:True -e TORCH_DEVICE_BACKEND_AUTOLOAD=1 \
  -e VLLM_WORKER_MULTIPROC_METHOD=spawn \
  -e KT_TRACE=0 -e KT_STREAM=1 -e KT_CODEC_CHUNK_HYBRID="$CODEC_HYBRID" \
  -e KT_DUMP_CODES=0 -e KT_TAG=c2w \
  -e PYTHONPATH=/usr/local/Ascend/ascend-toolkit/latest/python/site-packages:/usr/local/Ascend/ascend-toolkit/latest/opp/built-in/op_impl/ai_core/tbe:/usr/local/Ascend/cann-8.5.1/python/site-packages:/usr/local/Ascend/cann-8.5.1/opp/built-in/op_impl/ai_core/tbe:/work/patch \
  -v /usr/local/dcmi:/usr/local/dcmi:ro -v /usr/local/bin/npu-smi:/usr/local/bin/npu-smi:ro \
  -v /usr/local/Ascend/driver:/usr/local/Ascend/driver:ro -v /etc/ascend_install.info:/etc/ascend_install.info:ro \
  -v "$MODEL":/work/weights:ro -v "$REF":/work/ref_1.wav:ro \
  -v "$HOME_DIR":/work/home -v "$OUT":/work/out -v "$PATCH":/work/patch:ro \
  --shm-size 1g --entrypoint bash "$IMG" -c "
    source /usr/local/Ascend/ascend-toolkit/set_env.sh 2>/dev/null
    export PYTORCH_NPU_ALLOC_CONF=expandable_segments:True ASCEND_RT_VISIBLE_DEVICES=$NPU
    export TORCH_DEVICE_BACKEND_AUTOLOAD=1 VLLM_WORKER_MULTIPROC_METHOD=spawn
    export KT_TRACE=0 KT_STREAM=1 KT_CODEC_CHUNK_HYBRID=$CODEC_HYBRID KT_DUMP_CODES=0 KT_TAG=c2w
    export PYTHONPATH=\$PYTHONPATH:/work/patch
    cd /work
    exec vllm serve /work/weights --omni --host 0.0.0.0 --port $PORT --served-model-name qwen3-tts --trust-remote-code > /work/out/serve_c2w.log 2>&1
  " >/dev/null

log "waiting health (up to 400s) ..."
ready=0
for i in $(seq 1 200); do
  if curl -sS -m 3 -o /dev/null "http://127.0.0.1:$PORT/health" 2>/dev/null; then
    ready=1; log "health ready after $((i*2))s"; break
  fi
  docker inspect "$NAME" >/dev/null 2>&1 || { log "container died"; tail -80 "$OUT/serve_c2w.log" >&2; exit 4; }
  sleep 2
done
[ "$ready" = 1 ] || { log "health timeout"; tail -100 "$OUT/serve_c2w.log" >&2; exit 4; }

log "seed voice zh_female_ref1"
if ! curl -sS -m 5 "http://127.0.0.1:$PORT/v1/audio/voices" 2>/dev/null | grep -q 'zh_female_ref1'; then
  curl -sS -m 60 -X POST "http://127.0.0.1:$PORT/v1/audio/voices" \
    -F "audio_sample=@$REF;type=audio/wav" -F "name=zh_female_ref1" \
    -F "consent=consent_prod_c2w" -F "ref_text=$REF_TEXT" \
    -F "speaker_description=prod c2w ref_1" >/dev/null
fi

log "warmup (first request compiles ccec kernels)"
for text in "预热一下。" "本项预计需要1分钟。" "项目进展先到这里，接下来进入第2项：联调风险。" \
            "各位好，我是本次会议的 AI 主持鲲语。今天有3项议程：项目进展、联调风险、行动确认。现在开始第一项：项目进展，预计1分钟。"; do
  curl -sS -m 600 -X POST "http://127.0.0.1:$PORT/v1/audio/speech" -H 'Content-Type: application/json' \
    -d "{\"input\":\"$text\",\"voice\":\"zh_female_ref1\",\"response_format\":\"pcm\",\"speed\":1.0,\"language\":\"Chinese\",\"task_type\":\"Base\",\"stream\":true,\"stream_format\":\"audio\",\"initial_codec_chunk_frames\":8}" \
    -o /dev/null -w "  warmup: %{http_code} ttfb=%{time_starttransfer}s total=%{time_total}s\n" || die "warmup failed"
done

date > "$READY"
log "ready marker: $READY"

# 等容器退出（systemd stop -> trap cleanup）
docker wait "$NAME" >/dev/null || true
log "container exited"
