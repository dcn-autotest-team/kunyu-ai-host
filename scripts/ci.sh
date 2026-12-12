#!/usr/bin/env bash
# 分层 CI 入口（150 与 GitHub Actions 共用同一份清单）。
#
# 用法：
#   bash scripts/ci.sh static    # 免服务：compileall + 静态规则门 + 静态契约 + node 套件（默认）
#   bash scripts/ci.sh gates     # 只跑 §8 五道门（dry-run/unit-only/components/E2E-A/E2E-B）
#   bash scripts/ci.sh fast      # 150：static + dry-run 门 + unit-only 门 + 文档引用门
#   bash scripts/ci.sh full      # 150：fast + 五道门（需空闲环境，别和会议/别的门禁并行）
#
# 环境变量：
#   PYTHON             解释器（默认优先 venv/bin/python，其次 python3）
#   KUNYU_CI_BASELINE  基线目录（默认 tests/baseline/20261208_t16_30fps，AGENTS §8 唯一基线）
#
# 退出码：0 全绿；1 有失败。每段都打印 PASS/FAIL，失败不会中断后续段（便于一次看全）。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ -n "${PYTHON:-}" ]; then PY="$PYTHON"
elif [ -x "$ROOT/venv/bin/python" ]; then PY="$ROOT/venv/bin/python"
else PY=python3; fi
BASELINE="${KUNYU_CI_BASELINE:-tests/baseline/20261208_t16_30fps}"
LANE="${1:-static}"

FAILED=()
START_TS=$(date +%s)
elapsed() { echo "$(( $(date +%s) - START_TS ))s"; }
note() { printf '\n\033[1m== %s（累计 %s）\033[0m\n' "$*" "$(elapsed)"; }
record() { if [ "$1" -eq 0 ]; then echo "PASS  $2（累计 $(elapsed)）"; else echo "FAIL  $2（累计 $(elapsed)）"; FAILED+=("$2"); fi; }

run_static() {
  note "compileall"
  "$PY" -m compileall -q app.py config.py registry.py llm.py server host tts avatars utils scripts tests
  record $? "compileall"

  note "静态规则门（AGENTS.md 可代码化规则）"
  "$PY" scripts/rules_gate.py
  record $? "rules_gate"

  note "静态契约单测（免服务）"
  mapfile -t MODS < <(grep -v '^#' scripts/ci_static_modules.txt | grep -v '^$')
  if [ "${#MODS[@]}" -gt 0 ]; then
    "$PY" -m unittest "${MODS[@]}"
    record $? "static modules (${#MODS[@]})"
  fi

  note "node 套件"
  if command -v node >/dev/null 2>&1; then
    mapfile -t SUITES < <(grep -v '^#' scripts/ci_node_suites.txt | grep -v '^$')
    for suite in "${SUITES[@]}"; do
      node --test "$suite" >/tmp/kunyu-ci-node.log 2>&1
      rc=$?
      if [ "$rc" -eq 0 ]; then
        echo "PASS  node $(basename "$suite")  $(grep -E 'pass |fail ' /tmp/kunyu-ci-node.log | tr '\n' ' ')"
      else
        echo "FAIL  node $(basename "$suite")"; sed -n '/failing tests:/,$p' /tmp/kunyu-ci-node.log | head -20
        FAILED+=("node $(basename "$suite")")
      fi
    done
  else
    echo "SKIP  node 套件（未安装 node）"
  fi
}

run_gate() {  # $1=标签 其余=optimization_gate 参数
  local label="$1"; shift
  note "$label"
  "$PY" scripts/optimization_gate.py "$@" --baseline "$BASELINE"
  record $? "$label"
}

run_text_gate() {  # $1=refs-only|full
  note "文档/引用门（$1）"
  if [ "$1" = refs-only ]; then
    "$PY" scripts/agent_text_gate.py --refs-only
  else
    "$PY" scripts/agent_text_gate.py
  fi
  record $? "agent_text_gate($1)"
}

run_gates() {
  run_gate "门禁 dry-run" --dry-run
  run_gate "门禁 unit-only" --unit-only
  run_gate "门禁 components(asr,tts,llm,render)" --components asr,tts,llm,render
  # E2E-A 与 E2E-B 同走隔离实例（e2e_b_gate.py）：直连生产 8010 没有
  # --pcm-timing，final_to_audio 采到 None；且会和舞台页面会话争用。
  # --mode hit 保持全缓存、不删 clip。
  note "门禁 E2E-A(隔离全缓存 0.5/0.5)"
  E2E_A_ID="E2E-A-$(date -u +%Y%m%d-%H%M%S)"
  "$PY" tests/tools/e2e_b_gate.py --mode hit --id "$E2E_A_ID" \
    --baseline "$BASELINE" --target-final-audio 0.5 --target-opening-audio 0.5
  rc=$?
  if [ -f "tests/baseline/gates/$E2E_A_ID.GATE.md" ]; then
    echo "GATE.md: tests/baseline/gates/$E2E_A_ID.GATE.md"
  fi
  record "$rc" "门禁 E2E-A(隔离全缓存 0.5/0.5)"
  note "门禁 E2E-B(缓存 miss 3.2/0.5)"
  "$PY" tests/tools/e2e_b_gate.py --baseline "$BASELINE" --mode miss
  record $? "门禁 E2E-B(缓存 miss)"
}

case "$LANE" in
  static) run_static ;;
  gates) run_gates ;;
  fast)
    run_static
    run_gate "门禁 dry-run" --dry-run
    run_gate "门禁 unit-only" --unit-only
    run_text_gate refs-only
    ;;
  full)
    run_static
    run_gates
    run_text_gate full
    # 全量单测按模块动态分片并行（默认 4 片；954s 串行 → 约 250s）。
    # 分片日志在 reports/shards/<i>.log；想串行复现用 KUNYU_CI_SHARDS=1。
    note "全量单测（分片并行，KUNYU_CI_SHARDS=${KUNYU_CI_SHARDS:-4}）"
    "$PY" scripts/run_full_shards.py --shards "${KUNYU_CI_SHARDS:-4}"
    record $? "全量单测(分片)"
    ;;
  full-serial)
    run_static
    run_gate "门禁 dry-run" --dry-run
    run_gate "门禁 unit-only" --unit-only
    note "全量单测（串行，对照用）"
    "$PY" -m unittest discover -s tests -t . -p 'test_*.py'
    record $? "全量单测(串行)"
    ;;
  *)
    echo "unknown lane: $LANE (static|gates|fast|full|full-serial)" >&2
    exit 2
    ;;
esac

note "结果"
echo "总耗时 $(elapsed)（lane=$LANE）"
if [ "${#FAILED[@]}" -gt 0 ]; then
  printf 'FAILED: %s\n' "${FAILED[@]}"
  exit 1
fi
echo "全部 PASS（lane=$LANE）"
