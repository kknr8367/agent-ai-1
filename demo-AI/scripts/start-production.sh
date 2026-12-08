#!/usr/bin/env bash
# Start the agent control plane and Mission Control.
# Windows Server must run the Claude Code bridge separately.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

case "${1:-}" in
  ""|--agent-only) ;;
  -h|--help)
    echo "Usage: $0 [--agent-only]"
    echo "Starts only Mission Control and the agent. --agent-only is accepted for compatibility."
    exit 0 ;;
  *) echo "Unknown option: $1" >&2; exit 2 ;;
esac
if [[ $# -gt 1 ]]; then echo "Expected at most one option." >&2; exit 2; fi

if [[ ! -f .env ]]; then
  cp .env.example .env
  chmod 600 .env
  echo "Created .env — configure operator access and BRIDGE_TOKEN, then run again." >&2
  exit 1
fi

set -a
# shellcheck disable=SC1091
source .env
set +a

export EXECUTOR_MODE=claude_code_local
export DISABLE_ANTHROPIC_API=true
export LIVING_SYSTEM_ENABLED=false LEGACY_MISSION_ENABLED=false WATCHDOG_PRODUCT_SERVICES=false
export WATCHDOG_ENABLED=true

: "${BRIDGE_TOKEN:?Set BRIDGE_TOKEN}"
tokens=("$BRIDGE_TOKEN")
if [[ "${AGENT_PRODUCTION_MODE:-false}" == "true" ]]; then
  : "${AGENT_OPERATOR_KEYS:?Set AGENT_OPERATOR_KEYS}"
else
  : "${API_TOKEN:?Set API_TOKEN}"
  tokens+=("$API_TOKEN")
fi
export AGENT_WORKSPACE_HOST="${AGENT_WORKSPACE_HOST:-../target-workspace}"
for token in "${tokens[@]}"; do
  case "$token" in
    *change-me*|changeme) echo "Replace the default API and bridge tokens in .env." >&2; exit 1;;
  esac
done

echo "==> Agent control plane"
(cd agent && docker compose --env-file ../.env build agent \
  && docker compose --env-file ../.env run --rm agent-data-init \
  && docker compose --env-file ../.env up -d --build --wait --wait-timeout 180)

curl -fsS --retry 5 --retry-connrefused http://127.0.0.1:8080/health | python3 -m json.tool
curl -fsS --retry 5 --retry-connrefused http://127.0.0.1:3100/ >/dev/null

echo ""
echo "After opening the SSH tunnel, register the codebase in Company UI > Products."
echo "Agent UI:     http://127.0.0.1:8080/"
echo "Company UI:   http://127.0.0.1:3100/"
echo "Windows:      bridge\\windows\\Start-All.ps1"
echo "Loops: company (roles + Autopilot) and watchdog (recovery)"
