# HOME-VOICE-PREFETCH-20261218 — review-only

Base `60242bddf1d7b77342c8f937208d4ed06c7b577b`; exact tested Python `06da231e` and JS `bdf7e087`. Homepage changes only the JS cache key. Both opt-ins default off: the isolated server needs `KUNYU_HOME_PREVIEW_PREFETCH=1` and the test tab needs `?voice_prefetch_test=1`. No production config change.

## Isolated evidence

- Chromium 11/11 using controlled model/TTS timing and actual browser Web Audio. A pre-ready exact next clause reduced the measured gap 434→0 ms; both played 27,200 samples and delivered the third clause once.
- When speculation had no response head, the normal request started without waiting for it (9/11 ms after the second clip in the A/B); measured gap 410→418 ms on that run, not a speed-up. On speculative 429, 410→410 ms. Disabled path made only the ordinary request.
- Partial main-stream failure preserved the already-played 16,000 samples without automatically replaying them. Explicit interruption and meeting takeover cancel pending prefetch. Python compile, Node JS syntax and patch apply check passed.

## Not a release sign-off

SKIP: the five production release gates and physical Android Firefox over the public network were not run. This draft must not be treated as a pass. Before activation, compare repeated short and long prompts on the same real model/TTS service at representative load (including a limited synth queue), browser and network. Measure first audible response P50/P95, unintended gaps over 1s, complete turns, request amplification and errors. Keep disabled if start latency, interruption, completion or synthesis load regress. No production change, merge or deployment is part of this review.
