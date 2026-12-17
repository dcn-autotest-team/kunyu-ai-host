# HOME-VOICE-IDLE-ONSET-20261217

- Baseline: `2d0838497f9ac74a5f50f5f9fbabf9f097606d47`, the current homepage voice behavior before this idle-only change. Do not substitute an older release or loosen existing rendering/speech gates.
- Scope: no microphone policy, ASR service configuration, home hotwords, tap interruption, playback branch or endpoint change. The usual 0.012 threshold is unchanged; require at least five speech-like 16 ms windows among the last eight before sending idle audio to ASR. The preroll remains bounded, now six 64 ms blocks; it compensates for waiting for evidence before opening ASR.
- Reproduce: `KUNYU_HOME_IDLE_BASELINE=/path/to/exact/baseline node --test tests/home_voice_idle_onset.test.cjs`. The real browser app frame handler is extracted from each version; the transport is a local PCM sink. Use the same samples, volume, phase and commands in both versions. This detects an ASR segment, not actual transcription quality.

| Check | Baseline | Candidate | Result |
|---|---:|---:|---|
| Pure silence, ASR segment sent | 0/1 | 0/1 | PASS |
| Constant offset, 85 Hz hum, 64 ms transient, 192 ms seeded broadband, ASR segment sent | 4/4 | 0/4 | PASS |
| 120 ms quiet harmonically shaped input across 16 worklet offsets | 16/16 | 16/16, PCM byte-identical | PASS |
| Seven bundled Mandarin demo recordings at four gains | 28/28 | 28/28, every original PCM sample retained in order | PASS |
| Finalization timing, all 44 genuine samples | Reference | +0 ms on every sample | PASS |
| Idle socket onset, same inputs | Reference | 0–128 ms later before first ASR packet; no endpoint change | PASS with documented tradeoff |

The idle-only buffered payload adds at most 128 ms of leading PCM in this matrix. This is not Android timing, ASR CER or a certificate of absence of false triggers from all room noise. Browser fixture, interruption, TTS continuity and W916/150 gates are tracked separately. Do not promote to production from this evidence alone.

| §8 release gate | Status |
|---|---|
| Dry-run | SKIP here (component checkout and release runner not exercised in this evidence) |
| Unit-only | SKIP full repo command; targeted Node regressions above pass |
| Components (ASR/TTS/LLM/render) | SKIP: no authorized isolated W916/150 |
| E2E-A, cached playback | SKIP: no authorized isolated W916/150 |
| E2E-B, isolated cache miss | SKIP: no authorized isolated W916/150 |
| Android Firefox on external network, real mic and speaker | SKIP: no physical device in isolated browser fixture |
