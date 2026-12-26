#!/bin/zsh
# THURSDAY DJ player: DJ mode's mix on the Mac Studio's own speakers (music output "mac").
# The core runs in Docker and can't reach the Mac's audio, so this native loop streams the mix
# (raw 48 kHz stereo s16le, /api/dj/mac-feed) into ffplay. It uses the music tap's token
# (~/.config/thursday/music_tap_token), passed as a header file so it never shows in `ps`.
# Nothing plays unless a DJ set is on with the output on the Mac. Run by launchd (com.thursday.djplayer).
TOKEN_FILE="$HOME/.config/thursday/music_tap_token"
CORE="${THURSDAY_CORE:-http://127.0.0.1:8000}"
while true; do
  if [[ -r "$TOKEN_FILE" ]]; then
    /usr/bin/curl -sfN -H @<(printf 'X-Music-Tap-Token: %s\n' "$(<"$TOKEN_FILE")") "$CORE/api/dj/mac-feed" \
      | /opt/homebrew/bin/ffplay -nodisp -loglevel error -fflags nobuffer -flags low_delay -probesize 32 \
          -analyzeduration 0 -f s16le -ar 48000 -ch_layout stereo -i -
  fi
  sleep 3
done
