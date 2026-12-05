# Optimization Gate — 20261205_multiagent_llm_qwen4

- Status: **PASS**
- Generated: 2026-12-05T05:27:48.093444+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261205_qwen4_full_clean` (version `620b943bae3077838766cba00d7197860caeac7d-audiohotfix-ttshotfix-improvements-prefetch`)
- Components: llm
- Reps: {'llm': 2}
- Targets: none
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/20261205_multiagent_llm_qwen4`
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
| llm | PASS | 11 PASS / 0 WARN / 0 FAIL / 0 SKIP |

## Checks

### LLM

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| TTFT p50 (s) (`llm.ttft_p50`) | 0.2690 | 0.3105 | PASS | baseline p50 * 1.15 |
| total p50 (s) (`llm.total_p50`) | 0.4735 | 0.6325 | PASS | baseline p50 * 1.15 |
| keywords[agenda] pass rate (`llm.keywords.agenda`) | 1.0000 | 1.0000 | PASS | keywords=['议程']; measured 2/2, baseline 2/2 |
| keywords[citation] pass rate (`llm.keywords.citation`) | 1.0000 | 1.0000 | PASS | keywords=['周三']; measured 2/2, baseline 2/2 |
| keywords[risk] pass rate (`llm.keywords.risk`) | 1.0000 | 1.0000 | PASS | keywords=['风险']; measured 2/2, baseline 2/2 |
| minutes JSON validity (`llm.json_validity`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes JSON schema validity (`llm.minutes_schema_validity`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes keyword recall (`llm.minutes_keywords`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes structured owner (`llm.minutes_owner`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes structured due (`llm.minutes_due`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes finish_reason length (`llm.finish_reason`) | 0 | 0 | PASS | finish_reasons=['stop', 'stop']; production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/20261205_multiagent_llm_qwen4.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/20261205_multiagent_llm_qwen4.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/20261205_multiagent_llm_qwen4`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
