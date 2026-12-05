#!/usr/bin/env bash
set -euo pipefail
AVATAR_ID="${AVATAR_ID:?请设置 AVATAR_ID（已部署的形象 ID）}"
PORT="${PORT:-8010}"
MODEL="${MODEL:-musetalk}"
export PYTHONIOENCODING="utf-8"
echo "启动鲲语 AI 会议主持：avatar=${AVATAR_ID} port=${PORT} model=${MODEL}"
exec python app.py --transport webrtc --model "${MODEL}" --avatar_id "${AVATAR_ID}" --listenport "${PORT}"
