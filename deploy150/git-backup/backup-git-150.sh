#!/usr/bin/env bash
# Daily git bundle backup for the 150 deployment repo.
# Writes to two volumes: /mnt/data2 (different disk) and /root (same disk).
set -Eeuo pipefail
umask 077

REPO=/root/kunyu-app
PRIMARY=/mnt/data2/kunyu-git-backup
SECONDARY=/root/kunyu-backups/git
LOG=$SECONDARY/backup.log
STAMP=$(date +%Y%m%d-%H%M%S)
LOCK=/tmp/kunyu-git-backup.lock

# Never create a missing mount point or mistake two directories on one
# filesystem for two backups. The operator provisions the other volume.
separate_volume() {
  [[ -d "$PRIMARY" && -d "$SECONDARY" ]] || return 1
  local first second
  first=$(stat -Lc %d "$PRIMARY") || return 1
  second=$(stat -Lc %d "$SECONDARY") || return 1
  [[ "$first" != "$second" ]]
}

# Compare a locally computed line, not paths read from an untrusted sidecar.
valid_copy() (
  cd "$1" || exit 1
  [[ -f "$2" && -s "$2" && ! -L "$2" && -f "$2.sha256" && ! -L "$2.sha256" ]] || exit 1
  sha256sum "$2" | cmp -s - "$2.sha256"
)

# Run independently of the writer so a stopped daily job can be noticed.
if [[ $# == 1 && $1 == --check ]]; then
  trap 'echo "ERROR backup missing, stale (>48h) or inconsistent" >&2' ERR
  separate_volume
  shopt -s nullglob
  copies=("$SECONDARY"/kunyu-app-????????-??????.bundle)
  (( ${#copies[@]} > 0 ))
  latest=${copies[-1]##*/}
  [[ "$latest" =~ ^kunyu-app-[0-9]{8}-[0-9]{6}\.bundle$ ]]
  valid_copy "$SECONDARY" "$latest"
  valid_copy "$PRIMARY" "$latest"
  cmp -s "$SECONDARY/$latest" "$PRIMARY/$latest"
  stamp=$(stat -c %Y "$SECONDARY/$latest")
  age=$(( $(date +%s) - stamp ))
  (( age >= 0 && age <= 172800 ))
  echo "OK bundle=$latest bytes=$(stat -c %s "$SECONDARY/$latest") age_s=$age"
  exit 0
fi
if (( $# != 0 )); then echo "usage: $0 [--check]" >&2; exit 2; fi

mkdir -p "$SECONDARY"
exec 9>"$LOCK"
if ! flock -n 9; then
  echo "$(date -Is) another backup is running; skip" >>"$LOG"
  exit 0
fi

name="kunyu-app-$STAMP.bundle"
final="$SECONDARY/$name"
trap 'echo "$(date -Is) ERROR bundle backup failed; retention skipped" >>"$LOG"' ERR
local_tmp=$(mktemp -d "$SECONDARY/.pending.XXXXXXXX")
mirror_tmp=
trap 'rm -f -- "$local_tmp/$name" "$local_tmp/$name.sha256"; rmdir "$local_tmp";
      if [[ -n "$mirror_tmp" ]]; then
        rm -f -- "$mirror_tmp/$name" "$mirror_tmp/$name.sha256"; rmdir "$mirror_tmp"
      fi' EXIT
git -C "$REPO" bundle create "$local_tmp/$name" --all >>"$LOG" 2>&1
if ! git -C "$REPO" bundle verify "$local_tmp/$name" >>"$LOG" 2>&1; then
  echo "$(date -Is) ERROR bundle verify failed" >>"$LOG"
  exit 1
fi
( cd "$local_tmp"; sha256sum "$name" >"$name.sha256" )
# Publish without replacing an existing generation, even on a same-second retry.
ln -T "$local_tmp/$name" "$final"
ln -T "$local_tmp/$name.sha256" "$final.sha256"
valid_copy "$SECONDARY" "$name"

if ! separate_volume; then
  echo "$(date -Is) ERROR primary volume missing or not independent; local copy kept" >>"$LOG"
  exit 1
fi
mirror_tmp=$(mktemp -d "$PRIMARY/.pending.XXXXXXXX")
cp "$final" "$final.sha256" "$mirror_tmp/"
valid_copy "$mirror_tmp" "$name"
ln -T "$mirror_tmp/$name" "$PRIMARY/$name"
ln -T "$mirror_tmp/$name.sha256" "$PRIMARY/$name.sha256"
valid_copy "$PRIMARY" "$name"

# Retention: 30 days on data2, 14 days on root.
find "$PRIMARY" -maxdepth 1 -name 'kunyu-app-*.bundle' -mtime +30 -delete 2>/dev/null || true
find "$PRIMARY" -maxdepth 1 -name 'kunyu-app-*.bundle.sha256' -mtime +30 -delete 2>/dev/null || true
find "$SECONDARY" -maxdepth 1 -name 'kunyu-app-*.bundle' -mtime +14 -delete 2>/dev/null || true
find "$SECONDARY" -maxdepth 1 -name 'kunyu-app-*.bundle.sha256' -mtime +14 -delete 2>/dev/null || true

echo "$(date -Is) OK $name bytes=$(stat -c %s "$final") rc=0" >>"$LOG"
