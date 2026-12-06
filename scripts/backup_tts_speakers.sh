#!/usr/bin/env bash
# Backup the prod-tts speaker cache (cloned user voices) to the host.
#
# prod-tts stores every uploaded/cloned voice as a self-contained safetensors
# file in ~/.cache/vllm-omni/speakers inside the container.  A container
# restart keeps them (the service scans the directory), but a container
# delete/recreate loses them.  This script keeps a host-side copy and a
# manifest so restore_tts_speakers.sh can put them back.
#
# It is read-only with respect to the running service: docker cp only reads.
#
# Usage:
#   bash scripts/backup_tts_speakers.sh
#   BACKUP_ROOT=/tmp/kunyu-tts-speakers-dry KEEP=2 bash scripts/backup_tts_speakers.sh
#
# Env:
#   TTS_CONTAINER  default prod-tts
#   BACKUP_ROOT    default /root/kunyu-backups/tts-speakers
#   KEEP           number of timestamped backups to retain (default 10)
set -euo pipefail

CONTAINER=${TTS_CONTAINER:-prod-tts}
SPEAKER_DIR=/root/.cache/vllm-omni/speakers
BACKUP_ROOT=${BACKUP_ROOT:-/root/kunyu-backups/tts-speakers}
KEEP=${KEEP:-10}
STAMP=$(date +%Y%m%d-%H%M%S)
DEST="$BACKUP_ROOT/$STAMP"

if ! docker inspect "$CONTAINER" >/dev/null 2>&1; then
    echo "FATAL: container $CONTAINER not found" >&2
    exit 1
fi

umask 077
mkdir -p "$BACKUP_ROOT" "$DEST"
chmod 700 "$BACKUP_ROOT" "$DEST"

# docker cp reads the directory while the service may be writing a new voice.
# Copy into a staging dir, then validate and atomically publish.
STAGE="$BACKUP_ROOT/.staging-$STAMP"
rm -rf "$STAGE"
mkdir -p "$STAGE"
chmod 700 "$STAGE"
if ! docker cp "$CONTAINER:$SPEAKER_DIR/." "$STAGE/" 2>/dev/null; then
    echo "FATAL: docker cp $CONTAINER:$SPEAKER_DIR failed" >&2
    rm -rf "$STAGE"
    exit 1
fi

COUNT=$(find "$STAGE" -maxdepth 1 -type f -name '*.safetensors' | wc -l | tr -d ' ')
if [ "${COUNT:-0}" -eq 0 ]; then
    echo "FATAL: no *.safetensors found in $SPEAKER_DIR" >&2
    rm -rf "$STAGE"
    exit 1
fi

# A truncated file can appear if the service was mid-write.  Drop files that
# are smaller than a sane minimum and report them; never publish a bad backup.
VALID=0
for f in "$STAGE"/*.safetensors; do
    [ -e "$f" ] || continue
    size=$(stat -c '%s' "$f")
    if [ "$size" -lt 1024 ]; then
        echo "WARN: skipping truncated $(basename "$f") (${size}B)" >&2
        rm -f "$f"
    else
        VALID=$((VALID + 1))
    fi
done
if [ "$VALID" -eq 0 ]; then
    echo "FATAL: no valid speaker files after validation" >&2
    rm -rf "$STAGE"
    exit 1
fi

( cd "$STAGE" && sha256sum *.safetensors > SHA256SUMS )

# Manifest: read metadata with the TTS container's Python (it has safetensors
# and the correct torch runtime).  Never import torch/safetensors in the host
# system Python; a partial torch install can crash the whole backup.
MANIFEST="$STAGE/manifest.json"
if docker exec -i "$CONTAINER" python3 - > "$MANIFEST" 2>/dev/null <<'PY'
import json
from pathlib import Path
from safetensors import safe_open

root = Path("/root/.cache/vllm-omni/speakers")
speakers = []
for path in sorted(root.glob("*.safetensors")):
    entry = {"file": path.name, "bytes": path.stat().st_size}
    try:
        with safe_open(str(path), framework="pt") as f:
            entry["metadata"] = dict(f.metadata() or {})
    except Exception as exc:
        entry["metadata_error"] = str(exc)
    speakers.append(entry)
print(json.dumps({"schema_version": 1, "speakers": speakers}, ensure_ascii=False, indent=2))
PY
then
    :
else
    # Fallback: filename-only manifest; backup/restore still works.
    python3 - "$STAGE" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
speakers = [
    {"file": path.name, "bytes": path.stat().st_size}
    for path in sorted(root.glob("*.safetensors"))
]
print(json.dumps({"schema_version": 1, "speakers": speakers}, ensure_ascii=False, indent=2))
PY
fi

# Publish atomically by renaming the staging dir.
rm -rf "$DEST"
mv "$STAGE" "$DEST"
chmod 700 "$DEST"
ln -sfn "$STAMP" "$BACKUP_ROOT/latest"

# Retain the newest $KEEP timestamped backups; never touch latest/ or the
# separate manual backups (tts-speakers-YYYYMMDD).
mapfile -t DIRS < <(find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -name '20*' | sort -r)
if [ "${#DIRS[@]}" -gt "$KEEP" ]; then
    for old in "${DIRS[@]:$KEEP}"; do
        rm -rf "$old"
    done
fi

echo "OK speakers=$VALID dir=$DEST"
