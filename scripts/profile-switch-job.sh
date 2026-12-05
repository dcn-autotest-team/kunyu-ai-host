#!/usr/bin/env bash
# 由 systemd-run 拉起的一次性 job：延迟 5s 再切换，让网页 POST 先返回。
# 结果写回 data/profile_switch_job.json，供 /api/admin/profiles/switch/status 读取。
set -u

TARGET="${1:-}"
JOB="${2:-}"
ROOT="${KUNYU_ROOT:-/root/kunyu-app}"
[ -n "$TARGET" ] && [ -n "$JOB" ] || exit 2

sleep 5
LOG=$(mktemp)
rc=0
"$ROOT/scripts/switch-profile.sh" "$TARGET" >"$LOG" 2>&1 || rc=$?

python3 - "$JOB" "$TARGET" "$rc" "$LOG" <<'PY'
import json, os, sys, time
job, target, rc, log = sys.argv[1:5]
try:
    data = json.load(open(job))
except Exception:
    data = {}
try:
    tail = open(log, encoding="utf-8", errors="replace").read()[-12000:]
except Exception:
    tail = ""
data.update({
    "status": "success" if int(rc) == 0 else "failed",
    "target": target,
    "rc": int(rc),
    "finished_at": time.time(),
    "log_tail": tail,
})
tmp = job + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(data, fh, ensure_ascii=False, indent=1)
os.replace(tmp, job)
PY

rm -f "$LOG"
exit "$rc"
