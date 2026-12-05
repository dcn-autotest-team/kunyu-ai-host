#!/usr/bin/env bash
# Daily git bundle backup for the 150 deployment repo.
# Writes to two volumes: /mnt/data2 (different disk) and /root (same disk).
set -uo pipefail

REPO=/root/kunyu-app
PRIMARY=/mnt/data2/kunyu-git-backup
SECONDARY=/root/kunyu-backups/git
LOG=$SECONDARY/backup.log
STAMP=$(date +%Y%m%d-%H%M%S)
LOCK=/tmp/kunyu-git-backup.lock

exec 9>"$LOCK"
if ! flock -n 9; then
  echo "$(date -Is) another backup is running; skip" >>"$LOG"
  exit 0
fi

mkdir -p "$PRIMARY" "$SECONDARY"
tmp="$SECONDARY/.kunyu-app-$STAMP.bundle.tmp"
if ! git -C "$REPO" bundle create "$tmp" --all >>"$LOG" 2>&1; then
  echo "$(date -Is) ERROR bundle create failed" >>"$LOG"
  rm -f "$tmp"
  exit 1
fi
if ! git bundle verify "$tmp" >>"$LOG" 2>&1; then
  echo "$(date -Is) ERROR bundle verify failed" >>"$LOG"
  rm -f "$tmp"
  exit 1
fi

final="$SECONDARY/kunyu-app-$STAMP.bundle"
mv "$tmp" "$final"
sha256sum "$final" >"$final.sha256"

# Primary copy on the other volume. If it is not mounted, keep the local copy
# and record a hard failure so the next run/operator notices.
if [ -d "$PRIMARY" ]; then
  cp -f "$final" "$PRIMARY/kunyu-app-$STAMP.bundle" && \
  cp -f "$final.sha256" "$PRIMARY/kunyu-app-$STAMP.bundle.sha256"
  rc=$?
else
  echo "$(date -Is) ERROR primary volume $PRIMARY missing" >>"$LOG"
  rc=1
fi

# Retention: 30 days on data2, 14 days on root.
find "$PRIMARY" -maxdepth 1 -name 'kunyu-app-*.bundle' -mtime +30 -delete 2>/dev/null || true
find "$PRIMARY" -maxdepth 1 -name 'kunyu-app-*.bundle.sha256' -mtime +30 -delete 2>/dev/null || true
find "$SECONDARY" -maxdepth 1 -name 'kunyu-app-*.bundle' -mtime +14 -delete 2>/dev/null || true
find "$SECONDARY" -maxdepth 1 -name 'kunyu-app-*.bundle.sha256' -mtime +14 -delete 2>/dev/null || true

echo "$(date -Is) OK $final $(du -h "$final" | cut -f1) rc=$rc" >>"$LOG"
exit "$rc"
