#!/usr/bin/env bash
# Keep macOS awake while the Claude Code bridge serves the GCP VM.
# Usage: ./bridge/keep-awake.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export AGENT_URL="${AGENT_URL:-http://127.0.0.1:8080}"
export BRIDGE_TOKEN="${BRIDGE_TOKEN:?Set BRIDGE_TOKEN}"
export BRIDGE_REQUIRE_CLAUDE=1
export BRIDGE_WORKSPACE="${BRIDGE_WORKSPACE:-$ROOT/product}"

if command -v caffeinate >/dev/null 2>&1; then
  echo "Starting caffeinate + Claude Code bridge → $AGENT_URL"
  exec caffeinate -dims -- "$ROOT/.venv313/bin/python" "$ROOT/bridge/bridge_client.py" --require-claude \
    || exec caffeinate -dims -- python3 "$ROOT/bridge/bridge_client.py" --require-claude
else
  echo "caffeinate not found; running bridge without sleep lock"
  exec python3 "$ROOT/bridge/bridge_client.py" --require-claude
fi
