#!/usr/bin/env bash
# Launch the 18802 MeloTTS fallback from this tracked source.
# The live host currently starts a copy at /root/longrun/tts_srv.py; deploy
# this directory there (or point TTS_SRV_DIR at it) before restarting.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="${TTS_VENV:-/root/asr-venv}"
exec "$VENV/bin/python" "$HERE/tts_srv.py"
