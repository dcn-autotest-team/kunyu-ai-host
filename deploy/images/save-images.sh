#!/usr/bin/env bash
# 把本机镜像导出成离线包（给没有外网的 Agent 节点）。
# 注意：vllm-omni + vllm-ascend 约 57GB，导出后更大；确认磁盘 ≥150GB。
set -euo pipefail
OUT="${1:-${KUNYU_IMAGE_DIR:-/srv/kunyu/images}}"
mkdir -p "$OUT"
for img in \
  quay.io/ascend/vllm-omni:v0.20.0 \
  quay.nju.edu.cn/ascend/vllm-ascend:nightly-main-openeuler \
  "${APP_IMAGE:-kunyu-app:demo}" \
  "${ASR_IMAGE:-kunyu-asr:demo}" \
  "${RENDER_IMAGE:-kunyu-render:demo}"
do
  if ! docker image inspect "$img" >/dev/null 2>&1; then
    echo "SKIP (not built/loaded): $img" >&2
    continue
  fi
  safe="$(echo "$img" | tr '/:@' '___')"
  echo "saving $img -> $OUT/$safe.tar"
  docker save -o "$OUT/$safe.tar" "$img"
  sha256sum "$OUT/$safe.tar" >> "$OUT/SHA256SUMS"
done
echo "done: $OUT"
