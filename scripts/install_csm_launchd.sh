#!/usr/bin/env bash
# Puts Tara's CSM voice (voice_csm.py, :9002) under launchd so it starts at login and restarts if it dies.
# launchd can't run anything inside ~/Documents (macOS privacy, TCC: the job exits 126), so the server and its venv
# are copied to ~/thursday-csm, next to her reference clip (scripts/make_csm_ref.sh). Re-run after changing
# voice_csm.py or requirements-csm.txt. Installs no packages: it copies the existing .venv-csm.
#
#   scripts/install_csm_launchd.sh
set -euo pipefail
cd "$(dirname "$0")/.."
DEST="$HOME/thursday-csm"
PLIST="$HOME/Library/LaunchAgents/com.thursday.csm.plist"
LOGS="$HOME/Library/Logs/thursday"
[ -x .venv-csm/bin/python ] || { echo "no .venv-csm here: run scripts/run_csm_native.sh once first" >&2; exit 1; }
[ -f "$DEST/ref/cara-ref.wav" ] || { echo "no reference clip: run scripts/make_csm_ref.sh first" >&2; exit 1; }

mkdir -p "$DEST" "$LOGS"
rsync -a --delete .venv-csm/ "$DEST/venv/"
cp voice_csm.py "$DEST/"
cat > "$DEST/run.sh" <<RUN
#!/usr/bin/env bash
# Written by scripts/install_csm_launchd.sh in the THURSDAY repo; re-run that instead of editing here.
cd "$DEST"
exec "$DEST/venv/bin/python" -m uvicorn voice_csm:app --host 127.0.0.1 --port \${CSM_PORT:-9002} --timeout-graceful-shutdown 5
RUN
chmod +x "$DEST/run.sh"
sed -e "s#__DEST__#$DEST#g" -e "s#__LOGS__#$LOGS#g" scripts/launchd/com.thursday.csm.plist > "$PLIST"

# A hand-started server holds the port: stop it, then let launchd own the job.
pkill -f "uvicorn voice_csm:app" || true
launchctl bootout "gui/$(id -u)/com.thursday.csm" 2>/dev/null || true
sleep 1
launchctl bootstrap "gui/$(id -u)" "$PLIST"
for i in $(seq 1 90); do
  sleep 1
  if curl -sf http://127.0.0.1:9002/health >/dev/null; then echo "csm voice is up under launchd ($i s)"; exit 0; fi
done
tail -20 "$LOGS/csm.log"; echo "csm voice did not come up" >&2; exit 1
