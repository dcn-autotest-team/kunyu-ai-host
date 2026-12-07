# 18802 MeloTTS fallback (tracked source)

This directory adopts the previously runtime-only `/root/longrun/tts_srv.py`
into the repository. It is the CPU fallback behind `tts/kuntai.py`
(`KUNTAI_TTS_URL`, default `http://127.0.0.1:18802`), not the primary TTS at
8002.

## Validation

Both `/tts` and `/tts/wav` reject:

- blank text after punctuation normalization (HTTP 400, no silence WAV)
- non-finite or non-positive `speed` (HTTP 400)

Valid requests keep the existing 44.1 kHz `audio/wav` response.

## Run / deploy

```bash
# local launch (requires the host's sherpa-onnx MeloTTS environment)
TTS_HOST=127.0.0.1 TTS_PORT=18802 ./deploy/tts/melo/start.sh
```

The current 150 deployment starts a copy from `/root/longrun/tts_srv.py`.
Replace that copy with this tracked file (and its validation) using the normal
host-service change procedure before restarting; the repository file alone does
not retroactively change the running process.
