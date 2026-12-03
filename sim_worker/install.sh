#!/bin/bash
# Sets up the simulation worker on the Mac mini. Safe to run again: existing files are kept. It does not start the worker.
set -e
CONF="$HOME/.wako_sim"; REPO="$(cd "$(dirname "$0")/.." && pwd)"; PLIST="$CONF/com.wako.sim-worker.plist"; AGENTS="$HOME/Library/LaunchAgents"
PY="$(command -v python3)"
mkdir -p "$CONF"; chmod 700 "$CONF"
if [ ! -s "$CONF/worker_secret" ]; then "$PY" -c "import secrets; print(secrets.token_hex(24))" > "$CONF/worker_secret"; echo "created worker_secret"; fi
chmod 600 "$CONF/worker_secret"
if [ ! -s "$CONF/config.json" ]; then
  URL="$(grep -o "https://script.google.com/macros/s/[A-Za-z0-9_-]*/exec" "$REPO/index.html" | head -1)"
  printf '{\n "backend_url": "%s"\n}\n' "$URL" > "$CONF/config.json"; echo "created config.json"
fi
# The agent gets the Anthropic API key through this helper and never sees it in its environment. The key is read from
# ~/.wako_sim/anthropic_key when that file exists (a key of its own for the service), else from ~/.zshrc.
cat > "$CONF/keyhelper.sh" <<'KEY'
#!/bin/zsh
if [ -s ~/.wako_sim/anthropic_key ]; then tr -d ' \n\r' < ~/.wako_sim/anthropic_key; exit 0; fi
source ~/.zshrc >/dev/null 2>&1
printf %s "$ANTHROPIC_API_KEY"
KEY
chmod 700 "$CONF/keyhelper.sh"
# The launchd job is written here and only copied to LaunchAgents by the start command, so nothing starts by itself.
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.wako.sim-worker</string>
  <key>ProgramArguments</key><array><string>$PY</string><string>-u</string><string>$REPO/sim_worker/worker.py</string></array>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$CONF/worker.log</string><key>StandardErrorPath</key><string>$CONF/worker.log</string>
</dict></plist>
PL
echo "ready. worker secret: $CONF/worker_secret (copy it into the Script Property SIM_WORKER_SECRET)"
echo "start: cp $PLIST $AGENTS/ && launchctl load $AGENTS/com.wako.sim-worker.plist"
echo "stop:  launchctl unload $AGENTS/com.wako.sim-worker.plist && rm $AGENTS/com.wako.sim-worker.plist   log: $CONF/worker.log"
