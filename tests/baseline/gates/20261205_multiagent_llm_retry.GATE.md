# Optimization Gate — 20261205_multiagent_llm_retry

- Status: **FAIL**
- Generated: 2026-12-05T04:05:16.505741+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261204_full_clean` (version `620b943bae3077838766cba00d7197860caeac7d-audiohotfix-ttshotfix-improvements-prefetch`)
- Components: llm
- Reps: {'llm': 2}
- Targets: none
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/20261205_multiagent_llm_retry`
- Quality thresholds: `optimization/quality/thresholds.json` — PROPOSED — draft acceptance thresholds, NOT yet approved by the product owner. Derived on 2026-12-04 from existing artifacts (paired v_*/w_* MuseTalk-vs-Wav2Lip clips, production TTS bench, ASR 18800 baseline) and will be recalibrated once paired production-avatar candidates exist.

## External evidence

- quality_thresholds: `optimization/quality/thresholds.json`
- llm_minutes_baseline: `optimization/llm/results/prod_qwen35b.json`

## Warnings

- quality thresholds are PROPOSED (not product-approved); gate uses them as proposed acceptance limits
- voice_change thresholds are PROPOSED; the matcha_zh_baker old-voice similarity waiver is a product decision recorded in optimization/voice_ab/voice_ab_signoff.json

## Summary

| Component | Status | Checks |
|---|---|---|
| llm | FAIL | 9 PASS / 0 WARN / 2 FAIL / 0 SKIP |
| unit tests | PASS | 15 modules |

## Checks

### LLM

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| TTFT p50 (s) (`llm.ttft_p50`) | 0.2999 | 0.1911 | FAIL | baseline p50 * 1.15 |
| total p50 (s) (`llm.total_p50`) | 1.0576 | 0.5546 | FAIL | baseline p50 * 1.15 |
| keywords[agenda] pass rate (`llm.keywords.agenda`) | 1.0000 | 1.0000 | PASS | keywords=['议程']; measured 2/2, baseline 2/2 |
| keywords[citation] pass rate (`llm.keywords.citation`) | 1.0000 | 1.0000 | PASS | keywords=['周三']; measured 2/2, baseline 2/2 |
| keywords[risk] pass rate (`llm.keywords.risk`) | 1.0000 | 1.0000 | PASS | keywords=['风险']; measured 2/2, baseline 2/2 |
| minutes JSON validity (`llm.json_validity`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes JSON schema validity (`llm.minutes_schema_validity`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes keyword recall (`llm.minutes_keywords`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes structured owner (`llm.minutes_owner`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes structured due (`llm.minutes_due`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes finish_reason length (`llm.finish_reason`) | 0 | 0 | PASS | finish_reasons=['stop', 'stop']; production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |

## Unit tests

Command: `/root/kunyu-app/venv/bin/python -m unittest tests.test_brain_rules tests.test_tts_markdown_clean tests.test_tts_first_piece tests.test_tts_gap tests.test_omnitts_buffer tests.test_close_meeting_order tests.test_turn_detector tests.test_minutes_engine tests.test_brain_kb_wiring tests.test_meeting_id_isolation tests.test_host_agenda tests.test_brain_floor_integration tests.test_voice_failover tests.test_caption_static tests.optimization.test_optimization_gate`

| Module | Status | Ran | Skipped | Time (s) | Note |
|---|---|---|---|---|---|
| tests.test_brain_rules | PASS | 14 | 0 | 1.23 |  |
| tests.test_tts_markdown_clean | PASS | 6 | 0 | 0.06 |  |
| tests.test_tts_first_piece | PASS | 5 | 0 | 2.34 |  |
| tests.test_tts_gap | PASS | 7 | 0 | 3.26 |  |
| tests.test_omnitts_buffer | PASS | 13 | 0 | 5.46 |  |
| tests.test_close_meeting_order | PASS | 5 | 0 | 4.58 |  |
| tests.test_turn_detector | PASS | 5 | 1 | 0.19 |  |
| tests.test_minutes_engine | PASS | 17 | 0 | 1.13 |  |
| tests.test_brain_kb_wiring | PASS | 5 | 0 | 0.68 |  |
| tests.test_meeting_id_isolation | PASS | 11 | 0 | 1.07 |  |
| tests.test_host_agenda | PASS | 5 | 0 | 0.72 |  |
| tests.test_brain_floor_integration | PASS | 16 | 0 | 1.01 |  |
| tests.test_voice_failover | PASS | 10 | 0 | 1.07 |  |
| tests.test_caption_static | PASS | 10 | 0 | 0.05 |  |
| tests.optimization.test_optimization_gate | PASS | 27 | 0 | 0.24 |  |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Failures

- `llm.ttft_p50`: measured 0.2999 vs <= 0.19112999999999997 (baseline p50 * 1.15)
- `llm.total_p50`: measured 1.0576 vs <= 0.5546449999999999 (baseline p50 * 1.15)

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/20261205_multiagent_llm_retry.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/20261205_multiagent_llm_retry.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/20261205_multiagent_llm_retry`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
