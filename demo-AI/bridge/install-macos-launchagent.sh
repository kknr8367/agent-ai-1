#!/usr/bin/env bash
# Install a macOS LaunchAgent so the Claude Code bridge auto-starts on login.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="com.cloudops.claude-bridge"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"
AGENT_URL="${AGENT_URL:-http://127.0.0.1:8080}"
BRIDGE_TOKEN="${BRIDGE_TOKEN:?Set BRIDGE_TOKEN to the same value as the VM}"
PY="${PY:-$(command -v python3.13 || command -v python3)}"
WORKSPACE="${BRIDGE_WORKSPACE:-$ROOT/product}"
LOG_DIR="$HOME/Library/Logs/cloudops"
mkdir -p "$LOG_DIR" "$(dirname "$PLIST")"

# Ensure deps
"$PY" -m pip install -q -r "$ROOT/bridge/requirements.txt"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>${LABEL}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>WorkingDirectory</key><string>${ROOT}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>AGENT_URL</key><string>${AGENT_URL}</string>
    <key>BRIDGE_TOKEN</key><string>${BRIDGE_TOKEN}</string>
    <key>BRIDGE_WORKSPACE</key><string>${WORKSPACE}</string>
    <key>BRIDGE_REQUIRE_CLAUDE</key><string>1</string>
    <key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:\${HOME}/.local/bin</string>
  </dict>
  <key>ProgramArguments</key>
  <array>
    <string>${PY}</string>
    <string>${ROOT}/bridge/bridge_client.py</string>
  </array>
  <key>StandardOutPath</key><string>${LOG_DIR}/bridge.out.log</string>
  <key>StandardErrorPath</key><string>${LOG_DIR}/bridge.err.log</string>
</dict>
</plist>
EOF

launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
echo "Installed $PLIST"
echo "Logs: $LOG_DIR/bridge.*.log"
echo "Ensure IAP tunnel or VPN to AGENT_URL is up: $AGENT_URL"
