#!/usr/bin/env bash
# 把当前 150 上的代码/模型/主持资产整理成可搬运布局。
# 用法：
#   sudo bash deploy/models/export-current.sh /srv/kunyu/models
#   sudo bash deploy/models/export-current.sh /srv/kunyu/models /srv/kunyu
#   sudo MODE=symlink bash deploy/models/export-current.sh ...   # 仅同机 host，不要给 Docker
#
# 第二个参数（可选）是状态目录：会额外导出 data/voice-seeds 和 m01/m02 固定缓存，
# 供 deploy.sh bootstrap --assets 使用。不传则导出到 $ROOT/voice-seeds 和
# $ROOT/cache/clips/<avatar>。
set -euo pipefail

MODE="${MODE:-copy}"
ROOT="${1:-${KUNYU_MODELS_DIR:-/srv/kunyu/models}}"
STATE_ROOT="${2:-}"
RENDER_SRC="${RENDER_SRC:-/root/musetalk-poc}"
ASR_SRC="${ASR_SRC:-/root/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17}"
TTS_SRC="${TTS_SRC:-/root/qwen3tts-vllm/weights/Qwen3-TTS-12Hz-1.7B-Base}"
SMART_TURN_SRC="${SMART_TURN_SRC:-/root/kunyu-app/models/smart-turn-v3.2-cpu.onnx}"
JEV_CKPT_SRC="${JEV_CKPT_SRC:-/root/jev-npu/checkpoints/jev-tiny}"
JEV_SDK_SRC="${JEV_SDK_SRC:-/root/jev-npu/sdkroot/src}"
VOICE_SEEDS_SRC="${VOICE_SEEDS_SRC:-/root/kunyu-app/data/voice-seeds}"
CACHE_SRC="${CACHE_SRC:-/root/kunyu-app/meeting_host/cache/clips/wave_stage_man}"
AVATAR_ID="${KUNYU_AVATAR_ID:-wave_stage_man}"

mkdir -p "$ROOT/render" "$ROOT/asr" "$ROOT/tts" "$ROOT/smart-turn" "$ROOT/jev"

put() { # $1 src $2 dst
  local src="$1" dst="$2"
  [ -e "$src" ] || { echo "WARN missing: $src" >&2; return 0; }
  rm -rf "$dst"
  mkdir -p "$(dirname "$dst")"
  if [ "$MODE" = "copy" ]; then
    cp -aL "$src" "$dst"
  else
    ln -s "$src" "$dst"
  fi
}

# Render code 已包含 code/data/avatars/<avatar>；app 容器直接挂这个子目录。
put "$RENDER_SRC/code" "$ROOT/render/code"
cp -a "$RENDER_SRC/musetalk_server.py" "$ROOT/render/musetalk_server.py"
cp -a "$RENDER_SRC/musetalk_api.py" "$ROOT/render/musetalk_api.py"
mkdir -p "$ROOT/render/code/kernel_meta"

put "$ASR_SRC" "$ROOT/asr/sensevoice"
put "$TTS_SRC" "$ROOT/tts/Qwen3-TTS-12Hz-1.7B-Base"
# 句尾判定：Smart Turn ONNX（默认开启）与 Jev-Tiny（首页对话端点，可选）
put "$SMART_TURN_SRC" "$ROOT/smart-turn/smart-turn-v3.2-cpu.onnx"
put "$JEV_CKPT_SRC" "$ROOT/jev/jev-tiny"
put "$JEV_SDK_SRC" "$ROOT/jev/sdk"

# 音色种子（m01 默认；m02 保留回退）与固定话术缓存。
if [ -n "$STATE_ROOT" ]; then
  mkdir -p "$STATE_ROOT/data" "$STATE_ROOT/meeting_host/cache/clips"
  put "$VOICE_SEEDS_SRC" "$STATE_ROOT/data/voice-seeds"
  put "$CACHE_SRC" "$STATE_ROOT/meeting_host/cache/clips/$AVATAR_ID"
  VOICE_OUT="$STATE_ROOT/data/voice-seeds"
  CACHE_OUT="$STATE_ROOT/meeting_host/cache/clips/$AVATAR_ID"
else
  put "$VOICE_SEEDS_SRC" "$ROOT/voice-seeds"
  put "$CACHE_SRC" "$ROOT/cache/clips/$AVATAR_ID"
  VOICE_OUT="$ROOT/voice-seeds"
  CACHE_OUT="$ROOT/cache/clips/$AVATAR_ID"
fi

cat > "$ROOT/local-manifest.json" <<EOF
{
  "schema_version": 1,
  "generated_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "mode": "$MODE",
  "root": "$ROOT",
  "avatar_id": "$AVATAR_ID",
  "items": {
    "render": "$ROOT/render",
    "render_avatar": "$ROOT/render/code/data/avatars/$AVATAR_ID",
    "asr_sensevoice": "$ROOT/asr/sensevoice",
    "tts_qwen3_base": "$ROOT/tts/Qwen3-TTS-12Hz-1.7B-Base",
    "smart_turn": "$ROOT/smart-turn/smart-turn-v3.2-cpu.onnx",
    "jev_tiny": "$ROOT/jev/jev-tiny",
    "jev_sdk": "$ROOT/jev/sdk",
    "voice_seeds": "$VOICE_OUT",
    "fixed_cache": "$CACHE_OUT"
  }
}
EOF

echo "模型/资产目录已生成：$ROOT"
[ -n "$STATE_ROOT" ] && echo "状态资产：$STATE_ROOT"
du -shL "$ROOT"/* "$VOICE_OUT" "$CACHE_OUT" 2>/dev/null | sed 's/^/  /'
echo "清单：$ROOT/local-manifest.json"
echo "LLM 权重不在此 bundle：请设置 KUNYU_LLM_MODELS_DIR（默认 /mnt/data1/models，Qwen3.6-35B-A3B-w8a8）。"
