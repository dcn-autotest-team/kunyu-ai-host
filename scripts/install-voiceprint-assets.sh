#!/usr/bin/env bash
# 安装浏览器声纹所需的本地资产（模型 + onnxruntime-web）。
#
# 这些文件体积大且模型被 .gitignore 里的 *.onnx 排除，不跟着代码同步。
# 在部署机（150）上执行一次即可；页面只从 /assets 本地加载，不依赖公网 CDN。
#
# 用法: bash scripts/install-voiceprint-assets.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ORT_DIR="$ROOT/web/assets/vendor/ort"
MODEL_DIR="$ROOT/web/assets/models"
MODEL="$MODEL_DIR/campplus_cn_common.onnx"
ORT_VERSION="1.20.1"
ORT_BASE="https://cdn.jsdelivr.net/npm/onnxruntime-web@${ORT_VERSION}/dist"

mkdir -p "$ORT_DIR" "$MODEL_DIR"

if [ ! -s "$ORT_DIR/ort.min.js" ] || [ ! -s "$ORT_DIR/ort-wasm-simd-threaded.wasm" ]; then
    echo "[voiceprint] downloading onnxruntime-web ${ORT_VERSION}..."
    for f in ort.min.js ort-wasm-simd-threaded.wasm ort-wasm-simd-threaded.mjs; do
        curl -fsSL --max-time 120 -o "$ORT_DIR/$f" "$ORT_BASE/$f"
    done
else
    echo "[voiceprint] onnxruntime-web already present"
fi

if [ -s "$MODEL" ]; then
    echo "[voiceprint] model already present: $MODEL"
    exit 0
fi

# 优先用 150 已有的 3D-Speaker CAM++ ONNX（输入 x，输出 embedding，引擎已适配）；
# 其次用参考项目部署目录里的 campplus_cn_common.onnx。
CANDIDATES=(
    "/root/asr-models/speaker-embedding-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
    "/opt/senseaudio-meeting-mvp/models/campplus_cn_common.onnx"
)
for candidate in "${CANDIDATES[@]}"; do
    if [ -s "$candidate" ]; then
        echo "[voiceprint] copying model from $candidate"
        cp "$candidate" "$MODEL"
        echo "[voiceprint] model installed: $MODEL ($(stat -c%s "$MODEL") bytes)"
        exit 0
    fi
done

echo "[voiceprint] ERROR: no CAM++ ONNX model found." >&2
echo "  Put a CAM++ 192-d speaker-embedding ONNX at: $MODEL" >&2
echo "  (input feats/x [1,T,80], output embedding [1,192])" >&2
exit 1
