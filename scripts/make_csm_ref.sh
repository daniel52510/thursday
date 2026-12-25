#!/usr/bin/env bash
# Her reference clip for the CSM voice (voice_csm.py): one line in her own voice from the voice server (cara), with
# the transcript voice_csm.REF_TEXT expects. Re-run after her voice server's voice changes, then restart the CSM voice.
set -euo pipefail
OUT="$HOME/thursday-csm/ref/cara-ref.wav"
mkdir -p "$(dirname "$OUT")"
curl -sf -X POST http://127.0.0.1:9001/speak/file -H 'Content-Type: application/json' \
  -d '{"voice": "cara", "text": "Okay, so here'"'"'s the thing. I'"'"'ve been thinking about it all day, and honestly? I think you were right. It'"'"'s a little annoying, but I'"'"'ll admit it."}' \
  -o "$OUT"
echo "saved $OUT"
