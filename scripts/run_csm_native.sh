#!/usr/bin/env bash
# Tara's voice on Sesame CSM-1B (voice_csm.py), natively for the Apple GPU (MLX), on 127.0.0.1:9002.
# The core uses it when .env has THURSDAY_TTS_PORT=9002 (back to the voice server: 9001).
# Needs her reference clip first: ~/thursday-csm/ref/cara-ref.wav (scripts/make_csm_ref.sh records it from her voice).
set -euo pipefail
cd "$(dirname "$0")/.."

VENV=.venv-csm
PYTHON="${PYTHON:-$(command -v python3.12 || command -v python3)}"
if [ ! -x "$VENV/bin/uvicorn" ]; then
  rm -rf "$VENV"
  "$PYTHON" -m venv "$VENV"
  "$VENV/bin/pip" install --upgrade pip
  "$VENV/bin/pip" install -r requirements-csm.txt
fi

# The model is downloaded once (first run, online); after that it runs offline, like the voice and STT servers.
if [ -d "$HOME/.cache/huggingface/hub/models--mlx-community--csm-1b/snapshots" ]; then
  export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
fi
exec "$VENV/bin/uvicorn" voice_csm:app --host 127.0.0.1 --port 9002 --timeout-graceful-shutdown 5
