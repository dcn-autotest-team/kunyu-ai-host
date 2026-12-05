#!/usr/bin/env bash
# 把当前 150 上的代码/模型整理成 KUNYU_MODELS_DIR 布局。
# 用法：
#   sudo bash deploy/models/export-current.sh                 # 默认 copy（Docker 挂载需要真实文件）
#   sudo MODE=symlink bash deploy/models/export-current.sh     # 仅同机 host 服务省空间；不要给 Docker 用
#   sudo bash deploy/models/export-current.sh /srv/kunyu/models
set -euo pipefail

MODE="${MODE:-copy}"
ROOT="${1:-${KUNYU_MODELS_DIR:-/srv/kunyu/models}}"
RENDER_SRC="${RENDER_SRC:-/root/musetalk-poc}"
ASR_SRC="${ASR_SRC:-/root/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17}"
TTS_SRC="${TTS_SRC:-/root/qwen3tts-vllm/weights/Qwen3-TTS-12Hz-1.7B-Base}"
REF_SRC="${REF_SRC:-/root/qwen3tts-vllm/ref_1.wav}"

mkdir -p "$ROOT/render" "$ROOT/asr" "$ROOT/tts"

put() { # $1 src $2 dst
  local src="$1" dst="$2"
  [ -e "$src" ] || { echo "WARN missing: $src" >&2; return 0; }
  rm -rf "$dst"
  if [ "$MODE" = "copy" ]; then
    cp -aL "$src" "$dst"
  else
    ln -s "$src" "$dst"
  fi
}

put "$RENDER_SRC/code" "$ROOT/render/code"
put "$RENDER_SRC/code/data/avatars/a36" "$ROOT/render/avatar_a36"
cp -a "$RENDER_SRC/musetalk_server.py" "$ROOT/render/musetalk_server.py"
cp -a "$RENDER_SRC/musetalk_api.py" "$ROOT/render/musetalk_api.py"

mkdir -p "$ROOT/render/code/kernel_meta"
put "$ASR_SRC" "$ROOT/asr/sensevoice"
put "$TTS_SRC" "$ROOT/tts/Qwen3-TTS-12Hz-1.7B-Base"
cp -a "$REF_SRC" "$ROOT/tts/ref_1.wav"

cat > "$ROOT/local-manifest.json" <<EOF
{
  "schema_version": 1,
  "generated_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "mode": "$MODE",
  "root": "$ROOT",
  "items": {
    "render": "$ROOT/render",
    "avatar_a36": "$ROOT/render/avatar_a36",
    "asr_sensevoice": "$ROOT/asr/sensevoice",
    "tts_qwen3_base": "$ROOT/tts/Qwen3-TTS-12Hz-1.7B-Base",
    "tts_ref_wav": "$ROOT/tts/ref_1.wav"
  }
}
EOF

echo "模型目录已生成：$ROOT"
du -shL "$ROOT"/* 2>/dev/null | sed 's/^/  /'
echo "清单：$ROOT/local-manifest.json"
echo "LLM 权重不在此 bundle：请设置 KUNYU_LLM_MODELS_DIR（默认 /mnt/data1/models，Qwen3.6-35B-A3B-w8a8）。"
