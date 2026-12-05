# E2E cache evidence — 2026-12-05

| Run | Cache hits | Cache misses | final→audio p50 | opening | Gate |
|---|---:|---:|---:|---:|---|
| E2E-A final | 9 | 0 | 0.211s | 0.210s | `20261205_v010_e2e_a_final.GATE.md` PASS |
| E2E-B final | 8 | 1 | 0.250s | 0.207s | `20261205_v010_e2e_b_final.GATE.md` PASS |

Source logs are `20261205_v010_e2e_a_final.cache.txt` and `20261205_v010_e2e_b_final.cache.txt` (grep `cache hit`/`cache miss`).

E2E-B's miss is `kind=answer chars=33 -> live TTS`; cacheB2 was a copy of the 33-clip f03 cache with the 34-char cached answer removed. The scenario's LLM answer for that turn was a 33-char variant not present as a clip, so it exercised the live TTS path as intended. E2E-B target was 3.2s and measured 0.250s p50.
