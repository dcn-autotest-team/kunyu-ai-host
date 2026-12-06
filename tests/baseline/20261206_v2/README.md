# 20261205_qwen4_f03 baseline

Derived from `tests/baseline/20261205_qwen4_full_clean/` on 2026-12-05.

- `tts.json` was replaced with a direct f03 measurement: `tests/baseline/gates/20261205_v010_components.json` → `measurements.tts` (5 labels × 3 reps, 8002, prebuffer 2.5).
- `asr.json`, `llm.json`, `render.json`, `e2e.json` are copied unchanged from the qwen4 baseline.
- `METHOD.md`/`summary.md` are inherited historical notes; their TTS section describes the old ref1 baseline. Current TTS voice is `zh_meet_f03`.
- Change record: `deploy/docs/BASELINE-CHANGE-VOICE-F03-20261205.md`.
- Re-run: `--baseline tests/baseline/20261205_qwen4_f03`; components PASS evidence `tests/baseline/gates/20261205_v010_components_f03.GATE.md`.
