#!/usr/bin/env bash
# 会议主持数字人 · 上线控制台
# 用法: hostctl.sh {status|check|rollback|stop-all|start|safe-on|safe-off|kill-llm}
set -uo pipefail

HOST_SVC=/root/host-svc
SAFE_FLAG=$HOST_SVC/SAFE_MODE

status_line() {
  if ss -ltn 2>/dev/null | grep -q ":$1 "; then printf "  %-12s :%s  UP\n" "$2" "$1"
  else printf "  %-12s :%s  DOWN\n" "$2" "$1"; fi
}

restart_host() {
  pkill -f "uvicorn app:app" 2>/dev/null; sleep 3
  cd $HOST_SVC
  nohup /root/asr-venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 18080 \
    --log-level warning > serve.log 2>&1 &
  sleep 12
}

case "${1:-status}" in
  status)
    echo "=== 服务 ==="
    status_line 18080 host-svc
    status_line 18800 asr
    status_line 18900 llm-local
    echo
    echo "=== 健康 ==="
    curl -s --max-time 5 http://127.0.0.1:18080/api/health || echo "  18080 无响应"
    echo
    echo "=== 代码版本 ==="
    md5sum $HOST_SVC/app.py
    echo "=== 备份 ==="
    ls -lt $HOST_SVC/app.py.bak.* 2>/dev/null | head -3
    ;;

  check)
    echo "=== 自动验收（机器能判定的部分）==="
    fail=0
    for p in 18080 18800 18900; do
      ss -ltn 2>/dev/null | grep -q ":$p " || { echo "  FAIL 端口 $p 未监听"; fail=1; }
    done
    h=$(curl -s --max-time 5 http://127.0.0.1:18080/api/health)
    [ -z "$h" ] && { echo "  FAIL 18080 health"; fail=1; } || echo "  OK   18080: $h"
    a=$(curl -s --max-time 5 http://127.0.0.1:18800/healthz)
    [ -z "$a" ] && { echo "  FAIL 18800 health"; fail=1; } || echo "  OK   18800: $a"
    l=$(curl -s --max-time 5 http://127.0.0.1:18900/healthz)
    [ -z "$l" ] && { echo "  FAIL 18900 health"; fail=1; } || echo "  OK   18900: $l"
    echo
    echo "=== 端到端 ==="
    /root/asr-venv/bin/python - <<'PY'
import json, time, urllib.request, sys
try:
    req=urllib.request.Request("http://127.0.0.1:18080/api/host",
        data=json.dumps({"user":"会议开始，三个议题各二十分钟","phase":"开场","context":""}).encode(),
        headers={"Content-Type":"application/json"})
    t0=time.perf_counter()
    with urllib.request.urlopen(req, timeout=60) as r: d=json.loads(r.read().decode())
    dt=round((time.perf_counter()-t0)*1000)
    ok = len(d.get("text","")) > 5 and dt < 3000
    print(f"  {'OK  ' if ok else 'FAIL'} {dt}ms via {d.get('llm_backend')} → {d.get('text','')[:52]}")
    sys.exit(0 if ok else 1)
except Exception as e:
    print(f"  FAIL {type(e).__name__} {str(e)[:80]}"); sys.exit(1)
PY
    [ $? -ne 0 ] && fail=1
    echo
    [ $fail -eq 0 ] && echo "=== 自动验收 PASS（人肉项：音质/画质/话术/会议室）===" || echo "=== 自动验收 FAIL ==="
    exit $fail
    ;;

  safe-on)
    touch $SAFE_FLAG
    echo "安全模式 ON：LLM 已旁路，只用固定话术（不会说出错话）"
    curl -s --max-time 5 http://127.0.0.1:18080/api/health; echo
    ;;

  safe-off)
    rm -f $SAFE_FLAG
    echo "安全模式 OFF：恢复真实 LLM"
    curl -s --max-time 5 http://127.0.0.1:18080/api/health; echo
    ;;

  rollback)
    echo "=== 回滚到上一版代码 ==="
    BAK=$(ls -t $HOST_SVC/app.py.bak.* 2>/dev/null | head -1)
    [ -z "$BAK" ] && { echo "ERROR 无备份"; exit 1; }
    echo "  用: $BAK"
    cp "$BAK" $HOST_SVC/app.py
    md5sum $HOST_SVC/app.py
    restart_host
    curl -s --max-time 6 http://127.0.0.1:18080/api/health; echo
    ;;

  kill-llm)
    # 最轻的回滚：只把 LLM 从推理模型换回非推理（不改文件，走安全模式兜底）
    echo "=== 切到安全模式作为兜底（最快止血）==="
    touch $SAFE_FLAG
    curl -s --max-time 5 http://127.0.0.1:18080/api/health; echo
    echo "  恢复：hostctl.sh safe-off"
    ;;

  stop-all)
    echo "=== 停全部（保留文件）==="
    pkill -f "uvicorn app:app" 2>/dev/null && echo "  stopped 18080"
    pkill -f "asr-service/server.py" 2>/dev/null && echo "  stopped 18800"
    pkill -f "llm-local-svc/server.py" 2>/dev/null && echo "  stopped 18900"
    sleep 2
    ss -ltn 2>/dev/null | grep -E ":18080|:18800|:18900" || echo "  全部已停"
    ;;

  start)
    cd /root/asr-service && nohup /root/asr-venv/bin/python server.py > serve.log 2>&1 &
    sleep 8
    source /usr/local/Ascend/ascend-toolkit/set_env.sh 2>/dev/null
    cd /root/llm-local-svc && nohup /root/asr-npu-venv/bin/python server.py > serve.log 2>&1 &
    sleep 25
    restart_host
    $0 status
    ;;

  *) echo "用法: $0 {status|check|rollback|stop-all|start|safe-on|safe-off|kill-llm}"; exit 1 ;;
esac
