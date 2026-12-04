#!/bin/bash
# Install cpu_history.py as a launchd agent that keeps a TerminalWidget target updated.
# Usage: ./install.sh [extra cpu_history.py args...]   e.g. ./install.sh --target cpu --size large
#        ./install.sh --uninstall
set -euo pipefail
LABEL=io.github.defjaf.cpuhistory
DEST="$HOME/Library/Application Support/TerminalWidget-CPUHistory"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
if [[ "${1:-}" == "--uninstall" ]]; then
  rm -f "$PLIST"; rm -rf "$DEST"; echo "Uninstalled."; exit 0
fi

mkdir -p "$DEST" "$HOME/Library/LaunchAgents"
cp "$(dirname "$0")/cpu_history.py" "$DEST/"

ARGS=""
for a in "$@"; do ARGS+="    <string>$a</string>"$'\n'; done

cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>$DEST/cpu_history.py</string>
$ARGS  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>Nice</key><integer>10</integer>
  <key>StandardErrorPath</key><string>/tmp/$LABEL.err</string>
</dict>
</plist>
PL

launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed and started $LABEL ($PLIST)"
