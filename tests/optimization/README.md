# Kunyu Optimization Gate

`scripts/optimization_gate.py` is the regression gate every Kunyu host
optimization (config tuning, pipeline change, TTS/ASR/LLM/render model swap)
must pass. It measures the same workloads as the committed
`tests/baseline/20261204_full_clean` baseline and fails on any regression
beyond the thresholds below.

The gate only calls existing benchmark helpers in `scripts/bench_baseline.py`,
the live model HTTP endpoints, the committed quality/LLM evidence, and the
curated unit tests. It never modifies `config.yaml`, services, app code, or the
baseline.

## Quick start

```bash
cd /root/kunyu-app

# 1) Static validation only: imports, config, baseline JSONs, external
#    evidence, plan, threshold-engine self-check. No model traffic.
venv/bin/python scripts/optimization_gate.py --dry-run

# 2) Default component gate + curated unit tests (ASR/TTS/LLM/render).
#    Run only when the stack is idle; do not run during another agent's
#    benchmark.
venv/bin/python scripts/optimization_gate.py

# 3) Full gate including the exclusive E2E meeting run (about 3.5-4 min).
venv/bin/python scripts/optimization_gate.py --e2e

# 4) Optimization target override: require E2E final->audio p50 <= 3.0 s
venv/bin/python scripts/optimization_gate.py --e2e --target-final-audio 3.0

# 5) Faster checks while iterating
venv/bin/python scripts/optimization_gate.py --components asr,tts,llm,render --skip-unit
venv/bin/python scripts/optimization_gate.py --unit-only

# 6) Voice-change A/B mode (strict matcha_zh_baker checks; signoff required)
venv/bin/python scripts/optimization_gate.py --dry-run --tts-profile matcha_zh_baker
venv/bin/python scripts/optimization_gate.py --tts-profile matcha_zh_baker --skip-unit
venv/bin/python scripts/optimization_gate.py --voice-change --e2e
```

`--voice-change` is a shorthand for `--tts-profile matcha_zh_baker`. Selecting
`matcha_zh_baker` always enables the voice-change checks; `--voice-change` with
`--tts-profile prod_qwen` is rejected. A voice-change run without the `tts`
component is rejected (no signoff bypass via `--components`). The gate never
creates the signoff file itself.

`--dry-run` is the only mode that is safe while production benchmarking is in
progress. It performs no network calls and writes no gate files.

## Outputs

| Path | Contents |
|---|---|
| `tests/baseline/gates/<timestamp>.json` | Full gate result: checks, statuses, warnings, thresholds, raw per-component `measurements`, and the `external_evidence` / `quality_thresholds` actually used. |
| `tests/baseline/gates/<timestamp>.GATE.md` | Human report with tables per component and unit-test results. |
| `tests/baseline/gates/GATE.md` | Copy of the latest full-gate report (`--unit-only` does not overwrite it). |
| `meeting_host/gates/<timestamp>/` | Media/artifacts for this run (`tts/*.wav`, `e2e/result.json`, `e2e/server_log.txt`, `e2e/run.log`). Not synced by `sync-150.sh`. |

Exit codes:

- `0`: all checks `PASS`, `WARN` or `SKIP`; warnings are allowed.
- `1`: at least one benchmark check or curated unit test `FAIL`.
- `2`: dry-run/config/baseline/CLI validation failed.

## External evidence loaded automatically

The gate reads, but does not modify, these workstream deliverables:

| File | Used for |
|---|---|
| `optimization/quality/thresholds.json` | Proposed video/TTS/ASR acceptance limits and the `voice_change` PROPOSED section; status is reported as `PROPOSED`. |
| `optimization/voice_ab/voice_ab_signoff.json` | Product signoff that alone waives old-voice similarity for `matcha_zh_baker`; re-hashed on every voice-change run. |
| `optimization/voice_ab/LISTEN.md` | Blind listening record required alongside the signoff (human evidence, not auto-validated). |
| `optimization/quality/results/tts_bench_prod.json` | TTS round-trip semantic CER baseline `0.002998` → gate baseline `0.003`. |
| `optimization/llm/results/prod_qwen35b.json` | 39/39 production `minutes_json` baseline: JSON/schema valid, `finish_reason=stop`, keyword/owner/due 100%. |
| `optimization/quality/results/video_paired_*.json` | Paired video PSNR/SSIM calibration corpus (lena/obama/biden). |

All source paths and extracted values are recorded in the gate JSON and
GATE.md. If a source is missing, the gate warns and falls back to the
definitional threshold; it does not silently pass.

## Thresholds

Baseline is `tests/baseline/20261204_full_clean`. All comparisons use p50/p90,
never a best single run. Quality values marked PROPOSED come from
`thresholds.json` and are not yet product-approved.

### ASR (reps=2, 14 segments)

| Check | Threshold |
|---|---|
| Latency p50 | `<= baseline p50 * 1.15` (0.0880 s) |
| CER (strict) | `<= baseline CER + 0.01` (0.0468) |
| CER (semantic) | `<= baseline semantic CER (0.0) + 1 pp` (0.01) |
| Per-segment semantic CER | `<= 0.05` |
| Segments | `14/14` represented, zero errored reps |

### TTS (reps=3, 5 fixed host lines)

| Check | Threshold |
|---|---|
| First audio p50 | `<= baseline p50 * 1.10` (1.1498 s) |
| Prebuffer ready p50 | `<= baseline p50 * 1.10` (4.7187 s at 2.5 s prebuffer) |
| Supply ratio p50 | `>= min(0.80, baseline p50 * 0.95)` (0.80) |
| Max chunk gap p90 | `<= baseline p90 * 1.20` (2.7050 s) |
| Round-trip semantic ASR CER | `<= 0.003 + 0.01 = 0.013`; transcribes saved `tts/answer.wav` |
| Audio duration (soft) | green `<=5%`, `WARN` `<=15%`, `FAIL` `>15%` vs baseline p50. `thresholds.json` `duration_delta_pct_max=0.15` (15%, PROPOSED); rationale: same-text c1 3-rep CV is 13-16% (s02 15.5%, s01 14.1%, s05 13.4%) |

### Voice-change A/B (`--tts-profile matcha_zh_baker` / `--voice-change`)

This mode compares the candidate voice (`matcha_zh_baker`) against the
`prod_qwen` production baseline. It is deliberately strict on intelligibility
and pacing, and honest about the one waived check.

| Check (voice-change only) | Limit | Kind |
|---|---|---|
| `tts.voice_ab_signoff` | valid `optimization/voice_ab/voice_ab_signoff.json` with matching A/B WAV sha256s | hard FAIL if missing/invalid |
| `tts.old_voice_similarity` | waived for `matcha_zh_baker` only | `SKIP` with `WAIVED` detail; only valid with signoff |
| `tts.voice_ab_thresholds` | configured limits no looser than in-code ceilings | hard FAIL |
| `tts.vc_semantic_cer` | semantic CER `<= 0.013` | hard FAIL |
| `tts.vc_duration` | worst label duration delta `<= 15%` | hard FAIL (generic `tts.duration` stays 5%/15% WARN) |
| `tts.vc_supply_ratio` | p50 `>= 1.5` audio s / wall s | hard FAIL |
| `tts.vc_ttfb` | first-audio p50 `<= 0.5 s` | hard FAIL |
| `tts.vc_max_gap_p90` | `<= baseline p90 * 1.0` | hard FAIL |
| `tts.vc_clipping` | max clipping ratio `<= 0.005` on `tts/*.wav` or `per_call.clipping_ratio` | hard FAIL |
| `tts.vc_speaker_consistency` | min cross-sample embedding consistency `>= 0.8` | PASS/FAIL when embeddings exist, explicit `SKIP` otherwise |

`thresholds.json` has a `voice_change` section marked **PROPOSED**. The gate
also hard-caps every value in code (`VOICE_CHANGE_CEILINGS`): editing
`thresholds.json` to a looser value (or `null`) fails `tts.voice_ab_thresholds`
and the metric checks still use the ceiling. Missing metrics in this mode
FAIL; they are never silently skipped, except speaker consistency when no
embeddings were supplied.

#### Signoff contract (product decision, human-created)

Old-voice speaker similarity is waived **only** for `matcha_zh_baker` and
**only** when this file exists and validates. Do not let an agent or script
create it as a shortcut.

`optimization/voice_ab/voice_ab_signoff.json`:

```json
{
  "approved_by": "name/role of the product owner",
  "approved_at": "2026-12-04T12:00:00+08:00",
  "baseline": {
    "profile": "prod_qwen",
    "audio": "optimization/voice_ab/ab/prod_qwen.wav"
  },
  "candidate": {
    "profile": "matcha_zh_baker",
    "audio": "optimization/voice_ab/ab/matcha_zh_baker.wav"
  },
  "audio_hashes": {
    "optimization/voice_ab/ab/prod_qwen.wav": "<sha256 hex>",
    "optimization/voice_ab/ab/matcha_zh_baker.wav": "<sha256 hex>"
  },
  "notes": "What was listened to, blind or not, and why the new voice is accepted."
}
```

Validation rules (all enforced by `validate_voice_ab_signoff`):

- `approved_by`, `approved_at` (ISO-8601), `notes` non-empty; `baseline`,
  `candidate`, `audio_hashes` present.
- `baseline.profile` must be `prod_qwen`; `candidate.profile` must equal the
  profile under test (`matcha_zh_baker`).
- Both WAV paths must exist and hash to the recorded sha256. A mismatch,
  missing file, identical baseline/candidate audio, or malformed hash fails.
- `audio_hashes` may key by the WAV path as written, the resolved path, or the
  role (`baseline`/`candidate` -> sha256, or role -> `{path, sha256}`).
- The signoff is re-hashed on every voice-change run; swapping the WAVs after
  approval invalidates it.

#### A/B workflow

1. **Blind listen and record** — listen to both WAVs without seeing labels,
   write `optimization/voice_ab/LISTEN.md` with the listening order, clip ids,
   intelligibility notes, prosody/pacing notes, and any defect (clipping,
   mispronunciation, timbre drift). This file is evidence; it is not machine
   validated.
2. **Run the strict gate** — `--dry-run --tts-profile matcha_zh_baker` first
   (validates signoff and thresholds without traffic), then the live
   `--tts-profile matcha_zh_baker --skip-unit` TTS run, then the exclusive
   `--voice-change --e2e` run. The E2E run must show all four host actions,
   transcript/frames, no ERROR, and `final_to_audio` within baseline+10%.
3. **Attach evidence** — the gate JSON (`tts_profile`, `voice_change`,
   `checks`, `measurements`), `LISTEN.md`, the signoff with verified hashes,
   and the E2E result. A signoff without LISTEN.md or without the live/E2E
   gate JSON is incomplete.
4. **Do not edit the signoff to make a run pass.** If the candidate fails a
   hard check, the voice change is not ready; fix the candidate or renegotiate
   the product decision in a new signoff after a new A/B.

### LLM (reps=2, agenda/citation/risk + production minutes)

| Check | Threshold |
|---|---|
| TTFT p50 | `<= baseline p50 * 1.15` (0.1911 s) |
| Total p50 | `<= baseline p50 * 1.15` (0.5546 s) |
| Free-form keywords | per-label pass rate no worse than baseline (agenda/议程, citation/周三, risk/风险) |
| Minutes JSON validity | `>= 1.0` |
| Minutes schema validity | `>= 1.0` (strict schema + verbatim evidence) |
| Minutes keyword / owner / due | `>= 1.0` each |
| Minutes finish reason | no `finish_reason=length` |

The minutes probe now uses the production path:
`host/minutes/prompts.build_messages` plus
`optimization/llm/bench_llm.validate_minutes` / `minutes_cases`, with
`max_tokens=600`. Two cases (`minutes_a`, `minutes_b`) are exercised at reps=2.
The 0.6B candidate fails this baseline (0% schema), as documented in
`optimization/llm/REPORT.md`.

### Render (reps=3, 4 s answer audio)

| Check | Threshold |
|---|---|
| Latency p50 | `<= baseline p50 * 1.10` (1.8680 s) |
| FPS | every rep `>= 24` |
| FPS tolerance | every rep within `±0.01` of baseline 25 fps |
| Frame count | exact `round(input_audio_s * fps)` per rep |
| Video duration | within `±0.1 s` of input audio (`thresholds.json`) |
| Paired video quality evidence | 3/3 `video_paired_*` files pass; full PSNR `>=28 dB`, full SSIM `>=0.95`, face PSNR `>=25 dB`, face SSIM `>=0.92`, mouth SSIM `>=0.85`; paired frame counts exact |

The render benchmark has no same-audio reference MP4, so PSNR/SSIM are checked
against the committed paired calibration corpus, not a new candidate. A render
model change must add a new `video_paired_*.json` produced by
`optimization/quality/eval_quality.py`.

### E2E (1 run, real WebRTC, exclusive)

| Check | Threshold |
|---|---|
| WAV frames | full `1665/1665` (`ceil(wav_s * 10)` from the baseline WAV) |
| WAV feeder | `server_log.txt` contains `WAV feeder completed ... (1665 frames)` with frames `>=` expected |
| Feed | HTTP 200 |
| Transcript | `>= 13` |
| Host actions | includes `opening`, `answer`, `advance`, `closing` |
| ASR CER | `<= baseline + 0.01` (0.0468) |
| `final_to_audio` p50 | `<= baseline p50 * 1.10` (5.8454 s), or the absolute `--target-final-audio` value |
| Server log | zero `ERROR`; zero `runner stopped` before WAV completion. A stop after `WAV feeder completed` is accepted. |
| `Rejecting offer` | warning only, not a failure (single-session gate) |

Target overrides (`--target-final-audio`, `--target-opening-audio`,
`--target-tts-first-audio`, `--target-tts-prebuffer`,
`--target-render-latency`, `--target-asr-latency`, or generic
`--target key=value`) replace the baseline-derived threshold for that metric.
They do not relax other checks. Set targets only as *required optimization
goals*; a target that the baseline itself cannot meet is expected to fail until
the optimization lands.

## Curated unit tests

The gate runs these modules as separate `venv/bin/python -m unittest` processes
and reports each module's status separately from benchmark checks:

```
tests.test_brain_rules            tests.test_tts_markdown_clean
tests.test_tts_first_piece        tests.test_tts_gap
tests.test_omnitts_buffer         tests.test_close_meeting_order
tests.test_turn_detector          tests.test_minutes_engine
tests.test_brain_kb_wiring        tests.test_meeting_id_isolation
tests.test_host_agenda            tests.test_brain_floor_integration
tests.test_voice_failover         tests.test_caption_static
tests.optimization.test_optimization_gate
```

Use `--unit-tests module1,module2` to override. A module that fails to import
because a dependency/service is missing is reported `SKIP`, not `FAIL`.
Assertion failures are reported `FAIL` and make the gate exit nonzero.

Known gaps (excluded deliberately, checked 2026-12-04):

| Module | Why excluded |
|---|---|
| `tests.test_host_resilience` | One error: stale stub `fail_after_open(*args)` lacks the `capture` kwarg that `HostRunner._start_input` now passes. |
| `tests.test_rtc_lifecycle` | Six errors in this venv: aioice/aiortc teardown raises `AttributeError: 'NoneType' object has no attribute 'call_exception_handler'`. The task text called it `test_rtf_lifecycle`; the real module is `test_rtc_lifecycle`. |
| `tests.test_tts_edge_loop` | Import failure: optional `edge_tts` package is not installed. |
| `tests.test_audio_capture` | Requires a soundcard microphone/speaker; the 150 host is headless. |

## Evidence required for a model/config change

A change is not accepted on a single "fastest sentence" claim. Attach all of:

1. **Component JSON** — the gate JSON's `measurements` section (or equivalent
   per-component JSON from `scripts/bench_baseline.py <components> --run
   <name>`) for the changed component, produced with the same fixed texts,
   reps, and p50/p90 methodology.
2. **Gate PASS** — `tests/baseline/gates/<timestamp>.json` with
   `"status": "PASS"` and `tests/baseline/gates/<timestamp>.GATE.md`, plus the
   curated unit-test result in the same JSON. The JSON must show the
   `external_evidence` sources and `quality_thresholds.status` used.
3. **E2E behavior** — the `--e2e` gate run shows 1665/1665 frames, a
   `WAV feeder completed` line with 1665 frames before any accepted runner
   stop, `transcript_count >= 13`, all four required host action kinds, ASR CER
   within tolerance, no `ERROR`, and `final_to_audio` p50 within baseline+10%
   or the declared target. A `Rejecting offer` entry is a warning; it
   invalidates the run only if frames are short or the runner stopped before
   WAV completion.
4. **Quality evidence** — for render/TTS/ASR model changes, attach the
   `optimization/quality/eval_quality.py` result (paired video PSNR/SSIM or
   TTS semantic CER/duration). The gate's static paired-video checks cover the
   committed calibration corpus only; a new renderer needs a new paired file.
5. If config structure changed, note the manual 150 `config.yaml` keys that
   must be added; `sync-150.sh` deliberately does not overwrite `config.yaml`.

For a model swap, also retain the old/new model identity, endpoint, and the
baseline plus new-model JSONs in the change record. Do not compare numbers
taken while another benchmark or meeting was running.

## Fail-closed audit changes (2026-12-04)

The following silent-pass paths were found and fixed; each has a regression
test in `tests/optimization/test_optimization_gate.py`:

- `--target KEY=inf/nan` used to be accepted; an infinite limit made every
  comparison pass. Targets must now be finite and `> 0`.
- A component with one `WARN` and other `PASS` checks reported `PASS`
  (component status). `WARN` now dominates `PASS`.
- `tts.duration` with no comparable labels, and LLM keyword labels or
  `finish_reason` absent from the measurement, were `SKIP`. They are now
  `FAIL` (missing evidence is not a free pass).
- Present-but-null thresholds crashed (`float(None)`) in render/video/ASR/TTS
  paths or fell back to a looser default. They now fail closed without
  crashing.
- A curated unit-test module that ran zero tests reported `PASS`; rc=0 with
  `Ran 0 tests` is now `FAIL`.
- Missing paired-video evidence was `SKIP`; it is now `FAIL` (the gate's
  contract says it refuses to pass when evidence is missing).
- `duration_delta_pct_max` parsing: values `<1` are fractions, `>=1` are
  percent, and the ambiguous `1` is read as **1%** (fail-closed), not 100%.
  The green `<=5%` band now shrinks with a stricter configured limit instead
  of masking it.

## Baseline caveats and known gaps

- **Quality thresholds are PROPOSED.** `thresholds.json` is not yet
  product-approved; the gate records a warning and uses the numbers as
  proposed acceptance limits.
- **Video PSNR/SSIM have no production-avatar paired reference.** The 150
  quality report has paired `v_*/w_*` calibration clips but no same-avatar,
  same-audio production pair. The gate checks the committed paired corpus;
  new render candidates require a fresh paired result. LPIPS is not installed.
- **TTS round-trip uses semantic CER**, not strict CER, to match the production
  quality report (`0.0030` mean). Strict CER remains in `measurements` for
  diagnosis.
- **TTS duration is advisory, not hard.** `duration_delta_pct_max=0.15` means
  15%; green is `<=5%`, 5-15% is `WARN`, and only `>15%` fails. The reason is
  the model's own same-text c1 3-rep variance: s02 1.20/1.60/1.76s (CV 15.5%),
  s01 0.96/0.96/1.28s (14.1%), s05 1.68/1.92/2.32s (13.4%). A +13.1% closing
  line is within that noise and is now WARN, not FAIL. TTS semantic CER and
  keyword checks stay hard.
- **LLM minutes baseline comes from the production workstream result**
  (`optimization/llm/results/prod_qwen35b.json`, 39 samples), not from the
  older `tests/baseline/llm.json`, which only covered free-form answers.
- **E2E frame count is not in `e2e.json`.** The gate reads
  `polls[].source_frames` from `e2e/result.json` and the
  `WAV feeder completed ... (N frames)` line from `e2e/server_log.txt`.
  `wav_completed` is false in the baseline bundle because the runner stops
  after the settle period; feeder completion is the accepted evidence.
- If `e2e/server_log.txt` is empty (log file not available), the `ERROR`,
  feeder, and runner-stop checks are reported `SKIP` with a warning instead of
  silently passing.
- Baseline numbers are only valid for the same fixed text set and an otherwise
  idle machine. The gate checks app idleness before render/E2E but does not
  serialize ASR/TTS/LLM traffic against other agents; run it when the stack is
  quiet.

## Adding checks or baselines

- Keep `scripts/bench_baseline.py` as the measurement source of truth; do not
  fork its text sets or statistics.
- Keep quality evidence in `optimization/quality/results/` and LLM minutes
  evidence in `optimization/llm/results/`; the gate consumes them directly.
- To use a newer benchmark baseline, pass `--baseline tests/baseline/<run>`
  after committing its `asr/tts/llm/render/e2e.json` and `env.json`.
- Adding a check means updating the evaluator, the README threshold table, and
  the evidence contract together. A check that cannot produce evidence must be
  `SKIP` with a reason, never an implicit pass.
