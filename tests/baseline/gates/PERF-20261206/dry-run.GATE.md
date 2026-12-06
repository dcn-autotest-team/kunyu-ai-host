# Dry-run 原基线复核

命令 `venv/bin/python scripts/optimization_gate.py --dry-run --baseline tests/baseline/20261205_qwen4_f03 --output-dir tests/baseline/gates/PERF-20261206`

配置和自检 PASS，34 项通过，0 FAIL。该步校验导入、配置、基线结构与判定逻辑。实际性能见组件门禁。[原始控制台输出](dry-run-f03.log)
