# Verified TTS audio received before trailing done is missing

Base main `1bc11b8c02766c7fdf819d5bf6b9e48ed146c558`; JS base/candidate `8bb86e6c6fd4a617cadf3d59f32e746cef96cb21` / `9e96b79af5edcd1c4ae100382c4567205bdb8a9e`. Two-file patch including index cache key. Independent of relay changes.

- Actual Chromium 390x844 with real homepage component, local HTTP/WS, synthetic PCM and Web Audio: 5/5 each baseline/candidate. Base/candidate logs accompany this note. 
- In a three-clause reply the second TTS clip delivered explicit `audio-end` and a correctly sized nonzero declared PCM duration, then omitted `done`. Base plays 28,800 samples, reports interruption, closes microphone. Candidate plays all three clauses (43,200 samples), returns to listening; exactly one preview request per second/third clause, no model retry or audio replay.
- Explicit `error`, partial audio missing `audio-end` and unknown audio duration still fail. Exact function tests also verified equivalent behavior with browser read rejection: treat it as a missing TTS trailer only after a verified complete clip.
- Normal 42-second reply still plays 672,000 samples each. Browser's single onset-to-first-Web-Audio-schedule reading: 133.9ms base / 104.9ms candidate; playback wall measured 42,270ms base / 42,281ms candidate. Those are local scheduling observations and do not establish venue latency or speed gain.
- Main reply protocol unchanged: do not infer completion from a preview's terminal marker. The user's 00:03 incident, Android Firefox over external access, real model/voice service and real external latency are not verified.
