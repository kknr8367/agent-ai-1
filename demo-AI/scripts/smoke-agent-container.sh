#!/usr/bin/env bash
# Build the agent-only stack in an isolated Compose project and verify recovery tooling.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
project="cloudops-agent-smoke-$$"
if docker compose version >/dev/null 2>&1; then compose=(docker compose); else compose=(docker-compose); fi
credential="local-container-smoke-operator-key"
export AGENT_OPERATOR_KEYS
AGENT_OPERATOR_KEYS="$(python3 -c 'import hashlib,json,sys; print(json.dumps([{"name":"container-smoke","role":"operator","sha256":hashlib.sha256(sys.argv[1].encode()).hexdigest()}]))' "$credential")"
export AGENT_PRODUCTION_MODE=true LEGACY_MISSION_ENABLED=false LIVING_SYSTEM_ENABLED=false WATCHDOG_PRODUCT_SERVICES=false
export ENABLE_SCHEDULER=true BRIDGE_TOKEN=local-container-smoke-worker-token
export AGENT_WORKSPACE_HOST=../agent/tests

stack() {
  "${compose[@]}" --project-name "$project" --file "$root/agent/docker-compose.yml" --file - "$@" <<'YAML'
services:
  agent:
    ports: !override ["127.0.0.1::8080"]
  company-console:
    ports: !override ["127.0.0.1::3100"]
YAML
}

cleanup() { stack down --volumes --remove-orphans >/dev/null; }
trap cleanup EXIT
if ! stack up -d --build --wait --wait-timeout 120; then
  stack logs --tail 100
  exit 1
fi

api="$(stack port agent 8080)"
console="$(stack port company-console 3100)"
curl -fsS "http://$api/ready"
curl -fsS -H "Authorization: Bearer $credential" \
  "http://$console/api/operator/operations/identity"
snapshot="$(stack exec -T agent python -m app.backup backup --keep 2)"
stack exec -T agent python -m app.backup restore "$snapshot" /app/data/restore-check.db
echo "Container smoke passed: agent-only readiness, named proxy access, and backup/restore."
