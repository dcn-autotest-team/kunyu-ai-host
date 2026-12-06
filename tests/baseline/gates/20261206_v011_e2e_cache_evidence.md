# E2E cache evidence — v0.1.1 (2026-12-06)

| Run | Cache hits | Cache misses | final→audio p50 | opening | Gate |
|---|---:|---:|---:|---:|---|
| E2E-A v0.1.1 | 9 | 0 | 0.244s | 0.212s | `20261206_v011_e2e_a.GATE.md` PASS |
| E2E-B v0.1.1 | 8 | 1 | 0.256s | 0.212s | `20261206_v011_e2e_b_final2.GATE.md` PASS |

E2E-B cacheB4 removed all answer clips containing `联调验收` (7 variants); the scenario then produced a 23-char live answer (`cache miss kind=answer chars=23 -> live TTS`) while the other 8 lines hit. Source logs: `20261206_v011_e2e_a.cache.txt`, `20261206_v011_e2e_b.cache.txt`.
