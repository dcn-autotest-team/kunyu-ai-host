#!/usr/bin/env bash
# Restore the prod-tts speaker cache from a host backup.
#
# WARNING: this stops the TTS vLLM process and starts it again (start_all.sh),
# so run it only in a maintenance window, never during a meeting.
#
# Usage:
#   bash scripts/restore_tts_speakers.sh --yes [BACKUP_DIR]
#   bash scripts/restore_tts_speakers.sh --yes /root/kunyu-backups/tts-speakers/latest
#
# Without --yes it only prints what it would do.
set -euo pipefail

CONTAINER=${TTS_CONTAINER:-prod-tts}
SPEAKER_DIR=/root/.cache/vllm-omni/speakers
BACKUP_ROOT=${BACKUP_ROOT:-/root/kunyu-backups/tts-speakers}
CONFIRM=no
if [ "${1:-}" = "--yes" ]; then
    CONFIRM=yes
    shift
fi
SRC=${1:-"$BACKUP_ROOT/latest"}

if [ ! -d "$SRC" ]; then
    echo "FATAL: backup directory not found: $SRC" >&2
    exit 1
fi
SRC=$(readlink -f "$SRC")
COUNT=$(find "$SRC" -maxdepth 1 -type f -name '*.safetensors' | wc -l | tr -d ' ')
if [ "${COUNT:-0}" -eq 0 ]; then
    echo "FATAL: no *.safetensors in $SRC" >&2
    exit 1
fi

echo "restore source: $SRC ($COUNT speakers)"
if [ "$CONFIRM" != "yes" ]; then
    echo "dry-run only; re-run with --yes to stop prod-tts and restore"
    exit 0
fi

if ! docker inspect "$CONTAINER" >/dev/null 2>&1; then
    echo "FATAL: container $CONTAINER not found" >&2
    exit 1
fi

echo "copying speakers into $CONTAINER:$SPEAKER_DIR ..."
docker cp "$SRC/." "$CONTAINER:$SPEAKER_DIR/"

echo "stopping vllm serve in $CONTAINER ..."
docker exec "$CONTAINER" bash -c 'pkill -f "[v]llm serve" || true'
sleep 2

echo "starting services via /root/prod/start_all.sh ..."
bash /root/prod/start_all.sh

echo -n "waiting for TTS /health ... "
for i in $(seq 1 120); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 \
        http://127.0.0.1:8002/health 2>/dev/null || true)
    if [ "$code" = "200" ]; then
        echo "ready"
        break
    fi
    sleep 2
done
if [ "$code" != "200" ]; then
    echo "TIMEOUT; check /root/prod/logs/serve_tts.log" >&2
    exit 1
fi

echo "restored voices:"
curl -s --max-time 5 http://127.0.0.1:8002/v1/audio/voices \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print("  " + ", ".join(sorted((d.get("voices") or []) + [v.get("name","") for v in (d.get("uploaded_voices") or [])])))'
