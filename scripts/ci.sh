#!/usr/bin/env bash
# 分层 CI 入口（150 与 GitHub Actions 共用同一份清单）。
#
# 用法：
#   bash scripts/ci.sh static    # 免服务：compileall + 静态规则门 + 静态契约 + node 套件（默认）
#   bash scripts/ci.sh gates     # 只跑 §8 五道门（dry-run/unit-only/components/E2E-A/E2E-B）
#   bash scripts/ci.sh fast      # 150：static + dry-run 门 + unit-only 门 + 文档引用门
#   bash scripts/ci.sh full      # 150：fast + 五道门 + 编导台实况预览门（需空闲环境）
#   bash scripts/ci.sh mirror    # 只跑编导台实况预览门（functional + perf，浏览器 fixture）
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

# 校验 optimization_gate 的 JSON 证据，而不是只看 producer 退出码：
# 缺/坏 JSON、错 run/schema、非 PASS、全 SKIP、无 PASS 证据、component 缺/SKIP、
# unit_tests 缺失（当未传 --skip-unit）或全 SKIP 都判失败。
gate_validate() {  # $1=expected run id  $2=json path  $3=components csv  $4=unit required(1/0)
  local expected_run="$1" json_path="$2" components="$3" unit_required="$4"
  "$PY" - "$expected_run" "$json_path" "$components" "$unit_required" <<'PY'
import json
import sys
from pathlib import Path

expected_run, json_arg, components_raw, unit_required = sys.argv[1:5]

def fail(msg):
    print(f"gate evidence check: FAIL ({msg})")
    raise SystemExit(1)

path = Path(json_arg)
if not path.is_file():
    fail(f"missing JSON {path}")
try:
    data = json.loads(path.read_text(encoding="utf-8"))
except Exception as exc:
    fail(f"invalid JSON {path}: {exc}")
if not isinstance(data, dict):
    fail("JSON root is not an object")
if data.get("schema") != "kunyu.optimization_gate.v1":
    fail(f"bad schema {data.get('schema')!r}")
if expected_run and data.get("run") != expected_run:
    fail(f"run mismatch: expected {expected_run!r}, got {data.get('run')!r}")
if data.get("status") != "PASS":
    fail(f"status={data.get('status')!r}")
failures = data.get("failures", [])
if not isinstance(failures, list):
    fail("bad failures field")
if failures:
    fail(f"failures={len(failures)}")
if data.get("unit_failures"):
    fail(f"unit_failures={data.get('unit_failures')!r}")
checks = data.get("checks", [])
if checks is None:
    checks = []
if not isinstance(checks, list):
    fail("bad checks field")
for c in checks:
    if not isinstance(c, dict):
        fail("bad check entry")
    if c.get("status") == "FAIL":
        fail(f"check FAIL: {c.get('id')}")
    if c.get("status") not in ("PASS", "WARN", "SKIP"):
        fail(f"bad check status: {c.get('status')!r}")

expected = [x.strip() for x in components_raw.split(",") if x.strip()]
cstatus = data.get("component_status", {})
if cstatus is None:
    cstatus = {}
if not isinstance(cstatus, dict):
    fail("bad component_status field")
components = data.get("components", []) or []
if not isinstance(components, list):
    fail("bad components field")
known = list(dict.fromkeys([str(x) for x in components] + expected))
for comp, st in cstatus.items():
    if st not in ("PASS", "WARN"):
        fail(f"component {comp} status={st!r}")
for comp in known:
    if comp not in cstatus:
        fail(f"component missing: {comp}")
    if cstatus.get(comp) not in ("PASS", "WARN"):
        fail(f"component {comp} status={cstatus.get(comp)!r}")
    subset = [c for c in checks if c.get("component") == comp]
    if not subset:
        fail(f"component {comp} has no checks")
    if not any(c.get("status") in ("PASS", "WARN") for c in subset):
        fail(f"component {comp} all skipped")

unit = data.get("unit_tests")
unit_ok = False
if unit is None:
    if unit_required == "1":
        fail("unit_tests missing")
else:
    if not isinstance(unit, dict):
        fail("bad unit_tests field")
    if unit.get("status") != "PASS":
        fail(f"unit_tests status={unit.get('status')!r}")
    rows = unit.get("tests")
    if not isinstance(rows, list) or not rows:
        fail("unit_tests has no rows")
    for r in rows:
        if not isinstance(r, dict):
            fail("bad unit_tests row")
        if r.get("status") == "FAIL":
            fail("unit test row FAIL")
        if r.get("status") not in ("PASS", "SKIP"):
            fail(f"bad unit test row status {r.get('status')!r}")
    if not any(r.get("status") == "PASS" for r in rows):
        fail("all unit tests skipped")
    unit_ok = True

if not any(c.get("status") == "PASS" for c in checks) and not unit_ok:
    fail("no PASS evidence (empty or all skipped)")
print(f"gate evidence check: PASS (run={data.get('run')} checks={len(checks)} "
      f"unit={(unit or {}).get('status') if isinstance(unit, dict) else 'n/a'})")
PY
}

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
  local ts="CI-$(date -u +%Y%m%d-%H%M%S)-$RANDOM"
  local log; log="$(mktemp)"
  "$PY" scripts/optimization_gate.py "$@" --baseline "$BASELINE" --timestamp "$ts" 2>&1 | tee "$log"
  local rc=${PIPESTATUS[0]}
  local verdict=0
  if [ "$rc" -ne 0 ]; then
    echo "gate evidence check: FAIL (producer exit=$rc)"
    verdict=1
  else
    local is_dry=0 components="" unit_required=1
    local prev="" arg
    for arg in "$@"; do
      case "$arg" in
        --dry-run) is_dry=1 ;;
        --unit-only) components="" ;;
        --components) : ;;
        --skip-unit) unit_required=0 ;;
        *) if [ "$prev" = "--components" ]; then components="$arg"; fi ;;
      esac
      prev="$arg"
    done
    if [ "$is_dry" -eq 1 ]; then
      if grep -q 'DRY RUN: FAILED' "$log" || ! grep -q 'DRY RUN: OK' "$log"; then
        echo "gate evidence check: FAIL (dry-run missing explicit DRY RUN: OK)"
        verdict=1
      else
        echo "gate evidence check: PASS (dry-run explicit OK)"
      fi
    else
      local json_path
      json_path="$(sed -n 's/^\[gate\] json: //p' "$log" | tail -n 1)"
      if [ -z "$json_path" ]; then
        json_path="$ROOT/tests/baseline/gates/$ts.json"
      fi
      if ! gate_validate "$ts" "$json_path" "$components" "$unit_required"; then
        verdict=1
      fi
    fi
  fi
  rm -f "$log"
  record "$verdict" "$label"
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

run_console_mirror_gate() {  # 参数直接传给 scripts/console_mirror_gate.py
  note "编导台实况预览门（$*）"
  local ts="MIRROR-$(date -u +%Y%m%d-%H%M%S)"
  "$PY" scripts/console_mirror_gate.py "$@" --id "$ts"
  record $? "编导台实况预览门($*，$ts)"
}

run_gates() {
  run_gate "门禁 dry-run" --dry-run
  run_gate "门禁 unit-only" --unit-only
  # unit-only 已跑过同一批 46 个单测模块；components 用 --skip-unit 避免重复，省约 66s（gate_validate 仍校验四个组件证据）。
  run_gate "门禁 components(asr,tts,llm,render)" --components asr,tts,llm,render --skip-unit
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
  if [ "$rc" -eq 0 ]; then
    if ! gate_validate "$E2E_A_ID" "tests/baseline/gates/$E2E_A_ID.json" "e2e" "0"; then
      rc=1
    fi
  fi
  record "$rc" "门禁 E2E-A(隔离全缓存 0.5/0.5)"
  note "门禁 E2E-B(缓存 miss 3.2/0.5)"
  E2E_B_ID="E2E-B-$(date -u +%Y%m%d-%H%M%S)"
  "$PY" tests/tools/e2e_b_gate.py --baseline "$BASELINE" --mode miss --id "$E2E_B_ID"
  rc=$?
  if [ -f "tests/baseline/gates/$E2E_B_ID.GATE.md" ]; then
    echo "GATE.md: tests/baseline/gates/$E2E_B_ID.GATE.md"
  fi
  if [ "$rc" -eq 0 ]; then
    if ! gate_validate "$E2E_B_ID" "tests/baseline/gates/$E2E_B_ID.json" "e2e" "0"; then
      rc=1
    fi
  fi
  record "$rc" "门禁 E2E-B(缓存 miss)"
}

case "$LANE" in
  static) run_static ;;
  gates) run_gates ;;
  fast)
    run_static
    run_gate "门禁 dry-run" --dry-run
    run_gate "门禁 unit-only" --unit-only
    run_text_gate refs-only
    run_console_mirror_gate --functional-only
    ;;
  full)
    run_static
    run_gates
    run_text_gate full
    run_console_mirror_gate --functional-only --perf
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
  mirror)
    run_console_mirror_gate --functional-only --perf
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
