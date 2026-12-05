#!/usr/bin/env bash
# 用户测试期间的实时监控：抓新增的 5xx / Traceback / 异常，写到独立文件
# 用法：nohup bash /root/watch.sh &
set -uo pipefail

ERRLOG=/root/watch-errors.log
STATE=/root/watch-state
: > "$ERRLOG"

declare -A LASTS    # 记录每个日志文件已读到的字节位置

init_pos() {
  local f=$1
  if [ -f "$f" ]; then
    LASTS[$f]=$(stat -c%s "$f")
  else
    LASTS[$f]=0
  fi
}

FILES=(
  /root/host-svc/serve.log
  /root/asr-service/serve.log
  /root/llm-local-svc/serve.log
)

for f in "${FILES[@]}"; do init_pos "$f"; done

echo "[$(date +%T)] watcher started, baseline recorded" >> "$ERRLOG"

while true; do
  for f in "${FILES[@]}"; do
    [ -f "$f" ] || continue
    cur=$(stat -c%s "$f")
    last=${LASTS[$f]:-0}
    if [ "$cur" -gt "$last" ]; then
      # 取新增部分，抓关键行
      tail -c $(( cur - last )) "$f" 2>/dev/null \
        | grep -E "Traceback|Error|ERROR|Exception|500 Internal|NameError|IndexError|AttributeError|TypeError|KeyError|ValueError" \
        | while IFS= read -r line; do
            echo "[$(date +%T)] $(basename $(dirname "$f")) | $line" >> "$ERRLOG"
          done
      LASTS[$f]=$cur
    fi
  done

  # 服务存活检查（掉了立刻记）
  for p in 18080 18800 18900; do
    if ! ss -ltn 2>/dev/null | grep -q ":$p "; then
      echo "[$(date +%T)] ALERT port $p DOWN" >> "$ERRLOG"
    fi
  done

  sleep 10
done
